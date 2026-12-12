"""Opt-in integration tests against real MySQL, never the application's pds schema."""
import json
import os
import platform
import re
import secrets
import shutil
import subprocess
import uuid
from contextlib import closing, nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pymysql
import pymysql.cursors
import pytest

ROOT = Path(__file__).resolve().parents[2]
# Prevent test imports from using or creating the repository's session secret.
os.environ["CARE_SECRET_KEY"] = secrets.token_urlsafe(48)
RESULTS = []
DETAILS = []
VERSIONS = {}


def pytest_addoption(parser):
    parser.addoption("--evidence-dir", default=None, help="Write sanitized HTTP/SQL case evidence and execution results here")


def pytest_collection_modifyitems(items):
    if os.environ.get("CARE_RUN_DB_TESTS") != "1":
        for item in items:
            if "integration" in str(item.path):
                item.add_marker(pytest.mark.skip(reason="Set CARE_RUN_DB_TESTS=1 to use isolated local MySQL"))


def pytest_runtest_logreport(report):
    if report.when == "call" or report.failed or (report.skipped and report.when == "setup"):
        RESULTS.append({"test": report.nodeid, "phase": report.when, "status": report.outcome.upper(),
                        "duration_seconds": round(report.duration, 4)})


def pytest_sessionfinish(session, exitstatus):
    directory = session.config.getoption("--evidence-dir")
    if not directory:
        return
    dest = Path(directory)
    dest.mkdir(parents=True, exist_ok=True)
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()
    data = {"executed_at_utc": datetime.now(timezone.utc).isoformat(), "commit": git("rev-parse", "HEAD"),
            "working_tree_changes": git("status", "--short"), "python": platform.python_version(),
            "mysql": VERSIONS.get("mysql"), "exit_status": int(exitstatus),
            "tests": RESULTS, "cases": DETAILS}
    (dest / "results.json").write_text(json.dumps(data, indent=2, default=str) + "\n")


@pytest.fixture
def evidence(request):
    def record(case_id, expected, actual):
        DETAILS.append({"test": request.node.nodeid, "case": case_id, "expected": expected, "actual": actual})
    return record


@pytest.fixture
def db(monkeypatch):
    """Load the actual SQL with only its schema name changed; always drop ours."""
    if os.environ.get("CARE_RUN_DB_TESTS") != "1":
        pytest.skip("Integration database is opt-in")
    host = os.environ.get("CARE_TEST_MYSQL_HOST", "127.0.0.1")
    if host not in ("127.0.0.1", "localhost", "::1"):
        pytest.fail("Integration tests only allow a local MySQL host")
    port = int(os.environ.get("CARE_TEST_MYSQL_PORT", "23306"))
    user = os.environ.get("CARE_TEST_MYSQL_USER", "root")
    password = os.environ.get("CARE_TEST_MYSQL_PASSWORD", "")
    mysql = os.environ.get("CARE_TEST_MYSQL_BIN") or shutil.which("mysql")
    if not mysql:
        pytest.fail("mysql CLI is needed to load the real DELIMITER/stored-procedure script")
    schema = "care_test_" + uuid.uuid4().hex
    settings = dict(host=host, port=port, user=user, password=password, charset="utf8mb4", autocommit=True)
    admin = pymysql.connect(**settings)
    try:
        with admin.cursor() as cur:
            cur.execute("SELECT VERSION()")
            VERSIONS["mysql"] = cur.fetchone()[0]
        sql = re.sub(r"\bpds\b", schema, (ROOT / "sql/part2_app.sql").read_text())
        env = dict(os.environ, MYSQL_PWD=password)
        load = subprocess.run([mysql, "--no-defaults", "--protocol=TCP", f"--host={host}", f"--port={port}",
                               f"--user={user}"], input=sql, text=True, capture_output=True, env=env, timeout=90)
        assert load.returncode == 0, load.stderr
        from app import db as module
        monkeypatch.setattr(module, "DB_CONFIG", dict(settings, database=schema, cursorclass=pymysql.cursors.DictCursor))
        from app import security
        security._FAILS.clear()
        # The application singleton keeps its original connection settings.
        # Replace it only for this test and close it before dropping the schema.
        # The original, unpooled app used by this branch has no Database class.
        pool = nullcontext()
        if hasattr(module, "Database"):
            monkeypatch.setattr(module.Database, "_instance", None)
            pool = closing(module.Database())
        with pool:
            yield module
    finally:
        with admin.cursor() as cur:
            cur.execute(f"DROP DATABASE IF EXISTS `{schema}`")
        admin.close()


@pytest.fixture
def client_factory(db):
    from fastapi.testclient import TestClient
    from app.main import app
    from tests.integration.support import login
    clients = []
    def make(role="customer", identity="noah"):
        client = TestClient(app, follow_redirects=False)
        clients.append(client)
        if role:
            login(client, identity=identity, role=role)
        return client
    yield make
    for client in clients:
        client.close()


@pytest.fixture
def sailing(db):
    """A relative future date keeps booking tests usable after seed trips expire."""
    latest = db.query_one("SELECT MAX(END_TIME) AS ending FROM XAA_TRIP")["ending"]
    start = max(datetime.now() + timedelta(days=90), latest + timedelta(days=10)).replace(hour=16, minute=0, second=0, microsecond=0)
    end = (start + timedelta(days=7)).replace(hour=7)
    port = db.query_one("SELECT MIN(PORT_ID) AS id FROM XAA_PORT")["id"]
    trip = db.execute("INSERT INTO XAA_TRIP (START_TIME,END_TIME,START_PORT_ID,END_PORT_ID) VALUES (%s,%s,%s,%s)", (start,end,port,port))
    source = db.query_one("SELECT MIN(TRIP_ID) AS id FROM XAA_RATE")["id"]
    db.execute("INSERT INTO XAA_RATE (LOCATION,PRICE,TRIP_ID,TYPE_ID) SELECT LOCATION,PRICE,%s,TYPE_ID FROM XAA_RATE WHERE TRIP_ID=%s", (trip,source))
    rooms = db.query("""SELECT s.ROOM_NO,s.TYPE_ID,s.LOCATION,t.BEDS,r.PRICE FROM XAA_STATEROOM s
       JOIN XAA_ROOM_TYPE t ON t.TYPE_ID=s.TYPE_ID JOIN XAA_RATE r ON r.TYPE_ID=s.TYPE_ID
       AND r.LOCATION=s.LOCATION AND r.TRIP_ID=%s ORDER BY s.ROOM_NO""", (trip,))
    return {"id": trip, "start": start, "end": end, "nights": (end.date()-start.date()).days, "rooms": rooms}
