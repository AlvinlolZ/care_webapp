"""Database access layer.

Every query goes through these helpers with *parameter placeholders* (%s),
so user input is sent to MySQL separately from the SQL text and can never
change the statement (SQL-injection protection).
"""
import os
import threading
import time
from contextlib import contextmanager

import pymysql
import pymysql.cursors
from dbutils.pooled_db import PooledDB
from pymysql.constants import CR

DB_CONFIG = dict(
    host=os.environ.get("CARE_DB_HOST", "localhost"),
    port=int(os.environ.get("CARE_DB_PORT", "3306")),
    user=os.environ.get("CARE_DB_USER", "root"),
    password=os.environ.get("CARE_DB_PASSWORD", ""),
    database=os.environ.get("CARE_DB_NAME", "pds"),
    charset="utf8mb4",
    cursorclass=pymysql.cursors.DictCursor,
    autocommit=True,
)
# Remote hosts (e.g. Azure) require TLS; local MySQL doesn't.
# CARE_DB_SSL=0/1 overrides (e.g. 0 for the docker-compose "db" container).
_ssl = os.environ.get("CARE_DB_SSL")
if _ssl == "1" or (_ssl is None and DB_CONFIG["host"] not in ("localhost", "127.0.0.1")):
    DB_CONFIG["ssl"] = {"check_hostname": True}

# MySQL error codes we treat specially
ER_LOCK_DEADLOCK = 1213
ER_LOCK_WAIT_TIMEOUT = 1205
RETRYABLE = {ER_LOCK_DEADLOCK, ER_LOCK_WAIT_TIMEOUT}


class AppError(Exception):
    """An error whose message is safe to show to the user."""


class PaymentUnconfirmed(AppError):
    """A payment may have committed even though no receipt was received."""


class Database:
    """Process-wide singleton owning the PooledDB connection pool.

    Sync FastAPI routes run in AnyIO's threadpool (40 threads by default),
    so the pool is capped at that size: every worker thread can hold one
    connection, and nobody opens more than that against MySQL.
    """

    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        with cls._lock:
            if cls._instance is None:
                inst = super().__new__(cls)
                inst.pool = PooledDB(
                    creator=pymysql,
                    mincached=WARM_CONNECTIONS,  # opened now, at app startup
                    maxconnections=THREADPOOL_SIZE,
                    maxcached=THREADPOOL_SIZE,
                    blocking=True,   # wait for a free connection instead of failing
                    ping=0,          # no ping round trip per checkout; failover reconnects dead ones
                    reset=False,     # only roll back transactions opened with begin()
                    **DB_CONFIG,
                )
                cls._instance = inst
        return cls._instance

    def connection(self):
        return self.pool.connection()

    def close(self):
        self.pool.close()


THREADPOOL_SIZE = 40  # AnyIO's default thread limiter for sync routes
# ponytail: each Azure TLS connect takes ~1.7s and they open one after another,
# so warming all 40 would delay startup ~70s. 5 covers normal traffic; the
# rest open on demand under load. Raise it if bursts hit cold connections.
WARM_CONNECTIONS = 5


def connect():
    return Database().connection()


def query(sql, params=None):
    conn = connect()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params or ())
            return cur.fetchall()
    finally:
        conn.close()  # returns it to the pool


def query_one(sql, params=None):
    rows = query(sql, params)
    return rows[0] if rows else None


def execute(sql, params=None):
    """Run one INSERT/UPDATE/DELETE in its own transaction; returns lastrowid."""
    conn = connect()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params or ())
            return cur.lastrowid
    finally:
        conn.close()  # returns it to the pool


def call_proc(name, args):
    """Call a stored procedure. `name` is always a constant from our code."""
    with connect() as conn, conn.cursor() as cur:
        # Let the pool reconnect a stale session only while the query is safe
        # to repeat. The payment procedure commits internally, and its OUT
        # parameters can only be read on the same session that ran the CALL.
        cur.execute("SELECT 1")
        with cur.no_failover():
            cur.callproc(name, args)
            # OUT parameters are read back as @_<name>_<index>
            cur.execute(
                "SELECT " + ", ".join(f"@_{name}_{i}" for i in range(len(args)))
            )
            return list(cur.fetchone().values())


def record_payment(group_id, amount, method):
    """Submit once. A lost reply must be reconciled against payment history."""
    message = "We couldn't confirm this payment. Check payment history before trying again."
    try:
        payment_id = call_proc("XAA_SP_RECORD_PAYMENT", [group_id, amount, method, 0])[3]
    except pymysql.err.MySQLError as exc:
        code = exc.args[0] if exc.args else None
        if isinstance(exc, pymysql.err.InterfaceError) or code in (
            CR.CR_SERVER_GONE_ERROR, CR.CR_SERVER_LOST, CR.CR_SERVER_LOST_EXTENDED,
        ):
            raise PaymentUnconfirmed(message) from exc
        raise
    if not payment_id:
        raise PaymentUnconfirmed(message)
    return payment_id


@contextmanager
def transaction(isolation="REPEATABLE READ"):
    """Explicit transaction. Commits on success, rolls back on any error."""
    conn = connect()
    try:
        with conn.cursor() as cur:
            cur.execute(f"SET TRANSACTION ISOLATION LEVEL {isolation}")
            cur.execute("SET SESSION innodb_lock_wait_timeout = 10")
        conn.begin()
        with conn.cursor() as cur:
            yield cur
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()  # returns it to the pool


def run_with_retry(work, attempts=3, isolation="REPEATABLE READ"):
    """Run `work(cursor)` in a transaction, retrying on deadlock / lock timeout.

    InnoDB picks a victim when two transactions deadlock; the victim gets
    error 1213 and its work is rolled back, so it is safe to simply retry.
    """
    for attempt in range(1, attempts + 1):
        try:
            with transaction(isolation) as cur:
                return work(cur)
        except pymysql.err.OperationalError as exc:
            if exc.args and exc.args[0] in RETRYABLE and attempt < attempts:
                time.sleep(0.15 * attempt)
                continue
            if exc.args and exc.args[0] in RETRYABLE:
                raise AppError("The system is busy right now. Please try again.")
            raise


def friendly_db_error(exc):
    """Turn a MySQL error into a message that is safe to show (no SQL text)."""
    code = exc.args[0] if exc.args else None
    msg = str(exc.args[1]) if len(exc.args) > 1 else ""
    if code == 1644:  # SIGNAL from a trigger / procedure: our own message
        return msg
    if code == 3819:  # CHECK constraint
        name = msg.split("'")[1] if "'" in msg else "a business rule"
        return f"The values break the business rule {name}."
    if code == 1062:
        return "A record with the same key already exists."
    if code in (1451, 1217):  # 1217 = same error, seen by a user without FK metadata rights
        return "This record is still used by other records, so it cannot be deleted or changed."
    if code in (1452, 1216):
        return "A referenced record does not exist."
    if code in (1048, 1364):
        return "A required value is missing."
    if code in (1264, 1406):
        return "A value is too large or too long for its field."
    if code in (1292, 1366):
        return "A value has the wrong format."
    return "The database rejected the change."
