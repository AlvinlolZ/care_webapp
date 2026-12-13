"""Issue #3: real-MySQL fare, age, package, and rendered-total regressions.

Expected prices below come from explicit fixture prices and Python date/Decimal
arithmetic, never from the application's billing views.
"""
from datetime import timedelta
from decimal import Decimal

from bs4 import BeautifulSoup
import pytest

from tests.integration.support import (
    addon_form, form_token, group_id, submit_booking,
)


RATE = Decimal("123.45")
NIGHT_PACKAGE = Decimal("10.25")
TRIP_PACKAGE = Decimal("49.99")


def _room(sailing, *, beds=2, index=0):
    return [r for r in sailing["rooms"] if int(r["BEDS"]) == beds][index]


def _set_rate(db, sailing, room):
    db.execute(
        "UPDATE XAA_RATE SET PRICE=%s WHERE TRIP_ID=%s AND TYPE_ID=%s AND LOCATION=%s",
        (RATE, sailing["id"], room["TYPE_ID"], room["LOCATION"]),
    )


def _birthday(sailing, age):
    day = sailing["start"].date()
    # A leap-day sailing has a conventional Feb 28 boundary in non-leap years.
    try:
        return day.replace(year=day.year - age)
    except ValueError:
        return day.replace(year=day.year - age, day=28)


def _nights(sailing):
    return (sailing["end"].date() - sailing["start"].date()).days


def _new_package(db, name, price, basis="Per Trip", min_age=5):
    return db.execute(
        "INSERT INTO XAA_PACKAGE (PACKAGE_NAME,PRICE,PRICE_BASIS,MIN_AGE) VALUES (%s,%s,%s,%s)",
        (name, price, basis, min_age),
    )


def _counts(db):
    tables = ("XAA_TRAVEL_GROUP", "XAA_BOOKING", "XAA_PASSENGER", "XAA_GUEST", "XAA_PURCHASE")
    return {t: db.query_one(f"SELECT COUNT(*) AS N FROM {t}")["N"] for t in tables}


def _balance(db, gid):
    return db.query_one("SELECT * FROM XAA_V_GROUP_BALANCE WHERE GROUP_ID=%s", (gid,))


def _money(value):
    # Independent presentation expectation; don't import the app's money filter.
    return f"${value:,.0f}" if value == value.to_integral_value() else f"${value:,.2f}"


def _rendered_totals(customer, admin, gid, expected):
    passenger = customer.get(f"/trips?group={gid}")
    employee = admin.get(f"/admin/groups?group={gid}&q={gid}")
    assert passenger.status_code == employee.status_code == 200
    p = BeautifulSoup(passenger.text, "html.parser")
    a = BeautifulSoup(employee.text, "html.parser")
    passenger_total = p.select_one("table tfoot th.num").get_text(strip=True)
    admin_total = a.select_one(".fin > div b").get_text(strip=True)
    assert passenger_total == admin_total == _money(expected)
    return {"passenger_status": passenger.status_code, "admin_status": employee.status_code,
            "passenger_total": passenger_total, "admin_total": admin_total}


@pytest.mark.parametrize(
    "day_offset,expected_age,chargeable",
    [(1, 4, 1), (0, 5, 2), (-1, 5, 2)],
    ids=["one-day-under-five", "fifth-birthday", "one-day-over-five"],
)
def test_age_five_room_fare_boundary(db, sailing, client_factory, evidence,
                                    day_offset, expected_age, chargeable):
    customer, admin = client_factory(), client_factory(role="admin")
    room = _room(sailing)
    rn = int(room["ROOM_NO"])
    _set_rate(db, sailing, room)
    birth = _birthday(sailing, 5) + timedelta(days=day_offset)
    result = submit_booking(customer, sailing["id"], [rn], [
        {"first_name": "Parent", "room": rn},
        {"first_name": "Boundary", "birth_date": birth.isoformat(), "room": rn},
    ], adults=1, children=1)
    assert result.status_code == 303, result.text
    gid = group_id(result)
    rows = db.query(
        "SELECT p.FIRST_NAME,c.AGE_AT_SAILING,c.ROOM_CHARGE,c.NIGHTS,c.NIGHTLY_RATE "
        "FROM XAA_V_GUEST_CHARGE c JOIN XAA_PASSENGER p USING (PASSENGER_ID) "
        "WHERE c.GROUP_ID=%s ORDER BY p.FIRST_NAME", (gid,),
    )
    child = next(r for r in rows if r["FIRST_NAME"] == "Boundary")
    expected_child = RATE * _nights(sailing) if chargeable == 2 else Decimal("0.00")
    expected_total = RATE * _nights(sailing) * chargeable
    assert child["AGE_AT_SAILING"] == expected_age
    assert child["ROOM_CHARGE"] == expected_child
    assert child["NIGHTS"] == _nights(sailing)
    assert child["NIGHTLY_RATE"] == RATE
    bal = _balance(db, gid)
    assert bal["GUESTS"] == 2  # Free children still occupy the booking.
    assert bal["ROOM_TOTAL"] == bal["BILLED"] == expected_total
    assert bal["PACKAGE_TOTAL"] == bal["PAID"] == 0
    ui = _rendered_totals(customer, admin, gid, expected_total)
    evidence(f"P3-AGE-{day_offset:+d}",
             {"birth": birth, "age": expected_age, "nights": _nights(sailing),
              "rate": RATE, "child_charge": expected_child, "billed": expected_total, "guests": 2},
             {"group": gid, "guest_rows": rows, "balance": bal, "ui": ui})


def test_under_five_guest_still_uses_room_capacity(db, sailing, client_factory, evidence):
    customer = client_factory()
    rn = int(_room(sailing)["ROOM_NO"])
    birth = (_birthday(sailing, 5) + timedelta(days=1)).isoformat()
    before = _counts(db)
    result = submit_booking(customer, sailing["id"], [rn], [
        {"first_name": "Parent", "room": rn},
        {"first_name": "Smallone", "birth_date": birth, "room": rn},
        {"first_name": "Smalltwo", "birth_date": birth, "room": rn},
    ], adults=1, children=2)
    assert result.status_code == 400, result.text
    assert "sleeps 2" in result.text and "assigned 3" in result.text
    after = _counts(db)
    assert after == before
    evidence("P3-CAPACITY", {"status": 400, "beds": 2, "guests": 3, "unchanged": before},
             {"status": result.status_code, "after": after})


def test_per_night_and_per_trip_packages_match_views_and_both_uis(
        db, sailing, client_factory, evidence):
    customer, admin = client_factory(), client_factory(role="admin")
    room = _room(sailing)
    rn = int(room["ROOM_NO"])
    _set_rate(db, sailing, room)
    night = _new_package(db, "Validation nightly", NIGHT_PACKAGE, "Per Night")
    trip = _new_package(db, "Validation trip", TRIP_PACKAGE)
    result = submit_booking(customer, sailing["id"], [rn], [
        {"first_name": "Alpha", "room": rn, "pkg": [night, trip]},
        {"first_name": "Beta", "room": rn, "pkg": [night, trip]},
    ])
    assert result.status_code == 303, result.text
    gid = group_id(result)
    expected_room = RATE * _nights(sailing) * 2
    expected_packages = (NIGHT_PACKAGE * _nights(sailing) + TRIP_PACKAGE) * 2
    charges = db.query(
        "SELECT PACKAGE_ID,PASSENGER_ID,PRICE_BASIS,PACKAGE_CHARGE "
        "FROM XAA_V_PURCHASE_CHARGE WHERE GROUP_ID=%s ORDER BY PACKAGE_ID,PASSENGER_ID", (gid,),
    )
    assert len(charges) == 4
    for charge in charges:
        expected = NIGHT_PACKAGE * _nights(sailing) if charge["PACKAGE_ID"] == night else TRIP_PACKAGE
        assert charge["PACKAGE_CHARGE"] == expected
    bal = _balance(db, gid)
    assert bal["ROOM_TOTAL"] == expected_room
    assert bal["PACKAGE_TOTAL"] == expected_packages
    assert bal["BILLED"] == expected_room + expected_packages
    ui = _rendered_totals(customer, admin, gid, expected_room + expected_packages)
    # Verify each passenger fare row, not merely one matching number somewhere on the page.
    soup = BeautifulSoup(customer.get(f"/trips?group={gid}").text, "html.parser")
    fare_rows = {tr.select_one("td").get_text(strip=True): tr.select("td")[-1].get_text(strip=True)
                 for tr in soup.select("table.tbl tbody tr") if len(tr.select("td")) == 3}
    assert fare_rows[f"Room {rn}"] == _money(expected_room)
    assert fare_rows["Validation nightly"] == _money(NIGHT_PACKAGE * _nights(sailing) * 2)
    assert fare_rows["Validation trip"] == _money(TRIP_PACKAGE * 2)
    evidence("P3-PACKAGE-BASIS", {"nights": _nights(sailing), "rate": RATE,
             "night_package_unit": NIGHT_PACKAGE, "trip_package_unit": TRIP_PACKAGE,
             "guests": 2, "room_total": expected_room, "package_total": expected_packages},
             {"group": gid, "charges": charges, "balance": bal, "ui": ui, "fare_rows": fare_rows})


@pytest.mark.parametrize("day_offset,eligible", [(1, False), (0, True)],
                         ids=["one-day-below-minimum", "minimum-birthday"])
def test_package_minimum_age_is_evaluated_on_sailing_date(
        db, sailing, client_factory, evidence, day_offset, eligible):
    customer = client_factory()
    rn = int(_room(sailing)["ROOM_NO"])
    pk = _new_package(db, "Validation age twentyone", Decimal("13.37"), min_age=21)
    birth = _birthday(sailing, 21) + timedelta(days=day_offset)
    before = _counts(db)
    result = submit_booking(customer, sailing["id"], [rn], [
        {"first_name": "Boundary", "birth_date": birth.isoformat(), "room": rn, "pkg": [pk]},
    ])
    purchases = db.query("SELECT * FROM XAA_PURCHASE WHERE PACKAGE_ID=%s", (pk,))
    if eligible:
        assert result.status_code == 303, result.text
        assert len(purchases) == 1
        gid = group_id(result)
        charge = db.query_one(
            "SELECT AGE_AT_SAILING FROM XAA_V_GUEST_CHARGE WHERE GROUP_ID=%s", (gid,),
        )
        assert charge["AGE_AT_SAILING"] == 21
        assert _balance(db, gid)["PACKAGE_TOTAL"] == Decimal("13.37")
    else:
        assert result.status_code == 400, result.text
        assert "too young" in result.text
        assert not purchases
        assert _counts(db) == before
    evidence(f"P3-MINAGE-{day_offset:+d}",
             {"birth": birth, "sailing_date": sailing["start"].date(), "min_age": 21,
              "eligible": eligible, "status": 303 if eligible else 400},
             {"status": result.status_code, "purchases": purchases,
              "counts_before": before, "counts_after": _counts(db)})


def test_unpaid_package_add_remove_updates_purchase_rows_and_displayed_totals(
        db, sailing, client_factory, evidence):
    customer, admin = client_factory(), client_factory(role="admin")
    room = _room(sailing)
    rn = int(room["ROOM_NO"])
    _set_rate(db, sailing, room)
    pk = _new_package(db, "Validation editable", TRIP_PACKAGE)
    result = submit_booking(customer, sailing["id"], [rn], [{"first_name": "Editable", "room": rn}])
    assert result.status_code == 303, result.text
    gid = group_id(result)
    expected_base = RATE * _nights(sailing)
    initial = _balance(db, gid)
    assert initial["BILLED"] == expected_base and initial["PAID"] == 0
    guest = db.query_one(
        "SELECT gu.BOOKING_ID,gu.PASSENGER_ID FROM XAA_GUEST gu "
        "JOIN XAA_BOOKING b USING (BOOKING_ID) WHERE b.GROUP_ID=%s", (gid,),
    )
    path = f"/trips/{gid}/addons"
    fields = addon_form(db, gid)
    key = f"pkg_{guest['BOOKING_ID']}_{guest['PASSENGER_ID']}"
    fields[key] = [str(pk)]
    fields["csrf_token"] = form_token(customer, path)
    added = customer.post(path, data=fields, follow_redirects=False)
    assert added.status_code == 303, added.text
    after_add = _balance(db, gid)
    assert after_add["PACKAGE_TOTAL"] == TRIP_PACKAGE
    assert after_add["BILLED"] == expected_base + TRIP_PACKAGE
    assert db.query_one("SELECT COUNT(*) AS N FROM XAA_PURCHASE WHERE PACKAGE_ID=%s", (pk,))["N"] == 1
    add_ui = _rendered_totals(customer, admin, gid, expected_base + TRIP_PACKAGE)
    fields = addon_form(db, gid)
    fields.pop(key, None)
    fields["csrf_token"] = form_token(customer, path)
    removed = customer.post(path, data=fields, follow_redirects=False)
    assert removed.status_code == 303, removed.text
    after_remove = _balance(db, gid)
    assert after_remove["PACKAGE_TOTAL"] == 0
    assert after_remove["BILLED"] == expected_base
    assert db.query_one("SELECT COUNT(*) AS N FROM XAA_PURCHASE WHERE PACKAGE_ID=%s", (pk,))["N"] == 0
    remove_ui = _rendered_totals(customer, admin, gid, expected_base)
    evidence("P3-ADD-REMOVE", {"base": expected_base, "package": TRIP_PACKAGE,
             "after_add": expected_base + TRIP_PACKAGE, "after_remove": expected_base},
             {"group": gid, "initial": initial, "after_add": after_add, "after_remove": after_remove,
              "add_status": added.status_code, "remove_status": removed.status_code,
              "add_ui": add_ui, "remove_ui": remove_ui})
