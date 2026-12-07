"""Read-only SQL shared by the customer site and the admin portal."""
from collections import OrderedDict
from datetime import datetime
from decimal import Decimal

from . import db

LOCATIONS = ["Forward", "Aft", "Left", "Right"]
PAY_METHODS = ["Credit Card", "Bank Transfer"]

_TRIP_COLS = """
    t.TRIP_ID, t.START_TIME, t.END_TIME, t.START_PORT_ID, t.END_PORT_ID,
    sp.PORT_NAME AS START_PORT, sp.CITY AS START_CITY,
    ep.PORT_NAME AS END_PORT, ep.CITY AS END_CITY,
    DATEDIFF(DATE(t.END_TIME), DATE(t.START_TIME)) AS NIGHTS
"""

_ROOM_FREE = """
    NOT EXISTS (SELECT 1 FROM XAA_BOOKING b
                JOIN XAA_TRAVEL_GROUP g ON g.GROUP_ID = b.GROUP_ID
                WHERE g.TRIP_ID = t.TRIP_ID AND b.ROOM_NO = s.ROOM_NO)
"""


def ports():
    return db.query("SELECT PORT_ID, PORT_NAME, CITY, COUNTRY FROM XAA_PORT ORDER BY CITY")


def sailing_months():
    rows = db.query(
        "SELECT DISTINCT YEAR(START_TIME) AS Y, MONTH(START_TIME) AS M "
        "FROM XAA_TRIP WHERE START_TIME > NOW() ORDER BY Y, M"
    )
    return [(f"{r['Y']}-{r['M']:02d}", datetime(r["Y"], r["M"], 1).strftime("%b %Y")) for r in rows]


def search_trips(from_port=None, to_port=None, month=None, trip_kind="any", guests=1):
    where = ["t.START_TIME > NOW()"]
    params = []
    if from_port:
        where.append("t.START_PORT_ID = %s")
        params.append(from_port)
    if to_port:
        where.append("t.END_PORT_ID = %s")
        params.append(to_port)
    if month:
        y, m = map(int, month.split("-"))
        start = datetime(y, m, 1)
        end = datetime(y + (m == 12), (m % 12) + 1, 1)
        where.append("t.START_TIME >= %s AND t.START_TIME < %s")
        params += [start, end]
    if trip_kind == "round":
        where.append("t.START_PORT_ID = t.END_PORT_ID")
    elif trip_kind == "oneway":
        where.append("t.START_PORT_ID <> t.END_PORT_ID")
    sql = f"""
        SELECT {_TRIP_COLS},
          (SELECT MIN(r.PRICE) FROM XAA_RATE r WHERE r.TRIP_ID = t.TRIP_ID) AS MIN_PRICE,
          (SELECT GROUP_CONCAT(p.CITY ORDER BY ps.STOP_NO SEPARATOR '|')
             FROM XAA_PORT_STOP ps JOIN XAA_PORT p ON p.PORT_ID = ps.PORT_ID
            WHERE ps.TRIP_ID = t.TRIP_ID) AS STOPS,
          (SELECT COUNT(*) FROM XAA_STATEROOM s WHERE {_ROOM_FREE}) AS ROOMS_LEFT,
          (SELECT COALESCE(SUM(rt.BEDS), 0) FROM XAA_STATEROOM s
             JOIN XAA_ROOM_TYPE rt ON rt.TYPE_ID = s.TYPE_ID WHERE {_ROOM_FREE}) AS BEDS_LEFT
        FROM XAA_TRIP t
        JOIN XAA_PORT sp ON sp.PORT_ID = t.START_PORT_ID
        JOIN XAA_PORT ep ON ep.PORT_ID = t.END_PORT_ID
        WHERE {' AND '.join(where)}
        ORDER BY t.START_TIME
    """
    rows = db.query(sql, params)
    for r in rows:
        r["STOP_LIST"] = r["STOPS"].split("|") if r["STOPS"] else []
        r["FITS"] = int(r["BEDS_LEFT"]) >= guests
    return rows


def trip(trip_id):
    return db.query_one(
        f"""SELECT {_TRIP_COLS}, sp.AIRPORT AS START_AIRPORT, sp.PARKING AS START_PARKING,
                   sp.STREET AS START_STREET,
                   (SELECT MIN(r.PRICE) FROM XAA_RATE r WHERE r.TRIP_ID = t.TRIP_ID) AS MIN_PRICE
            FROM XAA_TRIP t
            JOIN XAA_PORT sp ON sp.PORT_ID = t.START_PORT_ID
            JOIN XAA_PORT ep ON ep.PORT_ID = t.END_PORT_ID
            WHERE t.TRIP_ID = %s""",
        (trip_id,),
    )


def trip_stops(trip_id):
    return db.query(
        """SELECT ps.STOP_NO, ps.ARRIVAL, ps.DEPARTURE, p.PORT_ID, p.PORT_NAME, p.CITY, p.COUNTRY
           FROM XAA_PORT_STOP ps JOIN XAA_PORT p ON p.PORT_ID = ps.PORT_ID
           WHERE ps.TRIP_ID = %s ORDER BY ps.STOP_NO""",
        (trip_id,),
    )


def rate_grid(trip_id):
    rows = db.query(
        """SELECT rt.TYPE_ID, rt.TYPE_NAME, rt.SIZE, rt.BEDS, rt.BATHS, rt.BALCONIES,
                  r.LOCATION, r.PRICE
           FROM XAA_ROOM_TYPE rt
           JOIN XAA_RATE r ON r.TYPE_ID = rt.TYPE_ID AND r.TRIP_ID = %s
           ORDER BY rt.SIZE DESC, rt.TYPE_ID""",
        (trip_id,),
    )
    grid = OrderedDict()
    for r in rows:
        g = grid.setdefault(
            r["TYPE_ID"],
            {k: r[k] for k in ("TYPE_ID", "TYPE_NAME", "SIZE", "BEDS", "BATHS", "BALCONIES")}
            | {"PRICES": {}},
        )
        g["PRICES"][r["LOCATION"]] = r["PRICE"]
    return list(grid.values())


def trip_rooms(trip_id):
    """Every stateroom with its price on this trip and whether it is still free."""
    return db.query(
        f"""SELECT s.ROOM_NO, s.FLOOR, s.LOCATION, s.TYPE_ID, rt.TYPE_NAME, rt.BEDS,
                   r.PRICE, {_ROOM_FREE} AS IS_FREE
            FROM XAA_STATEROOM s
            JOIN XAA_ROOM_TYPE rt ON rt.TYPE_ID = s.TYPE_ID
            JOIN XAA_TRIP t ON t.TRIP_ID = %s
            LEFT JOIN XAA_RATE r ON r.TRIP_ID = t.TRIP_ID AND r.TYPE_ID = s.TYPE_ID
                                AND r.LOCATION = s.LOCATION
            ORDER BY s.ROOM_NO""",
        (trip_id,),
    )


def packages():
    return db.query(
        "SELECT PACKAGE_ID, PACKAGE_NAME, PRICE, PRICE_BASIS, MIN_AGE FROM XAA_PACKAGE ORDER BY PACKAGE_ID"
    )


def group_balance(group_id):
    return db.query_one("SELECT * FROM XAA_V_GROUP_BALANCE WHERE GROUP_ID = %s", (group_id,))


def group_detail(group_id):
    """Everything needed to show one travel group: rooms, guests, packages, fares, payments."""
    bal = group_balance(group_id)
    if not bal:
        return None
    t = trip(bal["TRIP_ID"])
    guests = db.query(
        """SELECT c.BOOKING_ID, c.ROOM_NO, c.PASSENGER_ID, c.AGE_AT_SAILING, c.NIGHTLY_RATE,
                  c.ROOM_CHARGE, c.NIGHTS, p.FIRST_NAME, p.MIDDLE_NAME, p.LAST_NAME,
                  p.BIRTH_DATE, p.GENDER, p.EMAIL, s.FLOOR, s.LOCATION, rt.TYPE_NAME, rt.BEDS
           FROM XAA_V_GUEST_CHARGE c
           JOIN XAA_PASSENGER p ON p.PASSENGER_ID = c.PASSENGER_ID
           JOIN XAA_STATEROOM s ON s.ROOM_NO = c.ROOM_NO
           JOIN XAA_ROOM_TYPE rt ON rt.TYPE_ID = s.TYPE_ID
           WHERE c.GROUP_ID = %s ORDER BY c.ROOM_NO, c.AGE_AT_SAILING DESC, p.PASSENGER_ID""",
        (group_id,),
    )
    empty_rooms = db.query(
        """SELECT b.BOOKING_ID, b.ROOM_NO, s.FLOOR, s.LOCATION, rt.TYPE_NAME, rt.BEDS
           FROM XAA_BOOKING b JOIN XAA_STATEROOM s ON s.ROOM_NO = b.ROOM_NO
           JOIN XAA_ROOM_TYPE rt ON rt.TYPE_ID = s.TYPE_ID
           WHERE b.GROUP_ID = %s
             AND NOT EXISTS (SELECT 1 FROM XAA_GUEST g WHERE g.BOOKING_ID = b.BOOKING_ID)""",
        (group_id,),
    )
    purchases = db.query(
        """SELECT PACKAGE_ID, BOOKING_ID, PASSENGER_ID, PACKAGE_NAME, PRICE, PRICE_BASIS,
                  NIGHTS, PACKAGE_CHARGE
           FROM XAA_V_PURCHASE_CHARGE WHERE GROUP_ID = %s ORDER BY PACKAGE_ID""",
        (group_id,),
    )
    payments = db.query(
        "SELECT PAYMENT_ID, PAYMENT_DATE, AMOUNT, METHOD FROM XAA_PAYMENT "
        "WHERE GROUP_ID = %s ORDER BY PAYMENT_DATE, PAYMENT_ID",
        (group_id,),
    )
    by_guest = {}
    for p in purchases:
        by_guest.setdefault((p["BOOKING_ID"], p["PASSENGER_ID"]), []).append(p)

    rooms = OrderedDict()
    for g in guests:
        room = rooms.setdefault(
            g["ROOM_NO"],
            {"ROOM_NO": g["ROOM_NO"], "BOOKING_ID": g["BOOKING_ID"], "FLOOR": g["FLOOR"],
             "LOCATION": g["LOCATION"], "TYPE_NAME": g["TYPE_NAME"], "BEDS": g["BEDS"],
             "RATE": g["NIGHTLY_RATE"], "GUESTS": [], "CHARGE": 0, "PAYING": 0, "FREE": 0},
        )
        g["PACKAGES"] = by_guest.get((g["BOOKING_ID"], g["PASSENGER_ID"]), [])
        room["GUESTS"].append(g)
        room["CHARGE"] += g["ROOM_CHARGE"] or 0
        if g["ROOM_CHARGE"]:
            room["PAYING"] += 1
        else:
            room["FREE"] += 1
    for e in empty_rooms:
        rooms[e["ROOM_NO"]] = dict(e, RATE=None, GUESTS=[], CHARGE=0, PAYING=0, FREE=0)

    # fare breakdown: packages grouped by package
    pk_lines = OrderedDict()
    for p in purchases:
        line = pk_lines.setdefault(
            p["PACKAGE_ID"],
            {"NAME": p["PACKAGE_NAME"], "PRICE": p["PRICE"], "BASIS": p["PRICE_BASIS"],
             "NIGHTS": p["NIGHTS"], "COUNT": 0, "AMOUNT": 0},
        )
        line["COUNT"] += 1
        line["AMOUNT"] += p["PACKAGE_CHARGE"]

    bal["BALANCE"] = bal["BILLED"] - bal["PAID"]
    bal["DEPOSIT"] = min((bal["BILLED"] * Decimal("0.30")).quantize(Decimal("0.01")), bal["BALANCE"])
    return {
        "bal": bal,
        "trip": t,
        "stops": trip_stops(bal["TRIP_ID"]),
        "rooms": list(rooms.values()),
        "guests": guests,
        "package_lines": list(pk_lines.values()),
        "payments": payments,
    }


def venues(vtype=None, serves=None, open24=False, noage=False):
    where, params = ["1=1"], []
    if vtype in ("Activity", "Restaurant"):
        where.append("v.VENUE_TYPE = %s")
        params.append(vtype)
    col = {"breakfast": "BREAKFAST", "lunch": "LUNCH", "dinner": "DINNER",
           "light": "LIGHT_FOOD", "alcohol": "ALCOHOL"}
    for s in serves or []:
        if s in col:  # column name comes from this whitelist, never from the user
            where.append(f"r.{col[s]} = 'Y'")
    if open24:
        where.append("v.IS_24H = 'Y'")
    if noage:
        where.append("COALESCE(v.MIN_AGE, 0) = 0")
    return db.query(
        f"""SELECT v.*, a.ACTIVITY_NAME, r.RESTAURANT_NAME, r.RESTAURANT_TYPE,
                   r.BREAKFAST, r.LUNCH, r.DINNER, r.LIGHT_FOOD, r.ALCOHOL,
                   COALESCE(a.ACTIVITY_NAME, r.RESTAURANT_NAME) AS NAME
            FROM XAA_VENUE v
            LEFT JOIN XAA_ACTIVITY a ON a.VENUE_ID = v.VENUE_ID
            LEFT JOIN XAA_RESTAURANT r ON r.VENUE_ID = v.VENUE_ID
            WHERE {' AND '.join(where)}
            ORDER BY v.VENUE_TYPE DESC, v.FLOOR, NAME""",
        params,
    )
