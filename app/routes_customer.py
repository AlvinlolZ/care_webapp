"""Customer (passenger) side of the CARE web application."""
from datetime import date, datetime
from decimal import Decimal

import pymysql
from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from starlette.datastructures import FormData

from . import db, queries
from .security import (
    EMAIL_RE, NAME_RE, PASSWORD_RULE, PHONE_RE, Invalid, age_on, checked_form,
    clean_choice, clean_date, clean_int, clean_text, clear_login_failures,
    current_user, flash, hash_password, login_locked, password_ok, pop_flashes,
    record_login_failure, require_customer, safe_next, start_session, verify_password,
)
from .templating import templates

router = APIRouter()

MAX_SIGNUPS = 20  # per IP address per 5 minutes; a classroom may share one IP


def render(request, name, ctx=None, status=200):
    ctx = dict(ctx or {})
    ctx.setdefault("user", current_user(request))
    ctx["flashes"] = pop_flashes(request)
    ctx.setdefault("nav", NAV.get(name, ""))
    return templates.TemplateResponse(request, f"customer/{name}", ctx, status_code=status)


NAV = {"search.html": "cruises", "sailing.html": "cruises", "review.html": "cruises",
       "checkout.html": "trips", "trips.html": "trips", "addons.html": "trips",
       "receipt.html": "trips", "onboard.html": "onboard"}


def redirect(url):
    return RedirectResponse(url, status_code=303)


def _int_or(v, default, lo=None, hi=None):
    try:
        n = int(v)
    except (TypeError, ValueError):
        return default
    if lo is not None and n < lo:
        return lo
    if hi is not None and n > hi:
        return hi
    return n


def _parse_rooms(raw, limit):
    """Keep the selection in order, or reject the entire list."""
    if not raw:
        return []
    parts = raw.split(",", limit)
    if len(parts) > limit:
        raise Invalid("Too many rooms selected. Choose at most one room per guest.")
    out = []
    for part in parts:
        part = part.strip()
        if not (part.isascii() and part.isdigit() and len(part) <= 4) or int(part) in out:
            raise Invalid("Invalid room selection. Please choose your rooms again.")
        out.append(int(part))
    return out


def _owned_group(user, group_id):
    """Return the group only if the logged-in customer booked it (authorization check)."""
    g = db.query_one(
        "SELECT GROUP_ID, TRIP_ID, BOOKED_BY FROM XAA_TRAVEL_GROUP WHERE GROUP_ID = %s AND BOOKED_BY = %s",
        (group_id, user["USER_ID"]),
    )
    if not g:
        raise _NotFound()
    return g


class _NotFound(Exception):
    pass


def _not_found(request):
    return templates.TemplateResponse(
        request, "error.html", {"title": "Not found", "message": "We could not find that booking."},
        status_code=404,
    )


# ======================================================================= auth
@router.get("/login")
def login_page(request: Request, next: str = "/"):
    user = current_user(request)
    if user and user["USER_ROLE"] == "CUSTOMER":
        return redirect("/")
    return render(request, "login.html", {"next": safe_next(next, "/"), "email": ""})


@router.post("/login")
async def login_submit(request: Request):
    form = await checked_form(request)
    email = (form.get("email") or "").strip().lower()[:60]
    password = form.get("password") or ""
    nxt = safe_next(form.get("next", "/"), "/")
    key = f"c:{email}:{request.client.host if request.client else ''}"
    if login_locked(key):
        return render(request, "login.html", {"next": nxt, "email": email,
                      "error": "Too many failed attempts. Try again in 5 minutes."}, 429)
    user = db.query_one(
        "SELECT USER_ID, PASSWORD_HASH, USER_ROLE, IS_ACTIVE FROM XAA_USER WHERE EMAIL = %s", (email,)
    )
    if not user or not verify_password(password, user["PASSWORD_HASH"]) or user["IS_ACTIVE"] != "Y":
        record_login_failure(key)
        return render(request, "login.html", {"next": nxt, "email": email,
                      "error": "Incorrect e-mail or password."}, 401)
    if user["USER_ROLE"] != "CUSTOMER":
        return render(request, "login.html", {"next": nxt, "email": email,
                      "error": "Staff accounts sign in at the admin portal."}, 403)
    clear_login_failures(key)
    start_session(request, user)
    db.execute("UPDATE XAA_USER SET LAST_LOGIN = NOW() WHERE USER_ID = %s", (user["USER_ID"],))
    return redirect(nxt)


@router.post("/logout")
async def logout(request: Request):
    await checked_form(request)
    request.session.clear()
    return redirect("/login")


def _passenger_fields(form, prefix="", defaults=None):
    """Validate the passenger fields of a form. Returns a dict of clean values."""
    d = defaults or {}
    g = lambda k: form.get(prefix + k) if form.get(prefix + k) not in (None, "") else d.get(k)  # noqa: E731
    v = {
        "FIRST_NAME": clean_text(g("first_name"), "First name", 40, pattern=NAME_RE),
        "MIDDLE_NAME": clean_text(g("middle_name"), "Middle name", 40, required=False, pattern=NAME_RE),
        "LAST_NAME": clean_text(g("last_name"), "Last name", 40, pattern=NAME_RE),
        "BIRTH_DATE": clean_date(g("birth_date"), "Date of birth"),
        "GENDER": clean_choice(g("gender"), "Gender", ["M", "F"]),
        "NATIONALITY": clean_text(g("nationality"), "Nationality", 30, pattern=NAME_RE),
        "EMAIL": clean_text(g("email"), "E-mail", 60, pattern=EMAIL_RE),
        "PHONE": clean_text(g("phone"), "Phone", 30, pattern=PHONE_RE),
        "STREET": clean_text(g("street"), "Street", 40, pattern=NAME_RE),
        "CITY": clean_text(g("city"), "City", 40, pattern=NAME_RE),
        "REGION": clean_text(g("region"), "Region / state", 40, pattern=NAME_RE),
        "COUNTRY": clean_text(g("country"), "Country", 40, pattern=NAME_RE),
        "POSTAL_CODE": clean_text(g("postal_code"), "Postal code", 20, pattern=NAME_RE),
    }
    if v["BIRTH_DATE"] > date.today() or v["BIRTH_DATE"].year < 1900:
        raise Invalid("Date of birth is not valid.")
    return v


PASSENGER_INSERT = """INSERT INTO XAA_PASSENGER
    (FIRST_NAME, MIDDLE_NAME, LAST_NAME, BIRTH_DATE, GENDER, NATIONALITY, EMAIL, PHONE,
     STREET, CITY, REGION, COUNTRY, POSTAL_CODE)
    VALUES (%(FIRST_NAME)s, %(MIDDLE_NAME)s, %(LAST_NAME)s, %(BIRTH_DATE)s, %(GENDER)s,
            %(NATIONALITY)s, %(EMAIL)s, %(PHONE)s, %(STREET)s, %(CITY)s, %(REGION)s,
            %(COUNTRY)s, %(POSTAL_CODE)s)"""


# ===================================================================== signup
def _signup_page(request, form, nxt, error=None, status=200):
    return render(request, "signup.html", {"form": form, "next": nxt, "error": error,
                  "password_rule": PASSWORD_RULE, "today": date.today()}, status)


@router.get("/signup")
def signup_page(request: Request, next: str = "/"):
    user = current_user(request)
    if user and user["USER_ROLE"] == "CUSTOMER":
        return redirect("/")
    return _signup_page(request, {}, safe_next(next, "/"))


@router.post("/signup")
async def signup_submit(request: Request):
    form = await checked_form(request)
    nxt = safe_next(form.get("next", "/"), "/")
    key = f"s:{request.client.host if request.client else ''}"
    if login_locked(key, MAX_SIGNUPS):
        return _signup_page(request, form, nxt, "Too many sign-ups from your network. Try again in 5 minutes.", 429)
    try:
        p = _passenger_fields(form)
        p["EMAIL"] = p["EMAIL"].lower()  # login looks accounts up in lower case
        if age_on(p["BIRTH_DATE"], date.today()) < 18:
            raise Invalid("You must be 18 or older to create an account.")
        password = form.get("password") or ""
        if not password_ok(password):
            raise Invalid(f"Password is not strong enough. {PASSWORD_RULE}")
        if password != form.get("password2"):
            raise Invalid("The two passwords do not match.")
        record_login_failure(key)  # counts every attempt that reaches the database
        pw_hash = hash_password(password)

        def work(cur):
            # Always a new passenger: linking an existing one by e-mail would let
            # anyone who knows that e-mail take over the passenger's profile.
            cur.execute(PASSENGER_INSERT, p)
            cur.execute("INSERT INTO XAA_USER (EMAIL, PASSWORD_HASH, USER_ROLE, PASSENGER_ID, DISPLAY_NAME, LAST_LOGIN) "
                        "VALUES (%s, %s, 'CUSTOMER', %s, %s, NOW())",
                        (p["EMAIL"], pw_hash, cur.lastrowid, f"{p['FIRST_NAME']} {p['LAST_NAME']}"[:80]))
            return cur.lastrowid

        uid = db.run_with_retry(work)
    except Invalid as e:
        return _signup_page(request, form, nxt, str(e), 400)
    except db.AppError as e:
        return _signup_page(request, form, nxt, str(e), 409)
    except pymysql.err.MySQLError as e:
        if e.args and e.args[0] == 1062:  # XAA_USER_EMAIL_UK; the passenger row is rolled back too
            return _signup_page(request, form, nxt, "An account with this e-mail already exists. Sign in instead.", 409)
        return _signup_page(request, form, nxt, db.friendly_db_error(e), 400)
    start_session(request, {"USER_ID": uid, "USER_ROLE": "CUSTOMER"})
    flash(request, f"Welcome aboard, {p['FIRST_NAME']}! Your account is ready.")
    return redirect(nxt)


# ===================================================================== search
@router.get("/")
def home(request: Request, user=Depends(require_customer), frm: str = "", to: str = "",
         month: str = "", kind: str = "any", adults: str = "2", children: str = "0", tab: str = ""):
    a = _int_or(adults, 2, 1, 8)
    c = _int_or(children, 0, 0, 8)
    # All upcoming trips in one query; filters are applied here for the first
    # render and again in app.js on every change, so filtering needs no reload.
    trips = queries.search_trips(guests=a + c)
    months = sorted({(t["START_TIME"].strftime("%Y-%m"), t["START_TIME"].strftime("%b %Y")) for t in trips})
    month = month if month in {m[0] for m in months} else ""
    kind = kind if kind in ("any", "round", "oneway") else "any"
    from_id = _int_or(frm, None) if frm else None
    to_id = _int_or(to, None) if to else None
    if tab:
        from_id = _int_or(tab, None)
    for t in trips:
        t["MONTH"] = t["START_TIME"].strftime("%Y-%m")
        t["KIND"] = "round" if t["START_PORT_ID"] == t["END_PORT_ID"] else "oneway"
        t["MATCH"] = ((not from_id or t["START_PORT_ID"] == from_id) and (not to_id or t["END_PORT_ID"] == to_id)
                      and (not month or t["MONTH"] == month) and kind in ("any", t["KIND"]))
    start_ports = sorted({(t["START_PORT_ID"], t["START_CITY"]) for t in trips}, key=lambda p: p[1])
    start_ports = [{"PORT_ID": i, "CITY": city} for i, city in start_ports]
    return render(request, "search.html", {
        "trips": trips, "ports": queries.ports(), "months": months, "start_ports": start_ports,
        "q": {"frm": from_id, "to": to_id, "month": month, "kind": kind, "adults": a, "children": c},
        "step": 1,
    })


@router.get("/sailing/{trip_id}")
def sailing(request: Request, trip_id: int, user=Depends(require_customer), adults: str = "2",
            children: str = "0", type: str = "", rooms: str = ""):
    t = queries.trip(trip_id)
    if not t or t["START_TIME"] <= datetime.now():
        return _not_found(request)
    a = _int_or(adults, 2, 1, 8)
    c = _int_or(children, 0, 0, 8)
    guests = a + c
    grid = queries.rate_grid(trip_id)
    all_rooms = queries.trip_rooms(trip_id)
    free = {r["ROOM_NO"]: r for r in all_rooms if r["IS_FREE"]}
    # Let guests remove excess rooms here, but never continue with too many.
    try:
        requested = _parse_rooms(rooms, len(all_rooms))
    except Invalid as e:
        flash(request, str(e), "err")
        requested = []
    selected = [n for n in requested if n in free]
    if len(selected) != len(requested):
        flash(request, "Some rooms are no longer available. Please check your selection.", "err")
    for g in grid:
        g["FREE"] = sum(1 for r in free.values() if r["TYPE_ID"] == g["TYPE_ID"])
    type_id = _int_or(type, None) if type else None
    if type_id not in {g["TYPE_ID"] for g in grid}:
        with_free = [g["TYPE_ID"] for g in grid if g["FREE"]]  # default to a type that has rooms left
        type_id = with_free[0] if with_free else (grid[0]["TYPE_ID"] if grid else None)
    # Every type's rooms go to the page so app.js can switch type / pick rooms
    # without a reload; type_id + selected are just the initial (and no-JS) state.
    for r in all_rooms:  # the room list a click on this card would produce (no-JS link)
        nxt = [n for n in selected if n != r["ROOM_NO"]] if r["ROOM_NO"] in selected else selected + [r["ROOM_NO"]]
        r["TOGGLE"] = ",".join(map(str, nxt))
    capacity = sum(free[n]["BEDS"] for n in selected)
    base = {"adults": a, "children": c, "rooms": ",".join(map(str, selected))}
    return render(request, "sailing.html", {
        "t": t, "stops": queries.trip_stops(trip_id), "grid": grid, "type_id": type_id,
        "all_rooms": all_rooms, "selected": [free[n] for n in selected], "selected_ids": selected,
        "capacity": capacity, "guests": guests, "base": base, "step": 2,
        "ready": selected and capacity >= guests and len(selected) <= guests,
    })


# ============================================================ review / booking
def _review_context(request, user, trip_id, a, c, room_ids):
    t = queries.trip(trip_id)
    if not t or t["START_TIME"] <= datetime.now():
        return None
    free = {r["ROOM_NO"]: r for r in queries.trip_rooms(trip_id) if r["IS_FREE"]}
    if not room_ids or any(n not in free for n in room_ids):
        raise Invalid("A room is unavailable or was just booked. Please choose your rooms again.")
    rooms = [free[n] for n in room_ids]
    me = db.query_one("SELECT * FROM XAA_PASSENGER WHERE PASSENGER_ID = %s", (user["PASSENGER_ID"],))
    # Fill in order, reserving at least one guest for every later room.
    assign = []
    for i, room in enumerate(rooms):
        later_rooms = len(rooms) - i - 1
        count = min(int(room["BEDS"]), a + c - len(assign) - later_rooms)
        assign.extend([room["ROOM_NO"]] * count)
    est = sum((r["PRICE"] or 0) * t["NIGHTS"] * sum(1 for x in assign if x == r["ROOM_NO"]) for r in rooms)
    return {"t": t, "rooms": rooms, "adults": a, "children": c, "guests": a + c, "assign": assign,
            "estimate": est, "posted": False,
            "packages": queries.packages(), "me": me, "step": 3,
            "room_str": ",".join(str(r["ROOM_NO"]) for r in rooms)}


@router.get("/book/{trip_id}")
def review_page(request: Request, trip_id: int, user=Depends(require_customer),
                adults: str = "2", children: str = "0", rooms: str = ""):
    a, c = _int_or(adults, 2, 1, 8), _int_or(children, 0, 0, 8)
    try:
        ctx = _review_context(request, user, trip_id, a, c, _parse_rooms(rooms, a + c))
    except Invalid as e:
        flash(request, str(e), "err")
        return redirect(f"/sailing/{trip_id}?adults={a}&children={c}")
    if not ctx:
        return _not_found(request)
    if sum(r["BEDS"] for r in ctx["rooms"]) < a + c:
        flash(request, "Please select enough beds for everyone in your group.", "err")
        return redirect(f"/sailing/{trip_id}?adults={a}&children={c}")
    ctx["form"] = FormData()
    return render(request, "review.html", ctx)


@router.post("/book/{trip_id}")
async def review_submit(request: Request, trip_id: int, user=Depends(require_customer)):
    form = await checked_form(request)
    a = _int_or(form.get("adults"), 2, 1, 8)
    c = _int_or(form.get("children"), 0, 0, 8)
    try:
        room_ids = _parse_rooms(form.get("rooms"), a + c)
        ctx = _review_context(request, user, trip_id, a, c, room_ids)
    except Invalid as e:
        return templates.TemplateResponse(request, "error.html", {
            "title": "Check your room selection", "message": str(e),
            "rooms_url": f"/sailing/{trip_id}?adults={a}&children={c}",
        }, status_code=400)
    if not ctx:
        return _not_found(request)
    ctx["form"] = form
    ctx["posted"] = True
    n_guests = a + c
    pk_by_id = {p["PACKAGE_ID"]: p for p in ctx["packages"]}
    me = ctx["me"]
    sail_day = ctx["t"]["START_TIME"]
    try:
        guests = []
        for i in range(1, n_guests + 1):
            pre = f"g{i}_"
            if i == 1 and form.get("g1_is_me") == "Y":
                p = {k: me[k] for k in me}
                pid = me["PASSENGER_ID"]
            else:
                p = _passenger_fields(form, pre, defaults={
                    "nationality": me["NATIONALITY"], "email": me["EMAIL"], "phone": me["PHONE"],
                    "street": me["STREET"], "city": me["CITY"], "region": me["REGION"],
                    "country": me["COUNTRY"], "postal_code": me["POSTAL_CODE"],
                })
                pid = None
            room = clean_int(form.get(pre + "room"), f"Guest {i} room")
            if room not in room_ids:
                raise Invalid(f"Guest {i}: choose one of your selected rooms.")
            age = age_on(p["BIRTH_DATE"], sail_day)
            pk_ids = []
            for raw in form.getlist(pre + "pkg"):
                pk = clean_int(raw, "Package")
                if pk not in pk_by_id:
                    raise Invalid("Unknown package.")
                if age < pk_by_id[pk]["MIN_AGE"]:
                    raise Invalid(f"Guest {i} ({p['FIRST_NAME']}) is too young for "
                                  f"{pk_by_id[pk]['PACKAGE_NAME']} (age {pk_by_id[pk]['MIN_AGE']}+).")
                pk_ids.append(pk)
            guests.append({"p": p, "pid": pid, "room": room, "age": age, "pkgs": sorted(set(pk_ids))})

        beds = {r["ROOM_NO"]: r["BEDS"] for r in ctx["rooms"]}
        for rn in room_ids:
            n = sum(1 for g in guests if g["room"] == rn)
            if n == 0:
                raise Invalid(f"Room {rn} has no guests. Remove it or assign someone to it.")
            if n > beds[rn]:
                raise Invalid(f"Room {rn} sleeps {beds[rn]}; you assigned {n} guests.")
        if not any(g["age"] >= 18 for g in guests):
            raise Invalid("At least one guest must be 18 or older.")

        def work(cur):
            # 1) the trip must still be open for booking
            cur.execute("SELECT TRIP_ID FROM XAA_TRIP WHERE TRIP_ID = %s AND START_TIME > NOW() FOR SHARE",
                        (trip_id,))
            if not cur.fetchone():
                raise Invalid("This sailing is no longer open for booking.")
            # 2) lock the chosen staterooms, always in ROOM_NO order so two
            #    customers locking overlapping rooms cannot deadlock each other
            marks = ",".join(["%s"] * len(room_ids))
            cur.execute(f"SELECT ROOM_NO FROM XAA_STATEROOM WHERE ROOM_NO IN ({marks}) "
                        f"ORDER BY ROOM_NO FOR UPDATE", room_ids)
            # 3) with the rooms locked, re-check nobody booked them meanwhile
            cur.execute(f"""SELECT b.ROOM_NO FROM XAA_BOOKING b
                            JOIN XAA_TRAVEL_GROUP g ON g.GROUP_ID = b.GROUP_ID
                            WHERE g.TRIP_ID = %s AND b.ROOM_NO IN ({marks})""",
                        [trip_id] + room_ids)
            taken = [r["ROOM_NO"] for r in cur.fetchall()]
            if taken:
                raise Invalid(f"Sorry, room {taken[0]} was just booked by another guest. Please pick again.")
            if guests[0]["pid"]:
                cur.execute("""SELECT 1 FROM XAA_GUEST gu JOIN XAA_BOOKING b ON b.BOOKING_ID = gu.BOOKING_ID
                               JOIN XAA_TRAVEL_GROUP g ON g.GROUP_ID = b.GROUP_ID
                               WHERE g.TRIP_ID = %s AND gu.PASSENGER_ID = %s""",
                            (trip_id, guests[0]["pid"]))
                if cur.fetchone():
                    raise Invalid("You are already booked on this sailing (see My Trips).")
            # 4) create the travel group, bookings, passengers, guests, purchases
            cur.execute("INSERT INTO XAA_TRAVEL_GROUP (TRIP_ID, BOOKED_BY) VALUES (%s, %s)",
                        (trip_id, user["USER_ID"]))
            gid = cur.lastrowid
            booking_of = {}
            for rn in room_ids:
                cur.execute("INSERT INTO XAA_BOOKING (ROOM_NO, GROUP_ID) VALUES (%s, %s)", (rn, gid))
                booking_of[rn] = cur.lastrowid
            for g in guests:
                pid = g["pid"]
                if not pid:
                    cur.execute(PASSENGER_INSERT, g["p"])
                    pid = cur.lastrowid
                bid = booking_of[g["room"]]
                cur.execute("INSERT INTO XAA_GUEST (BOOKING_ID, PASSENGER_ID) VALUES (%s, %s)", (bid, pid))
                for pk in g["pkgs"]:
                    cur.execute("INSERT INTO XAA_PURCHASE (PACKAGE_ID, BOOKING_ID, PASSENGER_ID) "
                                "VALUES (%s, %s, %s)", (pk, bid, pid))
            return gid

        # READ COMMITTED: once the room rows are locked, the re-check sees the
        # latest committed bookings; deadlock victims are retried automatically.
        gid = db.run_with_retry(work, attempts=3, isolation="READ COMMITTED")
    except Invalid as e:
        ctx["error"] = str(e)
        return render(request, "review.html", ctx, 400)
    except db.AppError as e:
        ctx["error"] = str(e)
        return render(request, "review.html", ctx, 409)
    except pymysql.err.MySQLError as e:
        ctx["error"] = db.friendly_db_error(e)
        return render(request, "review.html", ctx, 400)
    flash(request, f"Booking confirmed! Travel group {gid} is reserved. Complete your payment below.")
    return redirect(f"/trips/{gid}/checkout")


# =================================================================== checkout
@router.get("/trips/{group_id}/checkout")
def checkout(request: Request, group_id: int, user=Depends(require_customer)):
    try:
        _owned_group(user, group_id)
    except _NotFound:
        return _not_found(request)
    d = queries.group_detail(group_id)
    return render(request, "checkout.html", {"d": d, "methods": queries.PAY_METHODS, "step": 4})


@router.post("/trips/{group_id}/checkout")
async def checkout_submit(request: Request, group_id: int, user=Depends(require_customer)):
    form = await checked_form(request)
    try:
        _owned_group(user, group_id)
    except _NotFound:
        return _not_found(request)
    d = queries.group_detail(group_id)
    try:
        method = clean_choice(form.get("method"), "Payment method", queries.PAY_METHODS)
        amount = d["bal"]["BALANCE"]
        if amount <= 0:
            raise Invalid("Nothing is due on this booking.")
        # The payment is written by a stored procedure that locks the group
        # and re-checks the balance inside the database.
        pay_id = db.record_payment(group_id, amount, method)
    except db.PaymentUnconfirmed as e:
        flash(request, str(e), "err")
        tab = "completed" if d["trip"]["END_TIME"] < datetime.now() else "upcoming"
        return redirect(f"/trips?tab={tab}&group={group_id}")
    except Invalid as e:
        return render(request, "checkout.html", {"d": d, "methods": queries.PAY_METHODS, "step": 4,
                                                  "error": str(e)}, 400)
    except pymysql.err.MySQLError as e:
        return render(request, "checkout.html", {"d": d, "methods": queries.PAY_METHODS, "step": 4,
                                                  "error": db.friendly_db_error(e)}, 400)
    flash(request, f"Payment received - receipt #{pay_id} for {amount:,.2f} USD.")
    return redirect(f"/trips?group={group_id}")


# =================================================================== my trips
@router.get("/trips")
def my_trips(request: Request, user=Depends(require_customer), tab: str = "upcoming", group: str = ""):
    tab = "completed" if tab == "completed" else "upcoming"
    groups = db.query(
        """SELECT gb.*, t.START_TIME, t.END_TIME, sp.CITY AS START_CITY, ep.CITY AS END_CITY,
                  (t.END_TIME < NOW()) AS DONE
           FROM XAA_V_GROUP_BALANCE gb
           JOIN XAA_TRIP t ON t.TRIP_ID = gb.TRIP_ID
           JOIN XAA_PORT sp ON sp.PORT_ID = t.START_PORT_ID
           JOIN XAA_PORT ep ON ep.PORT_ID = t.END_PORT_ID
           WHERE gb.BOOKED_BY = %s ORDER BY t.START_TIME, gb.GROUP_ID""",
        (user["USER_ID"],),
    )
    shown = [g for g in groups if bool(g["DONE"]) == (tab == "completed")]
    stats = {
        "groups": len(groups),
        "guests": sum(g["GUESTS"] for g in groups),
        "upcoming": len({g["TRIP_ID"] for g in groups if not g["DONE"]}),
        "billed": sum(g["BILLED"] for g in groups),
        "paid": sum(g["PAID"] for g in groups),
    }
    stats["outstanding"] = stats["billed"] - stats["paid"]
    sel = _int_or(group, None) if group else None
    if sel not in {g["GROUP_ID"] for g in shown}:
        sel = shown[0]["GROUP_ID"] if shown else None
    d = queries.group_detail(sel) if sel else None
    return render(request, "trips.html", {"groups": shown, "stats": stats, "d": d, "sel": sel,
                                          "tab": tab, "now": datetime.now()})


@router.get("/trips/{group_id}/receipt/{payment_id}")
def receipt(request: Request, group_id: int, payment_id: int, user=Depends(require_customer)):
    try:
        _owned_group(user, group_id)
    except _NotFound:
        return _not_found(request)
    pay = db.query_one("SELECT * FROM XAA_PAYMENT WHERE PAYMENT_ID = %s AND GROUP_ID = %s",
                       (payment_id, group_id))
    if not pay:
        return _not_found(request)
    return render(request, "receipt.html", {"pay": pay, "d": queries.group_detail(group_id)})


@router.get("/trips/{group_id}/addons")
def addons_page(request: Request, group_id: int, user=Depends(require_customer)):
    try:
        _owned_group(user, group_id)
    except _NotFound:
        return _not_found(request)
    d = queries.group_detail(group_id)
    return render(request, "addons.html", {"d": d, "packages": queries.packages()})


@router.post("/trips/{group_id}/addons")
async def addons_submit(request: Request, group_id: int, user=Depends(require_customer)):
    form = await checked_form(request)
    try:
        _owned_group(user, group_id)
    except _NotFound:
        return _not_found(request)
    d = queries.group_detail(group_id)
    pk_by_id = {p["PACKAGE_ID"]: p for p in queries.packages()}
    try:
        if d["trip"]["START_TIME"] <= datetime.now():
            raise Invalid("Guests and add-ons can only be changed before the ship sails.")
        sail_day = d["trip"]["START_TIME"]
        wanted, edits = [], []
        for g in d["guests"]:
            pre = f"g{g['PASSENGER_ID']}_"
            first = clean_text(form.get(pre + "first_name"), "First name", 40, pattern=NAME_RE)
            middle = clean_text(form.get(pre + "middle_name"), "Middle name", 40, required=False, pattern=NAME_RE)
            last = clean_text(form.get(pre + "last_name"), "Last name", 40, pattern=NAME_RE)
            birth = clean_date(form.get(pre + "birth_date"), "Date of birth")
            gender = clean_choice(form.get(pre + "gender"), "Gender", ["M", "F"])
            if birth > date.today() or birth.year < 1900:
                raise Invalid("Date of birth is not valid.")
            g["AGE_AT_SAILING"] = age_on(birth, sail_day)
            g["FIRST_NAME"] = first
            edits.append((g["PASSENGER_ID"], first, middle, last, birth, gender))
            key = f"pkg_{g['BOOKING_ID']}_{g['PASSENGER_ID']}"
            for raw in form.getlist(key):
                pk = clean_int(raw, "Package")
                if pk not in pk_by_id:
                    raise Invalid("Unknown package.")
                if g["AGE_AT_SAILING"] < pk_by_id[pk]["MIN_AGE"]:
                    raise Invalid(f"{g['FIRST_NAME']} is too young for {pk_by_id[pk]['PACKAGE_NAME']}.")
                wanted.append((pk, g["BOOKING_ID"], g["PASSENGER_ID"]))

        def work(cur):
            cur.execute("SELECT GROUP_ID FROM XAA_TRAVEL_GROUP WHERE GROUP_ID = %s FOR UPDATE", (group_id,))
            for pid, first, middle, last, birth, gender in edits:
                # guest details are changed through the stored procedure
                cur.execute("CALL XAA_SP_UPDATE_GUEST_DETAILS(%s, %s, %s, %s, %s, %s)",
                            (pid, first, middle, last, birth, gender))
            cur.execute("""DELETE pu FROM XAA_PURCHASE pu JOIN XAA_BOOKING b ON b.BOOKING_ID = pu.BOOKING_ID
                           WHERE b.GROUP_ID = %s""", (group_id,))
            if wanted:
                cur.executemany("INSERT INTO XAA_PURCHASE (PACKAGE_ID, BOOKING_ID, PASSENGER_ID) "
                                "VALUES (%s, %s, %s)", sorted(set(wanted)))
            cur.execute("SELECT BILLED, PAID FROM XAA_V_GROUP_BALANCE WHERE GROUP_ID = %s", (group_id,))
            b = cur.fetchone()
            if b["BILLED"] < b["PAID"]:
                raise Invalid("These changes would lower the total below what was already paid.")

        db.run_with_retry(work)
    except (Invalid, db.AppError) as e:
        return render(request, "addons.html", {"d": d, "packages": queries.packages(), "error": str(e)}, 400)
    except pymysql.err.MySQLError as e:
        return render(request, "addons.html", {"d": d, "packages": queries.packages(),
                                               "error": db.friendly_db_error(e)}, 400)
    flash(request, "Guests and add-ons were updated.")
    return redirect(f"/trips?group={group_id}")


# ==================================================================== onboard
@router.get("/onboard")
def onboard(request: Request, user=Depends(require_customer), vtype: str = "",
            open24: str = "", noage: str = "", page: str = "1"):
    serves = request.query_params.getlist("serves")
    rows = queries.venues(vtype, serves, open24 == "1", noage == "1")
    per = 10
    pages = max(1, (len(rows) + per - 1) // per)
    pg = _int_or(page, 1, 1, pages)
    counts = db.query("SELECT VENUE_TYPE, COUNT(*) AS N FROM XAA_VENUE GROUP BY VENUE_TYPE")
    return render(request, "onboard.html", {
        "venues": rows[(pg - 1) * per: pg * per], "total": len(rows), "page": pg, "pages": pages,
        "f": {"vtype": vtype, "serves": serves, "open24": open24 == "1", "noage": noage == "1"},
        "counts": {c["VENUE_TYPE"]: c["N"] for c in counts},
    })
