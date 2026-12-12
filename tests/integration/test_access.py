"""Issue #5: exercise authorization and output escaping against real MySQL.

These tests use the production routes, session middleware and SQL. They do not
replace authentication/authorization with dependency overrides or mocked queries.
"""
from decimal import Decimal

from bs4 import BeautifulSoup
import pytest

from tests.integration.support import (
    addon_form, csrf, form_token, group_id, submit_booking,
)


def _snapshot(db, gid):
    """Capture the protected records, not just an HTTP rejection code."""
    return {
        "group": db.query_one("SELECT * FROM XAA_TRAVEL_GROUP WHERE GROUP_ID=%s", (gid,)),
        "bookings": db.query("SELECT * FROM XAA_BOOKING WHERE GROUP_ID=%s ORDER BY BOOKING_ID", (gid,)),
        "guests": db.query(
            "SELECT g.*,p.* FROM XAA_GUEST g JOIN XAA_BOOKING b ON b.BOOKING_ID=g.BOOKING_ID "
            "JOIN XAA_PASSENGER p ON p.PASSENGER_ID=g.PASSENGER_ID "
            "WHERE b.GROUP_ID=%s ORDER BY g.BOOKING_ID,g.PASSENGER_ID", (gid,)),
        "purchases": db.query(
            "SELECT p.* FROM XAA_PURCHASE p JOIN XAA_BOOKING b ON b.BOOKING_ID=p.BOOKING_ID "
            "WHERE b.GROUP_ID=%s ORDER BY p.BOOKING_ID,p.PASSENGER_ID,p.PACKAGE_ID", (gid,)),
        "payments": db.query("SELECT * FROM XAA_PAYMENT WHERE GROUP_ID=%s ORDER BY PAYMENT_ID", (gid,)),
        "balance": db.query_one("SELECT * FROM XAA_V_GROUP_BALANCE WHERE GROUP_ID=%s", (gid,)),
    }


@pytest.fixture
def two_bookings(db, client_factory, sailing):
    records = []
    for i, (identity, marker) in enumerate((("noah", "OwnAccessGuest"), ("liam", "OtherAccessGuest"))):
        client = client_factory(identity=identity)
        room = int(sailing["rooms"][i]["ROOM_NO"])
        response = submit_booking(client, sailing["id"], [room], [{"first_name": marker, "room": room}])
        assert response.status_code == 303, response.text
        gid = group_id(response)
        payment = db.call_proc("XAA_SP_RECORD_PAYMENT", [gid, Decimal("5.00"), "Credit Card", 0])[3]
        records.append({"client": client, "gid": gid, "payment": int(payment), "marker": marker})
    return records


@pytest.mark.parametrize("path,login", [
    ("/", "/login"),
    ("/trips", "/login"),
    ("/trips/100001/checkout", "/login"),
    ("/trips/100001/addons", "/login"),
    ("/trips/100001/receipt/1", "/login"),
    ("/admin", "/admin/login"),
    ("/admin/t/payments", "/admin/login"),
])
def test_anonymous_requests_redirect_without_protected_content(client_factory, evidence, path, login):
    client = client_factory(role=None)
    response = client.get(path, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"].startswith(login + "?next=")
    assert "Noah Williams" not in response.text
    assert "J. Rivera" not in response.text
    evidence("anonymous:" + path, {"status": 303, "login": login},
             {"status": response.status_code, "redirect": response.headers["location"], "response_bytes": len(response.content)})


@pytest.mark.parametrize("role,read_path,write_path,token_path", [
    ("customer", "/admin/t/packages", "/admin/t/packages/new", "/trips"),
    ("admin", "/trips", "/book/100001", "/admin"),
])
def test_roles_reject_cross_portal_reads_and_writes(db, client_factory, evidence, role, read_path, write_path, token_path):
    client = client_factory(role=role)
    before = {
        "packages": db.query("SELECT * FROM XAA_PACKAGE ORDER BY PACKAGE_ID"),
        "groups": db.query("SELECT * FROM XAA_TRAVEL_GROUP ORDER BY GROUP_ID"),
    }
    read = client.get(read_path, follow_redirects=False)
    write = client.post(write_path, data={"csrf_token": form_token(client, token_path),
        "PACKAGE_NAME": "Forbidden change", "PRICE": "10.00", "PRICE_BASIS": "Per Trip", "MIN_AGE": "5"},
        follow_redirects=False)
    assert [read.status_code, write.status_code] == [403, 403]
    after = {
        "packages": db.query("SELECT * FROM XAA_PACKAGE ORDER BY PACKAGE_ID"),
        "groups": db.query("SELECT * FROM XAA_TRAVEL_GROUP ORDER BY GROUP_ID"),
    }
    assert after == before
    evidence("cross-role:" + role, {"read": 403, "write": 403, "database_changed": False},
             {"read": read.status_code, "write": write.status_code, "database_changed": after != before})


def test_owner_read_matrix_and_other_owner_denials(two_bookings, evidence):
    own, other = two_bookings
    client, gid, foreign = own["client"], own["gid"], other["gid"]
    observed = []
    for suffix in ("checkout", "addons", "receipt/{payment}"):
        own_path = f"/trips/{gid}/" + suffix.format(payment=own["payment"])
        foreign_path = f"/trips/{foreign}/" + suffix.format(payment=other["payment"])
        allowed = client.get(own_path)
        denied = client.get(foreign_path)
        assert allowed.status_code == 200, allowed.text
        assert denied.status_code == 404
        assert other["marker"] not in denied.text
        assert f"RECEIPT #{other['payment']}" not in denied.text
        observed.append({"own_request": own_path, "own_status": allowed.status_code,
                         "foreign_request": foreign_path, "foreign_status": denied.status_code})
    own_trip = client.get(f"/trips?group={gid}")
    assert own_trip.status_code == 200 and own["marker"] in own_trip.text
    # My Trip ignores an unowned selection and renders an owned group instead.
    substituted = client.get(f"/trips?group={foreign}")
    assert substituted.status_code == 200
    assert other["marker"] not in substituted.text
    assert BeautifulSoup(substituted.text, "html.parser").select_one(f'option[value="{foreign}"]') is None
    assert f"/trips/{foreign}/receipt/" not in substituted.text
    evidence("owner-read-matrix", {"own": 200, "foreign_direct": 404, "foreign_list_option": False},
             {"requests": observed, "foreign_list_status": substituted.status_code, "foreign_list_option": False})


def test_receipt_id_must_belong_to_the_owned_group(two_bookings, evidence):
    own, other = two_bookings
    path = f"/trips/{own['gid']}/receipt/{other['payment']}"
    response = own["client"].get(path)
    assert response.status_code == 404
    assert f"RECEIPT #{other['payment']}" not in response.text
    evidence("receipt-cross-group", {"status": 404}, {"request": path, "status": response.status_code})


def test_foreign_payment_and_guest_edit_are_rejected_without_mutation(db, two_bookings, evidence):
    own, other = two_bookings
    client, gid = own["client"], other["gid"]
    before = _snapshot(db, gid)
    token = form_token(client)
    payment = client.post(f"/trips/{gid}/checkout", data={"csrf_token": token, "method": "Credit Card"}, follow_redirects=False)
    edit = addon_form(db, gid)
    for key in edit:
        if key.endswith("_first_name"):
            edit[key] = "UnauthorizedChange"
    edit["csrf_token"] = token
    update = client.post(f"/trips/{gid}/addons", data=edit, follow_redirects=False)
    after = _snapshot(db, gid)
    assert [payment.status_code, update.status_code] == [404, 404]
    assert after == before
    evidence("foreign-write-matrix", {"payment": 404, "edit": 404, "unchanged": True},
             {"payment": payment.status_code, "edit": update.status_code, "before": before, "after": after})


def test_owner_can_edit_the_same_guest_form(db, two_bookings, evidence):
    own, _ = two_bookings
    client, gid = own["client"], own["gid"]
    form = addon_form(db, gid)
    before = _snapshot(db, gid)
    for key in form:
        if key.endswith("_first_name"):
            form[key] = "AllowedOwnerEdit"
    form["csrf_token"] = form_token(client, f"/trips/{gid}/addons")
    result = client.post(f"/trips/{gid}/addons", data=form, follow_redirects=False)
    assert result.status_code == 303, result.text
    after = _snapshot(db, gid)
    assert after["guests"][0]["FIRST_NAME"] == "AllowedOwnerEdit"
    assert after["balance"] == before["balance"]
    assert after["payments"] == before["payments"]
    page = client.get(f"/trips?group={gid}")
    assert "AllowedOwnerEdit" in page.text
    evidence("owner-edit-positive-control", {"status": 303, "first_name": "AllowedOwnerEdit", "balance_unchanged": True},
             {"status": result.status_code, "first_name": after["guests"][0]["FIRST_NAME"],
              "balance_unchanged": after["balance"] == before["balance"]})


@pytest.mark.parametrize("sent_token", [None, "invalid-test-token"])
def test_missing_or_invalid_csrf_rejects_valid_owner_form(db, two_bookings, evidence, sent_token):
    own, _ = two_bookings
    client, gid = own["client"], own["gid"]
    before = _snapshot(db, gid)
    form = addon_form(db, gid)
    if sent_token is not None:
        form["csrf_token"] = sent_token
    response = client.post(f"/trips/{gid}/addons", data=form, follow_redirects=False)
    after = _snapshot(db, gid)
    assert response.status_code == 400
    assert "Form expired" in response.text
    assert after == before
    evidence("csrf:" + ("missing" if sent_token is None else "invalid"), {"status": 400, "unchanged": True},
             {"status": response.status_code, "unchanged": before == after})


@pytest.mark.parametrize("role,logout_path,protected,token_path", [
    ("customer", "/logout", "/trips", "/trips"),
    ("admin", "/admin/logout", "/admin", "/admin"),
])
def test_logout_requires_authentication_again(client_factory, evidence, role, logout_path, protected, token_path):
    client = client_factory(role=role)
    before = client.get(protected)
    assert before.status_code == 200
    logout = client.post(logout_path, data={"csrf_token": form_token(client, token_path)}, follow_redirects=False)
    after = client.get(protected, follow_redirects=False)
    assert logout.status_code == 303
    assert after.status_code == 303
    assert "/login?next=" in after.headers["location"]
    evidence("logout:" + role, {"before": 200, "after": 303},
             {"before": before.status_code, "logout": logout.status_code, "after": after.status_code,
              "redirect": after.headers["location"]})


def test_login_sql_injection_does_not_create_authenticated_session(db, client_factory, evidence):
    client = client_factory(role=None)
    users_before = db.query("SELECT USER_ID,IS_ACTIVE,LAST_LOGIN FROM XAA_USER ORDER BY USER_ID")
    response = client.post("/login", data={"csrf_token": csrf(client.get("/login")),
        "email": "noah@example.com' OR '1'='1", "password": "not-a-password"}, follow_redirects=False)
    protected = client.get("/trips", follow_redirects=False)
    assert response.status_code == 401
    assert protected.status_code == 303
    assert users_before == db.query("SELECT USER_ID,IS_ACTIVE,LAST_LOGIN FROM XAA_USER ORDER BY USER_ID")
    evidence("login-sql-injection", {"login": 401, "protected": 303, "users_unchanged": True},
             {"login": response.status_code, "protected": protected.status_code, "users_unchanged": True})


def test_search_sql_injection_is_literal_not_a_query(db, client_factory, evidence):
    client = client_factory(role="admin")
    before = db.query_one("SELECT COUNT(*) AS N FROM XAA_PASSENGER")["N"]
    literal = "' OR 1=1 --"
    response = client.get("/admin/search", params={"q": literal})
    assert response.status_code == 200
    text = BeautifulSoup(response.text, "html.parser").get_text(" ", strip=True)
    assert "Passengers (0)" in text and "Travel groups (0)" in text and "Trips (0)" in text
    assert before == db.query_one("SELECT COUNT(*) AS N FROM XAA_PASSENGER")["N"]
    evidence("search-sql-injection", {"status": 200, "matches": 0, "passengers_unchanged": True},
             {"status": response.status_code, "matches": 0, "passengers_before": before, "passengers_after": before})


def _assert_inert_marker(response, marker):
    assert response.status_code == 200, response.text
    soup = BeautifulSoup(response.text, "html.parser")
    assert marker in soup.get_text(" ", strip=True)
    assert marker not in response.text
    assert "&lt;script&gt;" in response.text
    assert all("careXss" not in node.get_text() for node in soup.find_all("script"))
    assert "script-src 'self'" in response.headers["content-security-policy"]
    assert "object-src 'none'" in response.headers["content-security-policy"]
    assert response.headers["x-content-type-options"] == "nosniff"


def test_reflected_xss_search_marker_is_escaped(client_factory, evidence):
    client = client_factory(role="admin")
    marker = "<script>window.careXss=1</script>"
    response = client.get("/admin/search", params={"q": marker})
    _assert_inert_marker(response, marker)
    evidence("reflected-xss", {"status": 200, "marker_escaped": True, "active_script": False},
             {"status": response.status_code, "marker_escaped": True, "active_script": False,
              "csp": response.headers["content-security-policy"]})


def test_admin_crud_and_stored_xss_are_safe_on_both_portals(db, client_factory, sailing, evidence):
    admin = client_factory(role="admin")
    customer = client_factory()
    marker = "<script>window.careXss=1</script>"
    before = db.query_one("SELECT COUNT(*) AS N FROM XAA_PACKAGE")["N"]
    fields = {"PACKAGE_NAME": marker, "PRICE": "19.99", "PRICE_BASIS": "Per Trip", "MIN_AGE": "5"}
    fields["csrf_token"] = form_token(admin, "/admin/t/packages/new")
    created = admin.post("/admin/t/packages/new", data=fields, follow_redirects=False)
    assert created.status_code == 303, created.text
    row = db.query_one("SELECT * FROM XAA_PACKAGE WHERE PACKAGE_NAME=%s", (marker,))
    assert row is not None and row["PRICE"] == Decimal("19.99")
    assert db.query_one("SELECT COUNT(*) AS N FROM XAA_PACKAGE")["N"] == before + 1
    listed = admin.get("/admin/t/packages", params={"q": marker})
    _assert_inert_marker(listed, marker)
    room = int(sailing["rooms"][0]["ROOM_NO"])
    review = customer.get(f"/book/{sailing['id']}", params={"rooms": room, "adults": 1, "children": 0})
    _assert_inert_marker(review, marker)
    fields.update({"pk_PACKAGE_ID": str(row["PACKAGE_ID"]), "PACKAGE_NAME": "Access CRUD Edited", "PRICE": "29.99"})
    edited = admin.post("/admin/t/packages/edit", data=fields, follow_redirects=False)
    assert edited.status_code == 303, edited.text
    updated = db.query_one("SELECT * FROM XAA_PACKAGE WHERE PACKAGE_ID=%s", (row["PACKAGE_ID"],))
    assert updated["PACKAGE_NAME"] == "Access CRUD Edited" and updated["PRICE"] == Decimal("29.99")
    deleted = admin.post("/admin/t/packages/delete", data={"csrf_token": fields["csrf_token"],
        "pk_PACKAGE_ID": str(row["PACKAGE_ID"])}, follow_redirects=False)
    assert deleted.status_code == 303
    assert db.query_one("SELECT * FROM XAA_PACKAGE WHERE PACKAGE_ID=%s", (row["PACKAGE_ID"],)) is None
    assert db.query_one("SELECT COUNT(*) AS N FROM XAA_PACKAGE")["N"] == before
    evidence("admin-crud-and-stored-xss", {"create": 303, "edit": 303, "delete": 303, "escaped_on_both_portals": True},
             {"create": created.status_code, "edit": edited.status_code, "delete": deleted.status_code,
              "package_id": row["PACKAGE_ID"], "inserted": row, "updated": updated,
              "deleted": True, "escaped_on_both_portals": True})
