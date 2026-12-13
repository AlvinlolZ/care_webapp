# Issue #2 - booking persistence, conflict and rollback results

Issue: https://github.com/AlvinlolZ/care_webapp/issues/2

**Result: 7 passed, 0 failed, 0 skipped (7.48 seconds).** Executed December 12, 2026 UTC against committed test code `bc746c5` and application base `ec83f20`. Python 3.12.14; MySQL 9.5.0; pytest 9.2.0. PR #1 is not included. There is one upstream Starlette/httpx deprecation warning; it does not change the test result. No production defect was found by these cases and no application code was changed.

See [shared setup and isolation](README.md), [raw pytest output](issue-2-pytest.txt), [expected/actual HTTP and SQL evidence](issue-2-results.json), and [verification queries](issue-2-verification.sql).

| Case | Expected result | Observed result | Status |
| --- | --- | --- | --- |
| One-room booking | Search, sailing and review load; one group/booking/guest/purchase is added; existing account passenger is reused | Correct owner/trip/room links; passenger delta 0; visible after refresh, logout/login and in admin | PASS |
| Two-room booking | Two bookings and guests, one new passenger, one package purchase | All row deltas and room/guest assignments match; persistent on both portals | PASS |
| Over capacity | 3 guests in a 2-bed room rejected before persistence | GET redirects to room selection; direct POST returns 400; all six table counts unchanged | PASS |
| Stale selection | A second customer cannot submit an already-booked room | First booking succeeds, stale POST returns 400, no new rows | PASS |
| Concurrent booking | Exactly one of two submissions wins | Both handlers reach transaction entry; HTTP 303/400; exactly one group, booking, passenger and guest, with no partial loser rows | PASS |
| Mid-transaction database rejection | A failure at purchase insertion rolls back earlier writes | Temporary test trigger returns SQLSTATE 45000; HTTP 400; group, booking, passenger, guest, purchase and payment counts unchanged | PASS |
| Actual InnoDB deadlock | The victim transaction is retried and both operations commit once | MySQL error 1213 observed; worker attempt counts 1 and 2; each port counter increases by exactly 2 | PASS |

## Reproduce

```sh
CARE_RUN_DB_TESTS=1 CARE_TEST_MYSQL_PORT=23306 \
  python -m pytest tests/integration/test_booking.py -v \
  --evidence-dir .test-results/issue-2
```

The schema is rebuilt independently for each test. The sailing is created relative to the current date and latest seeded trip, so this suite does not stop working when the sample January 2027 sailings expire. Input trip/room/group IDs and before/after values are recorded in the JSON file. Expected table deltas are asserted against real SQL queries.

The deadlock case deliberately updates two disposable port rows in reverse order to test `run_with_retry` against real InnoDB error 1213. It is distinct from the booking conflict case: normal booking code orders room locks to avoid that cycle. The artificial purchase trigger exists only in the disposable test schema and verifies rollback after earlier inserts, not a claimed defect in the production schema.

## Report-ready summary

Booking validation confirmed persisted ownership, room and guest assignments across passenger and staff views. Stale and concurrent requests for the same room produced one successful booking without orphan records. A database rejection after earlier inserts rolled back the complete transaction. A separately induced InnoDB deadlock was automatically retried without lost or duplicate updates.

These are HTTP/SQL integration results, not browser screenshots, a deployment check or a MySQL 8 compatibility run. They do not certify unrelated registration features in PR #1 or completion of the project report.
