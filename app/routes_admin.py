"""Admin (staff) portal: dashboard, CRUD for every table, reports."""
from datetime import datetime
from urllib.parse import urlencode

import pymysql
from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse

from . import db, queries
from .crud_config import ENTITIES, TABS
from .security import (
    EMAIL_RE, Invalid, checked_form, clean_choice, clean_date, clean_datetime,
    clean_decimal, clean_int, clean_text, clean_time, clear_login_failures, current_user, flash,
    login_locked, pop_flashes, record_login_failure, require_admin,
    safe_next, start_session, verify_password,
)
from .templating import templates

router = APIRouter()
PER_PAGE = 25
GROUPS_PER_PAGE = 8


def render(request, name, ctx=None, status=200):
    ctx = dict(ctx or {})
    ctx.setdefault("user", current_user(request))
    ctx["flashes"] = pop_flashes(request)
    ctx.setdefault("section", "")
    return templates.TemplateResponse(request, f"admin/{name}", ctx, status_code=status)


def redirect(url):
    return RedirectResponse(url, status_code=303)


# ======================================================================= auth
@router.get("/login")
def login_page(request: Request, next: str = "/admin"):
    u = current_user(request)
    if u and u["USER_ROLE"] == "ADMIN":
        return redirect("/admin")
    return render(request, "login.html", {"next": safe_next(next, "/admin"), "email": ""})


@router.post("/login")
async def login_submit(request: Request):
    form = await checked_form(request)
    email = (form.get("email") or "").strip().lower()[:60]
    nxt = safe_next(form.get("next", "/admin"), "/admin")
    if not nxt.startswith("/admin"):
        nxt = "/admin"
    key = f"a:{email}:{request.client.host if request.client else ''}"
    if login_locked(key):
        return render(request, "login.html", {"next": nxt, "email": email,
                      "error": "Too many failed attempts. Try again in 5 minutes."}, 429)
    u = db.query_one("SELECT USER_ID, PASSWORD_HASH, USER_ROLE, IS_ACTIVE FROM XAA_USER WHERE EMAIL = %s", (email,))
    if (not u or not verify_password(form.get("password") or "", u["PASSWORD_HASH"])
            or u["USER_ROLE"] != "ADMIN" or u["IS_ACTIVE"] != "Y"):
        record_login_failure(key)
        return render(request, "login.html", {"next": nxt, "email": email,
                      "error": "Incorrect staff e-mail or password."}, 401)
    clear_login_failures(key)
    start_session(request, u)
    db.execute("UPDATE XAA_USER SET LAST_LOGIN = NOW() WHERE USER_ID = %s", (u["USER_ID"],))
    return redirect(nxt)


@router.post("/logout")
async def logout(request: Request):
    await checked_form(request)
    request.session.clear()
    return redirect("/admin/login")


# ================================================================== dashboard
@router.get("")
@router.get("/")
def dashboard(request: Request, user=Depends(require_admin), method: str = ""):
    kpi = db.query_one(
        """SELECT
             (SELECT COUNT(*) FROM XAA_TRIP WHERE START_TIME > NOW()) AS UPCOMING,
             (SELECT MIN(TRIP_ID) FROM XAA_TRIP WHERE START_TIME = (SELECT MIN(START_TIME) FROM XAA_TRIP WHERE START_TIME > NOW())) AS NEXT_TRIP,
             (SELECT DATEDIFF(MIN(START_TIME), NOW()) FROM XAA_TRIP WHERE START_TIME > NOW()) AS NEXT_DAYS,
             (SELECT COUNT(*) FROM XAA_V_GUEST_CHARGE c JOIN XAA_TRIP t ON t.TRIP_ID = c.TRIP_ID WHERE t.END_TIME > NOW()) AS GUESTS,
             (SELECT COUNT(*) FROM XAA_TRAVEL_GROUP g JOIN XAA_TRIP t ON t.TRIP_ID = g.TRIP_ID WHERE t.END_TIME > NOW()) AS GROUPS_,
             (SELECT SUM(PAID) FROM XAA_V_GROUP_BALANCE) AS PAID,
             (SELECT SUM(BILLED) FROM XAA_V_GROUP_BALANCE) AS BILLED,
             (SELECT SUM(GREATEST(BILLED - PAID, 0)) FROM XAA_V_GROUP_BALANCE) AS OUTSTANDING,
             (SELECT COUNT(*) FROM XAA_V_GROUP_BALANCE WHERE BILLED > PAID) AS OWING"""
    )
    sailings = db.query(
        """SELECT t.TRIP_ID, t.START_TIME, t.END_TIME, sp.CITY AS S, ep.CITY AS E,
                  COALESCE(SUM(gb.BILLED), 0) AS BILLED, COALESCE(SUM(gb.PAID), 0) AS PAID,
                  COUNT(gb.GROUP_ID) AS GROUPS_
           FROM XAA_TRIP t JOIN XAA_PORT sp ON sp.PORT_ID = t.START_PORT_ID
           JOIN XAA_PORT ep ON ep.PORT_ID = t.END_PORT_ID
           LEFT JOIN XAA_V_GROUP_BALANCE gb ON gb.TRIP_ID = t.TRIP_ID
           WHERE t.START_TIME > NOW()
           GROUP BY t.TRIP_ID, t.START_TIME, t.END_TIME, sp.CITY, ep.CITY
           ORDER BY t.START_TIME LIMIT 6"""
    )
    checks = [
        ("Port stops outside their trip dates", "stops", db.query_one(
            """SELECT COUNT(*) AS N FROM XAA_PORT_STOP ps JOIN XAA_TRIP t ON t.TRIP_ID = ps.TRIP_ID
               WHERE ps.ARRIVAL <= t.START_TIME OR ps.DEPARTURE >= t.END_TIME""")["N"]),
        ("Package assigned below minimum age", "purchases", db.query_one(
            """SELECT COUNT(*) AS N FROM XAA_PURCHASE pu JOIN XAA_PACKAGE pk ON pk.PACKAGE_ID = pu.PACKAGE_ID
               JOIN XAA_V_GUEST_CHARGE c ON c.BOOKING_ID = pu.BOOKING_ID AND c.PASSENGER_ID = pu.PASSENGER_ID
               WHERE c.AGE_AT_SAILING < pk.MIN_AGE""")["N"]),
        ("Stateroom booked twice on one trip", "bookings", db.query_one(
            """SELECT COUNT(*) AS N FROM (SELECT g.TRIP_ID, b.ROOM_NO FROM XAA_BOOKING b
               JOIN XAA_TRAVEL_GROUP g ON g.GROUP_ID = b.GROUP_ID GROUP BY g.TRIP_ID, b.ROOM_NO
               HAVING COUNT(*) > 1) x""")["N"]),
        ("Overlapping trips", "trips", db.query_one(
            """SELECT COUNT(*) AS N FROM XAA_TRIP a JOIN XAA_TRIP b ON a.TRIP_ID < b.TRIP_ID
               AND a.START_TIME < b.END_TIME AND b.START_TIME < a.END_TIME""")["N"]),
    ]
    method = method if method in queries.PAY_METHODS else ""
    pays = db.query(
        """SELECT py.PAYMENT_ID, py.PAYMENT_DATE, py.GROUP_ID, g.TRIP_ID, py.METHOD, py.AMOUNT
           FROM XAA_PAYMENT py JOIN XAA_TRAVEL_GROUP g ON g.GROUP_ID = py.GROUP_ID
           WHERE (%s = '' OR py.METHOD = %s)
           ORDER BY py.PAYMENT_DATE DESC, py.PAYMENT_ID DESC LIMIT 8""",
        (method, method),
    )
    return render(request, "dashboard.html", {"kpi": kpi, "sailings": sailings, "checks": checks,
                                              "pays": pays, "method": method, "section": "dashboard"})


# ============================================================ global search
@router.get("/search")
def search(request: Request, user=Depends(require_admin), q: str = ""):
    q = q.strip()[:60]
    res = {"passengers": [], "groups": [], "trips": []}
    if q:
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        res["passengers"] = db.query(
            """SELECT PASSENGER_ID, FIRST_NAME, LAST_NAME, EMAIL FROM XAA_PASSENGER
               WHERE CONCAT(FIRST_NAME, ' ', LAST_NAME) LIKE %s OR EMAIL LIKE %s OR CAST(PASSENGER_ID AS CHAR) = %s
               ORDER BY PASSENGER_ID LIMIT 20""", (like, like, q))
        res["groups"] = db.query(
            "SELECT * FROM XAA_V_GROUP_BALANCE WHERE CAST(GROUP_ID AS CHAR) LIKE %s ORDER BY GROUP_ID LIMIT 20", (like,))
        res["trips"] = db.query(
            """SELECT t.TRIP_ID, t.START_TIME, sp.CITY AS S, ep.CITY AS E FROM XAA_TRIP t
               JOIN XAA_PORT sp ON sp.PORT_ID = t.START_PORT_ID JOIN XAA_PORT ep ON ep.PORT_ID = t.END_PORT_ID
               WHERE CAST(t.TRIP_ID AS CHAR) LIKE %s OR sp.CITY LIKE %s OR ep.CITY LIKE %s
               ORDER BY t.START_TIME LIMIT 20""", (like, like, like))
    return render(request, "search.html", {"q": q, "res": res})


# ======================================================== groups & bookings
@router.get("/groups")
def groups_page(request: Request, user=Depends(require_admin), q: str = "", trip: str = "", group: str = "", page: str = "1"):
    q = q.strip()[:60]
    where, params = ["1=1"], []
    if q:
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where.append("""(CAST(gb.GROUP_ID AS CHAR) LIKE %s OR EXISTS (SELECT 1 FROM XAA_GUEST gu
                        JOIN XAA_BOOKING b ON b.BOOKING_ID = gu.BOOKING_ID
                        JOIN XAA_PASSENGER p ON p.PASSENGER_ID = gu.PASSENGER_ID
                        WHERE b.GROUP_ID = gb.GROUP_ID AND CONCAT(p.FIRST_NAME, ' ', p.LAST_NAME) LIKE %s))""")
        params += [like, like]
    trip_id = int(trip) if trip.isdigit() else None
    if trip_id:
        where.append("gb.TRIP_ID = %s")
        params.append(trip_id)
    total = db.query_one(f"SELECT COUNT(*) AS N FROM XAA_V_GROUP_BALANCE gb WHERE {' AND '.join(where)}", params)["N"]
    pages = max(1, (total + GROUPS_PER_PAGE - 1) // GROUPS_PER_PAGE)
    pg = min(max(int(page) if page.isdigit() else 1, 1), pages)
    rows = db.query(
        f"""SELECT gb.*, gb.BILLED - gb.PAID AS BALANCE FROM XAA_V_GROUP_BALANCE gb
            WHERE {' AND '.join(where)} ORDER BY gb.GROUP_ID LIMIT %s OFFSET %s""",
        params + [GROUPS_PER_PAGE, (pg - 1) * GROUPS_PER_PAGE],
    )
    sel = int(group) if group.isdigit() else (rows[0]["GROUP_ID"] if rows else None)
    d = queries.group_detail(sel) if sel else None
    booker = None
    if d and d["bal"]["BOOKED_BY"]:
        booker = db.query_one("SELECT USER_ID, EMAIL, DISPLAY_NAME FROM XAA_V_USER_PUBLIC WHERE USER_ID = %s",
                              (d["bal"]["BOOKED_BY"],))
    trips = db.query("SELECT TRIP_ID, START_TIME FROM XAA_TRIP ORDER BY START_TIME")
    return render(request, "groups.html", {"rows": rows, "d": d, "sel": sel, "trips": trips, "booker": booker,
                                           "f": {"q": q, "trip": trip_id}, "page": pg, "pages": pages,
                                           "total": total, "section": "groups"})


# ===================================================== generic table screens
def _entity(key):
    e = ENTITIES.get(key)
    if not e:
        raise Invalid("Unknown table")
    return e


def _clean_field(f, raw):
    k, req, label = f["kind"], f.get("required", True), f["label"]
    if k == "int":
        return clean_int(raw, label, f.get("lo"), f.get("hi"), required=req)
    if k == "dec":
        return clean_decimal(raw, label, f.get("lo"), f.get("hi"), required=req)
    if k == "date":
        return clean_date(raw, label, required=req)
    if k == "datetime":
        return clean_datetime(raw, label, required=req)
    if k == "time":
        return clean_time(raw, label, required=req)
    if k == "choice":
        return clean_choice(raw, label, f["choices"], required=req)
    if k == "fk":
        return clean_int(raw, label, required=req)
    if k == "email":
        return clean_text(raw, label, f.get("max", 60), required=req, pattern=EMAIL_RE)
    return clean_text(raw, label, f.get("max", 40), required=req)


def _pk_from(e, source):
    vals = {}
    for c in e["pk"]:
        v = source.get(c)
        if v is None or str(v).strip() == "":
            raise Invalid("Missing key.")
        vals[c] = str(v).strip()
    return vals


def _pk_where(e):
    return " AND ".join(f"{c} = %s" for c in e["pk"])


def _options(e):
    opts = {}
    for f in e["fields"]:
        if f["kind"] == "fk":
            opts[f["col"]] = db.query(f["opts"])
    return opts


def _form_ctx(request, key, e, values, mode, error=None, pk=None):
    tabs = TABS.get(e.get("tabs"), [])
    return {"key": key, "e": e, "values": values, "mode": mode, "error": error, "opts": _options(e),
            "pk": pk or {}, "tabs": tabs, "section": key if not e.get("tabs") else e["tabs"]}


@router.get("/t/{key}")
def table_list(request: Request, key: str, user=Depends(require_admin), q: str = "", page: str = "1", f: str = ""):
    if key not in ENTITIES:
        return render(request, "message.html", {"title": "Not found", "message": "Unknown table."}, 404)
    e = ENTITIES[key]
    base = e.get("list_sql") or f"SELECT * FROM {e['table']}"
    where, params = ["1=1"], []
    q = q.strip()[:60]
    if q:
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where.append("(" + " OR ".join(f"CAST(x.{c} AS CHAR) LIKE %s" for c in e["search"]) + ")")
        params += [like] * len(e["search"])
    if f and f.isdigit() and e.get("filter_col"):
        where.append(f"x.{e['filter_col']} = %s")
        params.append(int(f))
    wsql = " AND ".join(where)
    total = db.query_one(f"SELECT COUNT(*) AS N FROM ({base}) x WHERE {wsql}", params)["N"]
    pages = max(1, (total + PER_PAGE - 1) // PER_PAGE)
    pg = min(max(int(page) if page.isdigit() else 1, 1), pages)
    rows = db.query(f"SELECT * FROM ({base}) x WHERE {wsql} ORDER BY {e['order']} LIMIT %s OFFSET %s",
                    params + [PER_PAGE, (pg - 1) * PER_PAGE])
    for r in rows:
        r["_pk"] = urlencode({c: r[c] for c in e["pk"]})
    return render(request, "table.html", {
        "key": key, "e": e, "rows": rows, "q": q, "page": pg, "pages": pages, "total": total, "f": f,
        "tabs": TABS.get(e.get("tabs"), []), "section": key if not e.get("tabs") else e["tabs"],
    })


@router.get("/t/{key}/new")
def table_new(request: Request, key: str, user=Depends(require_admin)):
    if key not in ENTITIES:
        return render(request, "message.html", {"title": "Not found", "message": "Unknown table."}, 404)
    e = ENTITIES[key]
    pre = {c: request.query_params.get(c) for c in [fl["col"] for fl in e["fields"]] if request.query_params.get(c)}
    return render(request, "form.html", _form_ctx(request, key, e, pre, "new"))


@router.post("/t/{key}/new")
async def table_create(request: Request, key: str, user=Depends(require_admin)):
    form = await checked_form(request)
    if key not in ENTITIES:
        return render(request, "message.html", {"title": "Not found", "message": "Unknown table."}, 404)
    e = ENTITIES[key]
    fields = [f for f in e["fields"] if f.get("create", True)]
    try:
        vals = {f["col"]: _clean_field(f, form.get(f["col"])) for f in fields}
        if key == "payments":
            # inserts go through the stored procedure (locks + balance check)
            payment_id = db.record_payment(vals["GROUP_ID"], vals["AMOUNT"], vals["METHOD"])
            flash(request, f"Payment #{payment_id} recorded.")
            return redirect(f"/admin/t/{key}")

        def work(cur):
            if e.get("hook"):
                e["hook"](cur, vals, None)
            cols = list(vals.keys())
            cur.execute(
                f"INSERT INTO {e['table']} ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})",
                [vals[c] for c in cols],
            )
            return cur.lastrowid

        new_id = db.run_with_retry(work)
    except db.PaymentUnconfirmed as ex:
        flash(request, str(ex), "err")
        return redirect(f"/admin/t/payments?f={vals['GROUP_ID']}")
    except Invalid as ex:
        return render(request, "form.html", _form_ctx(request, key, e, dict(form), "new", str(ex)), 400)
    except pymysql.err.MySQLError as ex:
        return render(request, "form.html", _form_ctx(request, key, e, dict(form), "new", db.friendly_db_error(ex)), 400)
    except db.AppError as ex:
        return render(request, "form.html", _form_ctx(request, key, e, dict(form), "new", str(ex)), 409)
    flash(request, f"{e['title']}: record {new_id or ''} created.")
    nxt = form.get("next")
    return redirect(safe_next(nxt, f"/admin/t/{key}") if nxt else f"/admin/t/{key}")


@router.get("/t/{key}/edit")
def table_edit(request: Request, key: str, user=Depends(require_admin)):
    if key not in ENTITIES:
        return render(request, "message.html", {"title": "Not found", "message": "Unknown table."}, 404)
    e = ENTITIES[key]
    try:
        pk = _pk_from(e, request.query_params)
    except Invalid:
        return render(request, "message.html", {"title": "Not found", "message": "Missing record key."}, 404)
    row = db.query_one(f"SELECT * FROM {e['table']} WHERE {_pk_where(e)}", list(pk.values()))
    if not row:
        return render(request, "message.html", {"title": "Not found", "message": "That record does not exist."}, 404)
    return render(request, "form.html", _form_ctx(request, key, e, row, "edit", pk=pk))


@router.post("/t/{key}/edit")
async def table_update(request: Request, key: str, user=Depends(require_admin)):
    form = await checked_form(request)
    if key not in ENTITIES or ENTITIES[key].get("no_edit"):
        return render(request, "message.html", {"title": "Not allowed", "message": "This table cannot be edited."}, 400)
    e = ENTITIES[key]
    try:
        pk = _pk_from(e, {c: form.get("pk_" + c) for c in e["pk"]})
        fields = [f for f in e["fields"] if f["col"] not in e["pk"]]
        vals = {f["col"]: _clean_field(f, form.get(f["col"])) for f in fields}

        def work(cur):
            cur.execute(f"SELECT * FROM {e['table']} WHERE {_pk_where(e)} FOR UPDATE", list(pk.values()))
            old = cur.fetchone()
            if not old:
                raise Invalid("That record no longer exists.")
            merged = dict(old)
            merged.update(vals)
            if e.get("hook"):
                e["hook"](cur, merged, old)
                for c in vals:
                    vals[c] = merged[c]
            sets = ", ".join(f"{c} = %s" for c in vals)
            cur.execute(f"UPDATE {e['table']} SET {sets} WHERE {_pk_where(e)}",
                        [vals[c] for c in vals] + list(pk.values()))

        db.run_with_retry(work)
    except Invalid as ex:
        return render(request, "form.html", _form_ctx(request, key, e, dict(form), "edit", str(ex),
                                                       pk={c: form.get("pk_" + c) for c in e["pk"]}), 400)
    except pymysql.err.MySQLError as ex:
        return render(request, "form.html", _form_ctx(request, key, e, dict(form), "edit", db.friendly_db_error(ex),
                                                       pk={c: form.get("pk_" + c) for c in e["pk"]}), 400)
    except db.AppError as ex:
        return render(request, "form.html", _form_ctx(request, key, e, dict(form), "edit", str(ex),
                                                       pk={c: form.get("pk_" + c) for c in e["pk"]}), 409)
    flash(request, f"{e['title']}: record updated.")
    return redirect(f"/admin/t/{key}")


@router.post("/t/{key}/delete")
async def table_delete(request: Request, key: str, user=Depends(require_admin)):
    form = await checked_form(request)
    if key not in ENTITIES:
        return render(request, "message.html", {"title": "Not found", "message": "Unknown table."}, 404)
    e = ENTITIES[key]
    nxt = safe_next(form.get("next"), f"/admin/t/{key}") if form.get("next") else f"/admin/t/{key}"
    try:
        pk = _pk_from(e, {c: form.get("pk_" + c) for c in e["pk"]})
        db.execute(f"DELETE FROM {e['table']} WHERE {_pk_where(e)}", list(pk.values()))
        flash(request, f"{e['title']}: record deleted.")
    except Invalid as ex:
        flash(request, str(ex), "err")
    except pymysql.err.MySQLError as ex:
        flash(request, db.friendly_db_error(ex), "err")
    return redirect(nxt)
