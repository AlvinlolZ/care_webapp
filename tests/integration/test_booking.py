"""Issue #2: real booking transactions, persistence, conflicts and deadlocks."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier

from bs4 import BeautifulSoup
import pymysql
import pytest

from tests.integration.support import (booking_form, csrf, form_token, group_id, login,
                                      submit_booking, table_counts)

pytestmark = pytest.mark.integration


def room_numbers(sailing, count=1):
    return [int(r["ROOM_NO"]) for r in sailing["rooms"] if r["BEDS"] >= 2][:count]


@pytest.mark.parametrize("room_count", [1, 2], ids=["one-room", "two-rooms"])
def test_booking_persists_across_customer_and_admin(db, client_factory, sailing, evidence, room_count):
    client = client_factory()
    rooms = room_numbers(sailing, room_count)
    package = db.query_one("SELECT PACKAGE_ID FROM XAA_PACKAGE ORDER BY PACKAGE_ID LIMIT 1")["PACKAGE_ID"]
    guests = [{"room": rooms[0], "is_me": "Y", "pkg": [package]}]
    if room_count == 2:
        guests.append({"room": rooms[1], "first_name": "Secondguest"})
    before = table_counts(db)
    # Follow the rendered search -> sailing -> review flow before submitting.
    home = client.get("/", params={"month": sailing["start"].strftime("%Y-%m"), "adults": room_count})
    assert home.status_code == 200
    assert f'/sailing/{sailing["id"]}' in home.text
    details = client.get(f'/sailing/{sailing["id"]}', params={"adults": room_count})
    assert details.status_code == 200
    review = client.get(f'/book/{sailing["id"]}', params={"rooms": ",".join(map(str, rooms)), "adults": room_count})
    assert review.status_code == 200
    data = booking_form(rooms, guests)
    data["csrf_token"] = csrf(review)
    response = client.post(f'/book/{sailing["id"]}', data=data)
    gid = group_id(response)
    after = table_counts(db)
    delta = {name: after[name] - before[name] for name in before}
    expected = dict(XAA_TRAVEL_GROUP=1, XAA_BOOKING=room_count, XAA_PASSENGER=room_count-1,
                    XAA_GUEST=room_count, XAA_PURCHASE=1, XAA_PAYMENT=0)
    assert delta == expected
    owner = db.query_one("SELECT USER_ID,PASSENGER_ID FROM XAA_USER WHERE EMAIL=%s", ("noah@example.com",))
    group = db.query_one("SELECT TRIP_ID,BOOKED_BY FROM XAA_TRAVEL_GROUP WHERE GROUP_ID=%s", (gid,))
    assert group == {"TRIP_ID": sailing["id"], "BOOKED_BY": owner["USER_ID"]}
    linked = db.query("""SELECT b.ROOM_NO,gu.PASSENGER_ID FROM XAA_BOOKING b
        JOIN XAA_GUEST gu ON gu.BOOKING_ID=b.BOOKING_ID WHERE b.GROUP_ID=%s ORDER BY b.ROOM_NO""", (gid,))
    assert [int(row["ROOM_NO"]) for row in linked] == rooms
    assert linked[0]["PASSENGER_ID"] == owner["PASSENGER_ID"]
    purchases = db.query("""SELECT pu.PACKAGE_ID,pu.PASSENGER_ID,b.ROOM_NO
        FROM XAA_PURCHASE pu JOIN XAA_BOOKING b ON b.BOOKING_ID=pu.BOOKING_ID
        WHERE b.GROUP_ID=%s""", (gid,))
    assert len(purchases) == 1
    assert purchases[0] == {"PACKAGE_ID": package, "PASSENGER_ID": owner["PASSENGER_ID"], "ROOM_NO": rooms[0]}
    names = db.query("""SELECT p.FIRST_NAME,b.ROOM_NO FROM XAA_PASSENGER p
        JOIN XAA_GUEST gu ON gu.PASSENGER_ID=p.PASSENGER_ID
        JOIN XAA_BOOKING b ON b.BOOKING_ID=gu.BOOKING_ID WHERE b.GROUP_ID=%s ORDER BY b.ROOM_NO""", (gid,))
    assert names[0]["FIRST_NAME"] == "Noah"
    if room_count == 2:
        assert names[1] == {"FIRST_NAME": "Secondguest", "ROOM_NO": rooms[1]}
    def assert_selected_booking(page):
        assert page.status_code == 200
        soup = BeautifulSoup(page.text, "html.parser")
        assert soup.select_one('select[name="group"] option[selected]')["value"] == str(gid)
        detail = soup.select_one(".col-main")
        assert f"Travel group {gid}" in detail.get_text(" ", strip=True)
        for row in names:
            assert row["FIRST_NAME"] in detail.get_text(" ", strip=True)
            assert f"Room {row['ROOM_NO']}" in detail.get_text(" ", strip=True)
    statuses = []
    for _ in range(2):
        page = client.get("/trips", params={"group": gid})
        assert_selected_booking(page)
        statuses.append(page.status_code)
    assert client.post("/logout", data={"csrf_token": form_token(client)}).status_code == 303
    login(client)
    assert_selected_booking(client.get("/trips", params={"group": gid}))
    admin = client_factory(role="admin")
    page = admin.get("/admin/groups", params={"group": gid})
    assert page.status_code == 200
    staff = BeautifulSoup(page.text, "html.parser").select_one("section.card.pad")
    assert f"Selected booking: G-{gid}" in staff.get_text(" ", strip=True)
    for row in names:
        assert row["FIRST_NAME"] in staff.get_text(" ", strip=True)
        assert f"Room {row['ROOM_NO']}" in staff.get_text(" ", strip=True)
    evidence(f"booking-{room_count}-room", expected,
             {"group_id": gid, "owner": group, "row_delta": delta, "linked_guests": linked, "purchases": purchases, "guest_names": names,
              "customer_refresh_http": statuses, "admin_http": page.status_code})


def test_capacity_rejection_leaves_all_tables_unchanged(db, client_factory, sailing, evidence):
    client = client_factory()
    room = next(r for r in sailing["rooms"] if r["BEDS"] == 2)
    rooms = [int(room["ROOM_NO"])]
    before = table_counts(db)
    review = client.get(f'/book/{sailing["id"]}', params={"rooms": rooms[0], "adults": 3})
    assert review.status_code == 303
    response = submit_booking(client, sailing["id"], rooms, [{}, {}, {}])
    assert response.status_code == 400 and "sleeps 2" in response.text
    after = table_counts(db)
    assert after == before
    evidence("capacity", {"GET": 303, "POST": 400, "tables": before},
             {"GET": review.status_code, "POST": response.status_code, "tables": after})


def test_stale_room_selection_cannot_create_second_booking(db, client_factory, sailing, evidence):
    a, b = client_factory(), client_factory(identity="liam")
    rooms = room_numbers(sailing)
    stale = b.get(f'/book/{sailing["id"]}', params={"rooms": rooms[0], "adults": 1})
    assert stale.status_code == 200
    gid = group_id(submit_booking(a, sailing["id"], rooms, [{"first_name": "Winner"}]))
    before = table_counts(db)
    data = booking_form(rooms, [{"first_name": "Staleguest"}])
    data["csrf_token"] = csrf(stale)
    rejected = b.post(f'/book/{sailing["id"]}', data=data)
    assert rejected.status_code == 400
    assert "just booked" in rejected.text
    assert table_counts(db) == before
    evidence("stale-selection", {"second_post": 400, "tables": before},
             {"winning_group": gid, "second_post": rejected.status_code, "tables": table_counts(db)})


def test_concurrent_booking_has_one_winner_and_no_partial_loser(db, client_factory, sailing, monkeypatch, evidence):
    a, b = client_factory(), client_factory(identity="liam")
    rooms = room_numbers(sailing)
    forms = []
    for index, client in enumerate((a,b)):
        data = booking_form(rooms, [{"first_name": f"Concurrent{index}"}])
        data["csrf_token"] = form_token(client)
        forms.append(data)
    # Synchronize after both HTTP handlers validated availability, before locking.
    rendezvous = Barrier(2)
    original = db.run_with_retry
    def synchronized(work, *args, **kwargs):
        rendezvous.wait(timeout=15)
        return original(work, *args, **kwargs)
    monkeypatch.setattr(db, "run_with_retry", synchronized)
    before = table_counts(db)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(client.post, f'/book/{sailing["id"]}', data=data)
                   for client,data in zip((a,b),forms)]
        responses = [future.result(timeout=30) for future in futures]
    assert sorted(r.status_code for r in responses) == [303,400]
    after = table_counts(db)
    delta = {name: after[name]-before[name] for name in before}
    assert delta == dict(XAA_TRAVEL_GROUP=1,XAA_BOOKING=1,XAA_PASSENGER=1,XAA_GUEST=1,XAA_PURCHASE=0,XAA_PAYMENT=0)
    count = db.query_one("""SELECT COUNT(*) AS n FROM XAA_BOOKING b JOIN XAA_TRAVEL_GROUP g
        ON g.GROUP_ID=b.GROUP_ID WHERE g.TRIP_ID=%s AND b.ROOM_NO=%s""", (sailing["id"],rooms[0]))["n"]
    assert count == 1
    evidence("concurrent-room", {"statuses": [303,400], "bookings": 1},
             {"statuses": sorted(r.status_code for r in responses), "bookings": count, "row_delta": delta})


def test_database_failure_after_inserts_rolls_back_entire_booking(db, client_factory, sailing, evidence):
    client = client_factory()
    rooms = room_numbers(sailing)
    package = db.query_one("SELECT PACKAGE_ID FROM XAA_PACKAGE ORDER BY PACKAGE_ID LIMIT 1")["PACKAGE_ID"]
    # A real database rejection at the last insert exercises rollback of earlier writes.
    db.execute("""CREATE TRIGGER validation_reject_purchase BEFORE INSERT ON XAA_PURCHASE
        FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Validation purchase rejection'""")
    before = table_counts(db)
    response = submit_booking(client, sailing["id"], rooms, [{"pkg": [package]}])
    assert response.status_code == 400 and "Validation purchase rejection" in response.text
    after = table_counts(db)
    assert after == before
    evidence("transaction-rollback", {"status": 400, "tables": before}, {"status": response.status_code, "tables": after})


def test_actual_innodb_deadlock_is_retried_without_lost_updates(db, monkeypatch, evidence):
    ports = db.query("SELECT PORT_ID,PARKING FROM XAA_PORT ORDER BY PORT_ID LIMIT 2")
    ids = [row["PORT_ID"] for row in ports]
    before = {row["PORT_ID"]: int(row["PARKING"]) for row in ports}
    barrier, attempts, codes = Barrier(2), [0,0], []
    original_transaction = db.transaction
    @contextmanager
    def observed_transaction(*args, **kwargs):
        try:
            with original_transaction(*args, **kwargs) as cursor:
                yield cursor
        except pymysql.err.OperationalError as exc:
            codes.append(exc.args[0])
            raise
    monkeypatch.setattr(db, "transaction", observed_transaction)
    def worker(index):
        order = ids if index == 0 else list(reversed(ids))
        def work(cur):
            attempts[index] += 1
            cur.execute("UPDATE XAA_PORT SET PARKING=PARKING+1 WHERE PORT_ID=%s", (order[0],))
            if attempts[index] == 1:
                barrier.wait(timeout=15)
            cur.execute("UPDATE XAA_PORT SET PARKING=PARKING+1 WHERE PORT_ID=%s", (order[1],))
        db.run_with_retry(work, isolation="READ COMMITTED")
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(worker,i) for i in range(2)]
        for future in futures:
            future.result(timeout=30)
    after = {row["PORT_ID"]: int(row["PARKING"]) for row in db.query(
        "SELECT PORT_ID,PARKING FROM XAA_PORT WHERE PORT_ID IN (%s,%s)", ids)}
    assert codes == [1213]
    assert sorted(attempts) == [1,2]
    assert after == {pid:value+2 for pid,value in before.items()}
    evidence("real-deadlock-retry", {"mysql_error": 1213, "successful_transactions": 2, "increment_per_row": 2},
             {"mysql_errors": codes, "attempts": attempts, "before": before, "after": after})
