"""Table definitions that drive the admin portal's generic CRUD screens.

Table and column names used in SQL come ONLY from this file (a whitelist),
never from the browser; all values are bound as %s parameters.
"""
from datetime import datetime

from .security import Invalid

LOC = ["Forward", "Aft", "Left", "Right"]
YN = ["Y", "N"]


def F(col, label, kind="text", **kw):
    d = {"col": col, "label": label, "kind": kind, "required": True}
    d.update(kw)
    return d


TRIP_OPTS = """SELECT t.TRIP_ID AS V, CONCAT('Trip ', t.TRIP_ID, ' · ', DATE_FORMAT(t.START_TIME, '%%d %%b %%Y'),
               ' · ', sp.CITY, ' → ', ep.CITY) AS L
               FROM XAA_TRIP t JOIN XAA_PORT sp ON sp.PORT_ID = t.START_PORT_ID
               JOIN XAA_PORT ep ON ep.PORT_ID = t.END_PORT_ID ORDER BY t.START_TIME"""
PORT_OPTS = "SELECT PORT_ID AS V, CONCAT(PORT_NAME, ' (', COUNTRY, ')') AS L FROM XAA_PORT ORDER BY PORT_NAME"
TYPE_OPTS = "SELECT TYPE_ID AS V, TYPE_NAME AS L FROM XAA_ROOM_TYPE ORDER BY TYPE_ID"
ROOM_OPTS = """SELECT s.ROOM_NO AS V, CONCAT('Room ', s.ROOM_NO, ' · ', rt.TYPE_NAME, ' · ', s.LOCATION) AS L
               FROM XAA_STATEROOM s JOIN XAA_ROOM_TYPE rt ON rt.TYPE_ID = s.TYPE_ID ORDER BY s.ROOM_NO"""
GROUP_OPTS = """SELECT GROUP_ID AS V, CONCAT('G-', GROUP_ID, ' · Trip ', TRIP_ID) AS L
                FROM XAA_TRAVEL_GROUP ORDER BY GROUP_ID DESC"""
BOOKING_OPTS = """SELECT b.BOOKING_ID AS V, CONCAT('Booking ', b.BOOKING_ID, ' · G-', b.GROUP_ID, ' · Room ', b.ROOM_NO) AS L
                  FROM XAA_BOOKING b ORDER BY b.BOOKING_ID DESC"""
PASSENGER_OPTS = """SELECT PASSENGER_ID AS V, CONCAT(PASSENGER_ID, ' · ', FIRST_NAME, ' ', LAST_NAME) AS L
                    FROM XAA_PASSENGER ORDER BY PASSENGER_ID DESC"""
PACKAGE_OPTS = "SELECT PACKAGE_ID AS V, CONCAT(PACKAGE_NAME, ' (', MIN_AGE, '+)') AS L FROM XAA_PACKAGE ORDER BY PACKAGE_ID"
VENUE_ACT_OPTS = "SELECT VENUE_ID AS V, CONCAT('Venue ', VENUE_ID, ' · deck ', FLOOR) AS L FROM XAA_VENUE WHERE VENUE_TYPE = 'Activity' ORDER BY VENUE_ID"
VENUE_RES_OPTS = "SELECT VENUE_ID AS V, CONCAT('Venue ', VENUE_ID, ' · deck ', FLOOR) AS L FROM XAA_VENUE WHERE VENUE_TYPE = 'Restaurant' ORDER BY VENUE_ID"
USER_OPTS = "SELECT USER_ID AS V, CONCAT(USER_ID, ' · ', EMAIL) AS L FROM XAA_USER WHERE USER_ROLE = 'CUSTOMER' ORDER BY USER_ID"


# ------------------------------------------------------------- business hooks
# Each hook runs inside the same transaction as the write, after row locks.
def _trip_check(cur, v, old):
    if v["END_TIME"] <= v["START_TIME"]:
        raise Invalid("A trip must end after it starts.")
    cur.execute("SELECT TRIP_ID FROM XAA_TRIP ORDER BY TRIP_ID FOR UPDATE")  # serialise schedule edits
    cur.execute(
        """SELECT TRIP_ID FROM XAA_TRIP WHERE START_TIME < %s AND END_TIME > %s
           AND TRIP_ID <> %s LIMIT 1""",
        (v["END_TIME"], v["START_TIME"], (old or {}).get("TRIP_ID") or 0),
    )
    r = cur.fetchone()
    if r:
        raise Invalid(f"CARE has one ship: this overlaps trip {r['TRIP_ID']}.")


def _stop_check(cur, v, old):
    cur.execute("SELECT START_TIME, END_TIME FROM XAA_TRIP WHERE TRIP_ID = %s", (v["TRIP_ID"],))
    t = cur.fetchone()
    if t and not (t["START_TIME"] < v["ARRIVAL"] < v["DEPARTURE"] < t["END_TIME"]):
        raise Invalid("A port stop must fall between the trip's start and end.")


def _booking_check(cur, v, old):
    cur.execute("SELECT ROOM_NO FROM XAA_STATEROOM WHERE ROOM_NO = %s FOR UPDATE", (v["ROOM_NO"],))
    cur.execute(
        """SELECT b.BOOKING_ID FROM XAA_BOOKING b
           JOIN XAA_TRAVEL_GROUP g ON g.GROUP_ID = b.GROUP_ID
           WHERE b.ROOM_NO = %s AND b.BOOKING_ID <> %s
             AND g.TRIP_ID = (SELECT TRIP_ID FROM XAA_TRAVEL_GROUP WHERE GROUP_ID = %s)""",
        (v["ROOM_NO"], (old or {}).get("BOOKING_ID") or 0, v["GROUP_ID"]),
    )
    r = cur.fetchone()
    if r:
        raise Invalid(f"Room {v['ROOM_NO']} is already booked on that trip (booking {r['BOOKING_ID']}).")


def _guest_check(cur, v, old):
    cur.execute(
        """SELECT b.BOOKING_ID, rt.BEDS, g.TRIP_ID FROM XAA_BOOKING b
           JOIN XAA_STATEROOM s ON s.ROOM_NO = b.ROOM_NO
           JOIN XAA_ROOM_TYPE rt ON rt.TYPE_ID = s.TYPE_ID
           JOIN XAA_TRAVEL_GROUP g ON g.GROUP_ID = b.GROUP_ID
           WHERE b.BOOKING_ID = %s FOR UPDATE""",
        (v["BOOKING_ID"],),
    )
    b = cur.fetchone()
    if not b:
        raise Invalid("Booking not found.")
    cur.execute("SELECT COUNT(*) AS N FROM XAA_GUEST WHERE BOOKING_ID = %s", (v["BOOKING_ID"],))
    if cur.fetchone()["N"] >= b["BEDS"]:
        raise Invalid(f"That stateroom sleeps only {b['BEDS']}.")
    cur.execute(
        """SELECT 1 FROM XAA_GUEST gu JOIN XAA_BOOKING bk ON bk.BOOKING_ID = gu.BOOKING_ID
           JOIN XAA_TRAVEL_GROUP g ON g.GROUP_ID = bk.GROUP_ID
           WHERE g.TRIP_ID = %s AND gu.PASSENGER_ID = %s""",
        (b["TRIP_ID"], v["PASSENGER_ID"]),
    )
    if cur.fetchone():
        raise Invalid("That passenger is already a guest on this trip.")


def _purchase_check(cur, v, old):
    cur.execute(
        """SELECT TIMESTAMPDIFF(YEAR, p.BIRTH_DATE, DATE(t.START_TIME)) AS AGE, pk.MIN_AGE, pk.PACKAGE_NAME
           FROM XAA_GUEST gu JOIN XAA_PASSENGER p ON p.PASSENGER_ID = gu.PASSENGER_ID
           JOIN XAA_BOOKING b ON b.BOOKING_ID = gu.BOOKING_ID
           JOIN XAA_TRAVEL_GROUP g ON g.GROUP_ID = b.GROUP_ID
           JOIN XAA_TRIP t ON t.TRIP_ID = g.TRIP_ID
           JOIN XAA_PACKAGE pk ON pk.PACKAGE_ID = %s
           WHERE gu.BOOKING_ID = %s AND gu.PASSENGER_ID = %s""",
        (v["PACKAGE_ID"], v["BOOKING_ID"], v["PASSENGER_ID"]),
    )
    r = cur.fetchone()
    if not r:
        raise Invalid("That passenger is not a guest in that booking.")
    if r["AGE"] < r["MIN_AGE"]:
        raise Invalid(f"{r['PACKAGE_NAME']} needs age {r['MIN_AGE']}+; this guest is {r['AGE']} at sailing.")


def _venue_check(cur, v, old):
    if v["IS_24H"] == "Y":
        v["OPEN_TIME"] = v["CLOSE_TIME"] = None
    elif not v.get("OPEN_TIME") or not v.get("CLOSE_TIME"):
        raise Invalid("Enter opening and closing times, or mark the venue as open 24 hours.")


ENTITIES = {
    # ------------------------------------------------------------- voyages
    "trips": dict(
        title="Trips", table="XAA_TRIP", pk=["TRIP_ID"], auto=True, tabs="voyages", hook=_trip_check,
        intro="One ship, so sailings can't overlap. Each trip should start where the previous one ended.",
        fields=[F("START_TIME", "Sails out", "datetime"), F("END_TIME", "Docks", "datetime"),
                F("START_PORT_ID", "Start port", "fk", opts=PORT_OPTS), F("END_PORT_ID", "End port", "fk", opts=PORT_OPTS)],
        list_sql="""SELECT t.TRIP_ID, CONCAT(sp.PORT_NAME, ' → ', ep.PORT_NAME) AS ROUTE,
                    t.START_TIME, t.END_TIME, DATEDIFF(DATE(t.END_TIME), DATE(t.START_TIME)) AS NIGHTS,
                    (SELECT COUNT(*) FROM XAA_PORT_STOP ps WHERE ps.TRIP_ID = t.TRIP_ID) AS STOPS,
                    (SELECT COUNT(*) FROM XAA_TRAVEL_GROUP g WHERE g.TRIP_ID = t.TRIP_ID) AS GROUPS_,
                    (SELECT COUNT(*) FROM XAA_GUEST gu JOIN XAA_BOOKING b ON b.BOOKING_ID = gu.BOOKING_ID
                       JOIN XAA_TRAVEL_GROUP g ON g.GROUP_ID = b.GROUP_ID WHERE g.TRIP_ID = t.TRIP_ID) AS GUESTS
                    FROM XAA_TRIP t JOIN XAA_PORT sp ON sp.PORT_ID = t.START_PORT_ID
                    JOIN XAA_PORT ep ON ep.PORT_ID = t.END_PORT_ID""",
        cols=[("TRIP_ID", "Trip"), ("ROUTE", "Route"), ("START_TIME", "Sails"), ("END_TIME", "Returns"),
              ("NIGHTS", "Nights"), ("STOPS", "Stops"), ("GROUPS_", "Groups"), ("GUESTS", "Guests")],
        search=["TRIP_ID", "ROUTE"], order="START_TIME",
    ),
    "stops": dict(
        title="Port stops", table="XAA_PORT_STOP", pk=["TRIP_ID", "STOP_NO"], auto=False, tabs="voyages", hook=_stop_check,
        fields=[F("TRIP_ID", "Trip", "fk", opts=TRIP_OPTS), F("STOP_NO", "Stop number", "int", lo=1, hi=99),
                F("PORT_ID", "Port", "fk", opts=PORT_OPTS), F("ARRIVAL", "Arrival", "datetime"),
                F("DEPARTURE", "Departure", "datetime")],
        list_sql="""SELECT ps.TRIP_ID, ps.STOP_NO, p.PORT_NAME, ps.ARRIVAL, ps.DEPARTURE, ps.PORT_ID
                    FROM XAA_PORT_STOP ps JOIN XAA_PORT p ON p.PORT_ID = ps.PORT_ID""",
        cols=[("TRIP_ID", "Trip"), ("STOP_NO", "Stop"), ("PORT_NAME", "Port"), ("ARRIVAL", "Arrives"), ("DEPARTURE", "Departs")],
        search=["TRIP_ID", "PORT_NAME"], order="TRIP_ID, STOP_NO", filter_col="TRIP_ID",
    ),
    "ports": dict(
        title="Ports", table="XAA_PORT", pk=["PORT_ID"], auto=True,
        fields=[F("PORT_NAME", "Port name", max=40), F("STREET", "Street", max=50), F("CITY", "City", max=40),
                F("REGION", "Region / state", max=40), F("COUNTRY", "Country", max=40),
                F("POSTAL_CODE", "Postal code", max=20), F("AIRPORT", "Nearest airport", max=40),
                F("PARKING", "Parking spaces", "int", lo=0, hi=9999)],
        cols=[("PORT_ID", "ID"), ("PORT_NAME", "Port"), ("CITY", "City"), ("COUNTRY", "Country"),
              ("AIRPORT", "Airport"), ("PARKING", "Parking")],
        search=["PORT_NAME", "CITY", "COUNTRY"], order="PORT_ID",
    ),
    "rates": dict(
        title="Rates", table="XAA_RATE", pk=["TRIP_ID", "TYPE_ID", "LOCATION"], auto=False,
        intro="Nightly price per chargeable guest, by trip, stateroom type and location.",
        fields=[F("TRIP_ID", "Trip", "fk", opts=TRIP_OPTS), F("TYPE_ID", "Room type", "fk", opts=TYPE_OPTS),
                F("LOCATION", "Location", "choice", choices=LOC), F("PRICE", "Price per night (USD)", "dec", lo=0.01, hi=99999)],
        list_sql="""SELECT r.TRIP_ID, r.TYPE_ID, rt.TYPE_NAME, r.LOCATION, r.PRICE
                    FROM XAA_RATE r JOIN XAA_ROOM_TYPE rt ON rt.TYPE_ID = r.TYPE_ID""",
        cols=[("TRIP_ID", "Trip"), ("TYPE_NAME", "Room type"), ("LOCATION", "Location"), ("PRICE", "Price / night")],
        search=["TRIP_ID", "TYPE_NAME", "LOCATION"], order="TRIP_ID, TYPE_ID, LOCATION", filter_col="TRIP_ID", money=["PRICE"],
    ),
    # ---------------------------------------------------------------- ship
    "staterooms": dict(
        title="Staterooms", table="XAA_STATEROOM", pk=["ROOM_NO"], auto=False, tabs="ship",
        fields=[F("ROOM_NO", "Room number", "int", lo=1, hi=9999), F("FLOOR", "Deck", "int", lo=0, hi=99),
                F("LOCATION", "Location", "choice", choices=LOC), F("TYPE_ID", "Room type", "fk", opts=TYPE_OPTS)],
        list_sql="""SELECT s.ROOM_NO, s.FLOOR, s.LOCATION, rt.TYPE_NAME, rt.BEDS, s.TYPE_ID
                    FROM XAA_STATEROOM s JOIN XAA_ROOM_TYPE rt ON rt.TYPE_ID = s.TYPE_ID""",
        cols=[("ROOM_NO", "Room"), ("FLOOR", "Deck"), ("LOCATION", "Location"), ("TYPE_NAME", "Type"), ("BEDS", "Sleeps")],
        search=["ROOM_NO", "TYPE_NAME", "LOCATION"], order="ROOM_NO",
    ),
    "roomtypes": dict(
        title="Room types", table="XAA_ROOM_TYPE", pk=["TYPE_ID"], auto=True, tabs="ship",
        fields=[F("TYPE_NAME", "Type name", max=40), F("SIZE", "Size (sq ft)", "int", lo=1, hi=9999),
                F("BEDS", "Beds", "choice", choices=["1", "2", "4", "6"]), F("BATHS", "Bathrooms (.5 steps)", "dec", lo=0.5, hi=9.5),
                F("BALCONIES", "Balconies", "int", lo=0, hi=2)],
        cols=[("TYPE_ID", "ID"), ("TYPE_NAME", "Type"), ("SIZE", "Sq ft"), ("BEDS", "Beds"), ("BATHS", "Baths"), ("BALCONIES", "Balconies")],
        search=["TYPE_NAME"], order="TYPE_ID",
    ),
    "venues": dict(
        title="Venues", table="XAA_VENUE", pk=["VENUE_ID"], auto=True, tabs="venues", hook=_venue_check,
        intro="Supertype for activities and restaurants. Add the venue first, then its Activity or Restaurant details.",
        fields=[F("VENUE_TYPE", "Venue type", "choice", choices=["Activity", "Restaurant"]), F("FLOOR", "Deck", "int", lo=0, hi=99),
                F("IS_24H", "Open 24 hours", "choice", choices=YN), F("OPEN_TIME", "Opens", "time", required=False),
                F("CLOSE_TIME", "Closes", "time", required=False), F("MIN_AGE", "Minimum age", "int", lo=0, hi=99, required=False)],
        list_sql="""SELECT v.VENUE_ID, COALESCE(a.ACTIVITY_NAME, r.RESTAURANT_NAME, '(details missing)') AS NAME,
                    v.VENUE_TYPE, v.FLOOR, v.IS_24H, v.OPEN_TIME, v.CLOSE_TIME, v.MIN_AGE
                    FROM XAA_VENUE v LEFT JOIN XAA_ACTIVITY a ON a.VENUE_ID = v.VENUE_ID
                    LEFT JOIN XAA_RESTAURANT r ON r.VENUE_ID = v.VENUE_ID""",
        cols=[("VENUE_ID", "ID"), ("NAME", "Name"), ("VENUE_TYPE", "Type"), ("FLOOR", "Deck"), ("IS_24H", "24h"),
              ("OPEN_TIME", "Opens"), ("CLOSE_TIME", "Closes"), ("MIN_AGE", "Min age")],
        search=["NAME", "VENUE_TYPE"], order="VENUE_ID",
    ),
    "activities": dict(
        title="Activities", table="XAA_ACTIVITY", pk=["VENUE_ID"], auto=False, tabs="venues",
        fields=[F("VENUE_ID", "Venue (type Activity)", "fk", opts=VENUE_ACT_OPTS), F("ACTIVITY_NAME", "Activity name", max=20)],
        cols=[("VENUE_ID", "Venue"), ("ACTIVITY_NAME", "Activity")], search=["ACTIVITY_NAME"], order="VENUE_ID",
    ),
    "restaurants": dict(
        title="Restaurants", table="XAA_RESTAURANT", pk=["VENUE_ID"], auto=False, tabs="venues",
        fields=[F("VENUE_ID", "Venue (type Restaurant)", "fk", opts=VENUE_RES_OPTS), F("RESTAURANT_NAME", "Name", max=40),
                F("RESTAURANT_TYPE", "Cuisine / type", max=20), F("BREAKFAST", "Breakfast", "choice", choices=YN),
                F("LUNCH", "Lunch", "choice", choices=YN), F("DINNER", "Dinner", "choice", choices=YN),
                F("LIGHT_FOOD", "Light food", "choice", choices=YN), F("ALCOHOL", "Alcohol", "choice", choices=YN)],
        cols=[("VENUE_ID", "Venue"), ("RESTAURANT_NAME", "Name"), ("RESTAURANT_TYPE", "Type"), ("BREAKFAST", "B"),
              ("LUNCH", "L"), ("DINNER", "D"), ("LIGHT_FOOD", "Light"), ("ALCOHOL", "Alcohol")],
        search=["RESTAURANT_NAME", "RESTAURANT_TYPE"], order="VENUE_ID",
    ),
    "packages": dict(
        title="Packages", table="XAA_PACKAGE", pk=["PACKAGE_ID"], auto=True,
        fields=[F("PACKAGE_NAME", "Package name", max=40), F("PRICE", "Price (USD)", "dec", lo=0.01, hi=99999),
                F("PRICE_BASIS", "Price basis", "choice", choices=["Per Night", "Per Trip"]),
                F("MIN_AGE", "Minimum age", "int", lo=5, hi=99)],
        cols=[("PACKAGE_ID", "ID"), ("PACKAGE_NAME", "Package"), ("PRICE", "Price"), ("PRICE_BASIS", "Basis"), ("MIN_AGE", "Min age")],
        search=["PACKAGE_NAME"], order="PACKAGE_ID", money=["PRICE"],
    ),
    # -------------------------------------------------------------- guests
    "passengers": dict(
        title="Passengers", table="XAA_PASSENGER", pk=["PASSENGER_ID"], auto=True,
        intro="Manage guest details and travel assignments.",
        fields=[F("FIRST_NAME", "First name", max=40), F("MIDDLE_NAME", "Middle name", max=40, required=False),
                F("LAST_NAME", "Last name", max=40), F("BIRTH_DATE", "Date of birth", "date"),
                F("GENDER", "Gender", "choice", choices=["M", "F"]), F("NATIONALITY", "Nationality", max=30),
                F("EMAIL", "E-mail", "email", max=60), F("PHONE", "Phone", max=30), F("STREET", "Street", max=40),
                F("CITY", "City", max=40), F("REGION", "Region / state", max=40), F("COUNTRY", "Country", max=40),
                F("POSTAL_CODE", "Postal code", max=20)],
        list_sql="""SELECT p.PASSENGER_ID, CONCAT(p.FIRST_NAME, ' ', p.LAST_NAME) AS NAME, p.BIRTH_DATE, p.EMAIL,
                    (SELECT GROUP_CONCAT(DISTINCT CONCAT('G-', b.GROUP_ID) ORDER BY b.GROUP_ID SEPARATOR ', ')
                       FROM XAA_GUEST gu JOIN XAA_BOOKING b ON b.BOOKING_ID = gu.BOOKING_ID
                      WHERE gu.PASSENGER_ID = p.PASSENGER_ID) AS GROUPS_,
                    (SELECT GROUP_CONCAT(b.ROOM_NO SEPARATOR ', ') FROM XAA_GUEST gu
                       JOIN XAA_BOOKING b ON b.BOOKING_ID = gu.BOOKING_ID WHERE gu.PASSENGER_ID = p.PASSENGER_ID) AS ROOMS
                    FROM XAA_PASSENGER p""",
        cols=[("PASSENGER_ID", "Passenger ID"), ("NAME", "Name"), ("BIRTH_DATE", "Date of birth"), ("EMAIL", "E-mail"),
              ("GROUPS_", "Travel group"), ("ROOMS", "Room")],
        search=["PASSENGER_ID", "NAME", "EMAIL"], order="PASSENGER_ID",
    ),
    "groups": dict(
        title="Travel groups", table="XAA_TRAVEL_GROUP", pk=["GROUP_ID"], auto=True, tabs="bookings",
        fields=[F("TRIP_ID", "Trip", "fk", opts=TRIP_OPTS), F("BOOKED_BY", "Booked by account", "fk", opts=USER_OPTS, required=False)],
        list_sql="SELECT GROUP_ID, TRIP_ID, BOOKED_BY, ROOMS, GUESTS, BILLED, PAID, BILLED - PAID AS BALANCE FROM XAA_V_GROUP_BALANCE",
        cols=[("GROUP_ID", "Group"), ("TRIP_ID", "Trip"), ("BOOKED_BY", "Account"), ("ROOMS", "Rooms"), ("GUESTS", "Guests"),
              ("BILLED", "Total"), ("PAID", "Paid"), ("BALANCE", "Balance")],
        search=["GROUP_ID", "TRIP_ID"], order="GROUP_ID DESC", money=["BILLED", "PAID", "BALANCE"], filter_col="TRIP_ID",
        view_link="/admin/groups?group=",
    ),
    "bookings": dict(
        title="Bookings (staterooms)", table="XAA_BOOKING", pk=["BOOKING_ID"], auto=True, tabs="bookings", hook=_booking_check,
        intro="A stateroom held by a travel group. The app refuses a room already booked on the same trip.",
        fields=[F("GROUP_ID", "Travel group", "fk", opts=GROUP_OPTS), F("ROOM_NO", "Stateroom", "fk", opts=ROOM_OPTS)],
        list_sql="""SELECT b.BOOKING_ID, b.GROUP_ID, g.TRIP_ID, b.ROOM_NO,
                    (SELECT COUNT(*) FROM XAA_GUEST gu WHERE gu.BOOKING_ID = b.BOOKING_ID) AS GUESTS
                    FROM XAA_BOOKING b JOIN XAA_TRAVEL_GROUP g ON g.GROUP_ID = b.GROUP_ID""",
        cols=[("BOOKING_ID", "Booking"), ("GROUP_ID", "Group"), ("TRIP_ID", "Trip"), ("ROOM_NO", "Room"), ("GUESTS", "Guests")],
        search=["BOOKING_ID", "GROUP_ID", "ROOM_NO"], order="BOOKING_ID DESC", filter_col="GROUP_ID",
    ),
    "guests": dict(
        title="Guests", table="XAA_GUEST", pk=["BOOKING_ID", "PASSENGER_ID"], auto=False, tabs="bookings", hook=_guest_check,
        intro="Which passenger stays in which booked stateroom. Room capacity is checked on save.",
        fields=[F("BOOKING_ID", "Booking", "fk", opts=BOOKING_OPTS), F("PASSENGER_ID", "Passenger", "fk", opts=PASSENGER_OPTS)],
        list_sql="""SELECT gu.BOOKING_ID, gu.PASSENGER_ID, CONCAT(p.FIRST_NAME, ' ', p.LAST_NAME) AS NAME,
                    b.GROUP_ID, b.ROOM_NO FROM XAA_GUEST gu
                    JOIN XAA_PASSENGER p ON p.PASSENGER_ID = gu.PASSENGER_ID
                    JOIN XAA_BOOKING b ON b.BOOKING_ID = gu.BOOKING_ID""",
        cols=[("BOOKING_ID", "Booking"), ("GROUP_ID", "Group"), ("ROOM_NO", "Room"), ("PASSENGER_ID", "Passenger"), ("NAME", "Name")],
        search=["BOOKING_ID", "GROUP_ID", "NAME", "PASSENGER_ID"], order="BOOKING_ID DESC", filter_col="GROUP_ID",
        no_edit=True,
    ),
    "purchases": dict(
        title="Package purchases", table="XAA_PURCHASE", pk=["PACKAGE_ID", "BOOKING_ID", "PASSENGER_ID"], auto=False,
        tabs="bookings", hook=_purchase_check, no_edit=True,
        fields=[F("BOOKING_ID", "Booking", "fk", opts=BOOKING_OPTS), F("PASSENGER_ID", "Passenger (guest in that booking)", "fk", opts=PASSENGER_OPTS),
                F("PACKAGE_ID", "Package", "fk", opts=PACKAGE_OPTS)],
        list_sql="""SELECT pc.PACKAGE_ID, pc.BOOKING_ID, pc.PASSENGER_ID, pc.GROUP_ID, pc.PACKAGE_NAME,
                    CONCAT(p.FIRST_NAME, ' ', p.LAST_NAME) AS NAME, pc.PACKAGE_CHARGE
                    FROM XAA_V_PURCHASE_CHARGE pc JOIN XAA_PASSENGER p ON p.PASSENGER_ID = pc.PASSENGER_ID""",
        cols=[("GROUP_ID", "Group"), ("BOOKING_ID", "Booking"), ("NAME", "Guest"), ("PACKAGE_NAME", "Package"), ("PACKAGE_CHARGE", "Charge")],
        search=["GROUP_ID", "BOOKING_ID", "NAME", "PACKAGE_NAME"], order="BOOKING_ID DESC", money=["PACKAGE_CHARGE"], filter_col="GROUP_ID",
    ),
    "payments": dict(
        title="Payments", table="XAA_PAYMENT", pk=["PAYMENT_ID"], auto=True,
        intro="New payments are recorded through the stored procedure XAA_SP_RECORD_PAYMENT, which locks the group and checks the balance.",
        fields=[F("GROUP_ID", "Travel group", "fk", opts=GROUP_OPTS), F("AMOUNT", "Amount (USD)", "dec", lo=0.01, hi=99999.99),
                F("METHOD", "Method", "choice", choices=["Credit Card", "Bank Transfer"]),
                F("PAYMENT_DATE", "Payment date", "datetime", create=False)],
        list_sql="""SELECT py.PAYMENT_ID, py.PAYMENT_DATE, py.GROUP_ID, g.TRIP_ID, py.METHOD, py.AMOUNT
                    FROM XAA_PAYMENT py JOIN XAA_TRAVEL_GROUP g ON g.GROUP_ID = py.GROUP_ID""",
        cols=[("PAYMENT_ID", "Payment"), ("PAYMENT_DATE", "Date"), ("GROUP_ID", "Group"), ("TRIP_ID", "Trip"),
              ("METHOD", "Method"), ("AMOUNT", "Amount")],
        search=["PAYMENT_ID", "GROUP_ID", "METHOD"], order="PAYMENT_DATE DESC, PAYMENT_ID DESC", money=["AMOUNT"],
        filter_col="GROUP_ID",
    ),
}

TABS = {
    "voyages": [("trips", "Trips"), ("stops", "Port stops")],
    "ship": [("staterooms", "Staterooms"), ("roomtypes", "Room types")],
    "venues": [("venues", "All venues"), ("activities", "Activities"), ("restaurants", "Restaurants")],
    "bookings": [("groups", "Travel groups"), ("bookings", "Bookings"), ("guests", "Guests"), ("purchases", "Package purchases")],
}


def now():
    return datetime.now()
