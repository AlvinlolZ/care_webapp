"""Issue #4: real MySQL payment ledger, HTTP pages, and transaction boundaries.

These tests use disposable schemas, not production data or a payment gateway.
The customer checkout pays the full outstanding amount; partial payments are
recorded through the existing staff form and its stored procedure.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier

import pymysql
import pytest
from bs4 import BeautifulSoup

from tests.integration.support import (
    addon_form,
    form_token,
    group_id,
    submit_booking,
)


def balance(db, gid):
    return db.query_one(
        "SELECT BILLED, PAID, BILLED - PAID AS BALANCE "
        "FROM XAA_V_GROUP_BALANCE WHERE GROUP_ID = %s", (gid,)
    )


def payments(db, gid):
    return list(db.query(
        "SELECT PAYMENT_ID, GROUP_ID, AMOUNT, METHOD FROM XAA_PAYMENT "
        "WHERE GROUP_ID = %s ORDER BY PAYMENT_ID", (gid,)
    ))


def admin_payment(admin, gid, amount, method="Credit Card"):
    return admin.post(
        "/admin/t/payments/new",
        data={
            "csrf_token": form_token(admin, "/admin/t/payments/new"),
            "GROUP_ID": str(gid), "AMOUNT": str(amount), "METHOD": method,
        },
        follow_redirects=False,
    )


def text(response):
    assert response.status_code == 200, response.text[:500]
    return BeautifulSoup(response.text, "html.parser").get_text(" ", strip=True)


@pytest.fixture
def payment_booking(db, client_factory, sailing):
    """One adult, five nights, $20 per night: independently known $100 fare."""
    room = sailing["rooms"][0]
    end = sailing["start"] + timedelta(days=5)
    db.execute("UPDATE XAA_TRIP SET END_TIME = %s WHERE TRIP_ID = %s", (end, sailing["id"]))
    db.execute(
        "UPDATE XAA_RATE SET PRICE = %s "
        "WHERE TRIP_ID = %s AND TYPE_ID = %s AND LOCATION = %s",
        (Decimal("20.00"), sailing["id"], room["TYPE_ID"], room["LOCATION"]),
    )
    customer = client_factory()
    response = submit_booking(
        customer, sailing["id"], [room["ROOM_NO"]],
        [{"first_name": "Payment", "last_name": "Fixture", "room": room["ROOM_NO"]}],
    )
    gid = group_id(response)
    assert balance(db, gid) == {
        "BILLED": Decimal("100.00"), "PAID": Decimal("0.00"), "BALANCE": Decimal("100.00")
    }
    assert payments(db, gid) == []
    return {"gid": gid, "customer": customer, "room": room, "trip": sailing["id"]}


def test_partial_then_full_payment_persists_across_customer_and_admin(
    db, payment_booking, client_factory, evidence
):
    gid, customer = payment_booking["gid"], payment_booking["customer"]
    admin = client_factory(role="admin")
    before = balance(db, gid)

    partial = admin_payment(admin, gid, "30.00", "Credit Card")
    assert partial.status_code == 303
    assert partial.headers["location"] == "/admin/t/payments"
    rows = payments(db, gid)
    assert len(rows) == 1
    payment_id = rows[0]["PAYMENT_ID"]
    assert rows[0] == {
        "PAYMENT_ID": payment_id, "GROUP_ID": gid,
        "AMOUNT": Decimal("30.00"), "METHOD": "Credit Card",
    }
    after_partial = balance(db, gid)
    assert after_partial == {
        "BILLED": Decimal("100.00"), "PAID": Decimal("30.00"), "BALANCE": Decimal("70.00")
    }
    # Fresh HTTP requests observe persisted data, including receipt and staff views.
    page = customer.get(f"/trips?group={gid}")
    assert "Partly paid" in text(page)
    assert f"/trips/{gid}/receipt/{payment_id}" in page.text
    assert text(page).count("$70") >= 1
    assert "Credit Card" in text(page)
    receipt = customer.get(f"/trips/{gid}/receipt/{payment_id}")
    assert "Amount received $30" in text(receipt)
    assert "Booking total / paid / balance $100 / $30 / $70" in text(receipt)
    admin_page = admin.get(f"/admin/groups?q={gid}&group={gid}")
    assert "Financial summary Total $100 Paid $30 Balance $70" in text(admin_page)
    assert "Credit Card" in text(admin.get(f"/admin/t/payments?f={gid}"))

    logout = customer.post("/logout", data={"csrf_token": form_token(customer)}, follow_redirects=False)
    assert logout.status_code == 303
    assert customer.get(f"/trips?group={gid}", follow_redirects=False).status_code == 303
    customer = client_factory()  # A new real login must see the same ledger.
    assert "Partly paid" in text(customer.get(f"/trips?group={gid}"))
    assert balance(db, gid) == after_partial

    final = customer.post(
        f"/trips/{gid}/checkout",
        data={"csrf_token": form_token(customer, f"/trips/{gid}/checkout"), "method": "Bank Transfer"},
        follow_redirects=False,
    )
    assert final.status_code == 303
    assert final.headers["location"] == f"/trips?group={gid}"
    rows = payments(db, gid)
    assert len(rows) == 2
    assert [(r["AMOUNT"], r["METHOD"]) for r in rows] == [
        (Decimal("30.00"), "Credit Card"), (Decimal("70.00"), "Bank Transfer")
    ]
    after_full = balance(db, gid)
    assert after_full == {
        "BILLED": Decimal("100.00"), "PAID": Decimal("100.00"), "BALANCE": Decimal("0.00")
    }
    assert "Fully paid" in text(customer.get(f"/trips?group={gid}"))
    assert "Amount received $70" in text(customer.get(f"/trips/{gid}/receipt/{rows[-1]['PAYMENT_ID']}"))
    assert "Financial summary Total $100 Paid $100 Balance $0" in text(
        admin.get(f"/admin/groups?q={gid}&group={gid}")
    )
    # Resubmitting checkout on a fully paid group must not create another row.
    retry = customer.post(
        f"/trips/{gid}/checkout",
        data={"csrf_token": form_token(customer), "method": "Bank Transfer"},
        follow_redirects=False,
    )
    assert retry.status_code == 400
    assert "Nothing is due" in retry.text
    assert payments(db, gid) == rows
    evidence("PAY-01", {
        "before": {"BILLED": "100.00", "PAID": "0.00", "BALANCE": "100.00"},
        "partial": {"BILLED": "100.00", "PAID": "30.00", "BALANCE": "70.00"},
        "full": {"BILLED": "100.00", "PAID": "100.00", "BALANCE": "0.00"},
        "new_payment_count": 2, "repeat_checkout_http": 400,
    }, {
        "group_id": gid, "before": before, "partial": after_partial, "full": after_full,
        "payments": rows, "partial_http": partial.status_code, "full_http": final.status_code,
        "repeat_checkout_http": retry.status_code,
        "customer_history_receipts_admin_refresh_and_relogin": "asserted",
    })


@pytest.mark.parametrize("amount,method,error", [
    ("0.00", "Credit Card", "Payment amount must be positive"),
    ("-1.00", "Credit Card", "Payment amount must be positive"),
    ("100.01", "Credit Card", "Payment is larger than the balance due"),
    ("10.00", "Cash", "Unsupported payment method"),
])
def test_invalid_payments_rejected_by_form_and_stored_procedure(
    db, payment_booking, client_factory, evidence, amount, method, error
):
    gid = payment_booking["gid"]
    before_balance, before_rows = balance(db, gid), payments(db, gid)
    admin = client_factory(role="admin")
    response = admin_payment(admin, gid, amount, method)
    assert response.status_code == 400
    assert balance(db, gid) == before_balance
    assert payments(db, gid) == before_rows
    # The database guard must also hold if form validation is bypassed.
    with pytest.raises(pymysql.err.MySQLError) as exc:
        db.call_proc("XAA_SP_RECORD_PAYMENT", [gid, Decimal(amount), method, 0])
    assert exc.value.args[0] == 1644
    assert error in str(exc.value)
    assert balance(db, gid) == before_balance
    assert payments(db, gid) == before_rows
    evidence(f"PAY-02-{amount}-{method}", {
        "http": 400, "sql_error": 1644, "payment_rows_added": 0, "balance_unchanged": True,
    }, {
        "group_id": gid, "amount": amount, "method": method, "http": response.status_code,
        "sql_error": exc.value.args[0], "sql_message": exc.value.args[1],
        "before": before_balance, "after": balance(db, gid),
        "payments_before": before_rows, "payments_after": payments(db, gid),
    })


@pytest.mark.parametrize("round_number", [1, 2, 3])
def test_concurrent_payments_cannot_overpay(db, payment_booking, evidence, round_number):
    gid = payment_booking["gid"]
    before = balance(db, gid)
    barrier = Barrier(2, timeout=10)

    def pay():
        # Each call opens a separate MySQL connection and transaction.
        barrier.wait()
        try:
            result = db.call_proc("XAA_SP_RECORD_PAYMENT", [gid, Decimal("60.00"), "Credit Card", 0])
            return {"result": "accepted", "payment_id": result[3]}
        except pymysql.err.MySQLError as exc:
            return {"result": "rejected", "code": exc.args[0], "message": exc.args[1]}

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(pay) for _ in range(2)]
        results = [future.result(timeout=20) for future in futures]
    assert sum(r["result"] == "accepted" for r in results) == 1, results
    rejected = next(r for r in results if r["result"] == "rejected")
    assert rejected["code"] == 1644
    assert "larger than the balance due" in rejected["message"]
    after = balance(db, gid)
    assert after == {
        "BILLED": Decimal("100.00"), "PAID": Decimal("60.00"), "BALANCE": Decimal("40.00")
    }
    rows = payments(db, gid)
    assert len(rows) == 1
    assert rows[0]["AMOUNT"] == Decimal("60.00")
    assert rows[0]["GROUP_ID"] == gid
    evidence(f"PAY-03-round-{round_number}", {
        "starting_balance": "100.00", "requests": ["60.00", "60.00"],
        "accepted": 1, "rejected": 1, "paid": "60.00", "balance": "40.00", "payment_rows": 1,
    }, {"group_id": gid, "before": before, "after": after, "results": results, "payments": rows})


@pytest.mark.parametrize("paid", [Decimal("150.00"), Decimal("200.00")])
def test_lowering_bill_below_paid_rolls_back_guest_and_package_edits(
    db, payment_booking, evidence, paid
):
    gid, customer = payment_booking["gid"], payment_booking["customer"]
    package = db.execute(
        "INSERT INTO XAA_PACKAGE (PACKAGE_NAME, PRICE, PRICE_BASIS, MIN_AGE) "
        "VALUES (%s, %s, %s, %s)", ("Payment rollback fixture", Decimal("100.00"), "Per Trip", 5)
    )
    guest = db.query_one(
        "SELECT g.BOOKING_ID, g.PASSENGER_ID FROM XAA_GUEST g "
        "JOIN XAA_BOOKING b ON b.BOOKING_ID = g.BOOKING_ID WHERE b.GROUP_ID = %s", (gid,)
    )
    db.execute("INSERT INTO XAA_PURCHASE (PACKAGE_ID, BOOKING_ID, PASSENGER_ID) VALUES (%s, %s, %s)",
               (package, guest["BOOKING_ID"], guest["PASSENGER_ID"]))
    assert balance(db, gid)["BILLED"] == Decimal("200.00")
    db.call_proc("XAA_SP_RECORD_PAYMENT", [gid, paid, "Bank Transfer", 0])
    before_balance, before_payments = balance(db, gid), payments(db, gid)
    before_guest = db.query_one("SELECT * FROM XAA_PASSENGER WHERE PASSENGER_ID = %s", (guest["PASSENGER_ID"],))
    before_purchases = db.query("SELECT * FROM XAA_PURCHASE WHERE BOOKING_ID = %s", (guest["BOOKING_ID"],))

    form = addon_form(db, gid)
    form[f"g{guest['PASSENGER_ID']}_first_name"] = "ShouldRollback"
    form.pop(f"pkg_{guest['BOOKING_ID']}_{guest['PASSENGER_ID']}", None)
    form["csrf_token"] = form_token(customer, f"/trips/{gid}/addons")
    response = customer.post(f"/trips/{gid}/addons", data=form, follow_redirects=False)
    assert response.status_code == 400
    assert "lower the total below what was already paid" in response.text
    after_guest = db.query_one("SELECT * FROM XAA_PASSENGER WHERE PASSENGER_ID = %s", (guest["PASSENGER_ID"],))
    after_purchases = db.query("SELECT * FROM XAA_PURCHASE WHERE BOOKING_ID = %s", (guest["BOOKING_ID"],))
    assert after_guest == before_guest
    assert after_purchases == before_purchases
    assert balance(db, gid) == before_balance
    assert payments(db, gid) == before_payments
    assert "ShouldRollback" not in text(customer.get(f"/trips?group={gid}"))
    evidence(f"PAY-04-paid-{paid}", {
        "http": 400, "attempted_billed": "100.00", "paid": str(paid),
        "guest_and_purchases_unchanged": True, "ledger_unchanged": True,
    }, {
        "group_id": gid, "http": response.status_code, "before": before_balance,
        "after": balance(db, gid), "guest_before": {k: before_guest[k] for k in ("PASSENGER_ID", "FIRST_NAME")},
        "guest_after": {k: after_guest[k] for k in ("PASSENGER_ID", "FIRST_NAME")},
        "purchases_before": before_purchases, "purchases_after": after_purchases,
        "payments_before": before_payments, "payments_after": payments(db, gid),
    })
