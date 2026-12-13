"""HTTP helpers: use the application's real login, forms and CSRF tokens."""
from bs4 import BeautifulSoup


def csrf(response):
    field = BeautifulSoup(response.text, "html.parser").select_one('input[name="csrf_token"]')
    assert field is not None, f"No CSRF form on {response.url} (HTTP {response.status_code})"
    return field["value"]


def form_token(client, path="/trips"):
    response = client.get(path)
    assert response.status_code == 200, (path, response.status_code)
    return csrf(response)


def login(client, identity="noah", role="customer"):
    path = "/admin/login" if role == "admin" else "/login"
    # Public, synthetic seed accounts from README; never log cookies or tokens.
    email = "admin@care.example" if role == "admin" else f"{identity}@example.com"
    password = "Admin#2026" if role == "admin" else "Cruise#2026"
    response = client.post(path, data={"email": email, "password": password,
                           "csrf_token": csrf(client.get(path))}, follow_redirects=False)
    assert response.status_code == 303, response.status_code
    return client


def booking_form(room_ids, guests, adults=None, children=0):
    data = {"rooms": ",".join(str(r) for r in room_ids),
            "adults": str(adults if adults is not None else len(guests) - children),
            "children": str(children)}
    for i, guest in enumerate(guests, 1):
        values = {"first_name": f"Testguest{i}", "last_name": "Validation",
                  "birth_date": "1985-01-01", "gender": "F", "room": room_ids[0]}
        values.update(guest)
        for key, value in values.items():
            if key == "pkg":
                data[f"g{i}_pkg"] = [str(p) for p in value]
            elif value is not None:
                data[f"g{i}_{key}"] = str(value)
    return data


def submit_booking(client, trip_id, room_ids, guests, adults=None, children=0):
    data = booking_form(room_ids, guests, adults, children)
    data["csrf_token"] = form_token(client)
    return client.post(f"/book/{trip_id}", data=data, follow_redirects=False)


def group_id(response):
    assert response.status_code == 303, (response.status_code, response.text[:300])
    return int(response.headers["location"].split("/")[2])


def addon_form(db, gid):
    """Complete current guest/add-on form; callers change only relevant fields."""
    guests = db.query("""SELECT p.*, g.BOOKING_ID FROM XAA_PASSENGER p
        JOIN XAA_GUEST g ON g.PASSENGER_ID=p.PASSENGER_ID
        JOIN XAA_BOOKING b ON b.BOOKING_ID=g.BOOKING_ID WHERE b.GROUP_ID=%s""", (gid,))
    data = {}
    for guest in guests:
        pid, bid = guest["PASSENGER_ID"], guest["BOOKING_ID"]
        for name in ("FIRST_NAME", "MIDDLE_NAME", "LAST_NAME", "BIRTH_DATE", "GENDER"):
            data[f"g{pid}_{name.lower()}"] = str(guest[name] or "")
        rows = db.query("SELECT PACKAGE_ID FROM XAA_PURCHASE WHERE BOOKING_ID=%s AND PASSENGER_ID=%s", (bid,pid))
        data[f"pkg_{bid}_{pid}"] = [str(row["PACKAGE_ID"]) for row in rows]
    return data


def table_counts(db):
    names = ("XAA_TRAVEL_GROUP", "XAA_BOOKING", "XAA_PASSENGER", "XAA_GUEST", "XAA_PURCHASE", "XAA_PAYMENT")
    return {name: db.query_one(f"SELECT COUNT(*) AS n FROM {name}")["n"] for name in names}
