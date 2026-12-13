# Issue #4: payment and balance validation

This suite verifies the existing payment workflow against real MySQL and the
FastAPI HTTP routes. It does not contact a payment gateway. The customer checkout
pays the entire outstanding balance; staff can record partial payments through
`/admin/t/payments/new`.

## Result

Tested revision: `c462ceef7a195be81cf31a9655bb8d455f998c43` (clean working tree).
[Actual pytest output](issue-4-pytest.txt).

**10 tests passed in 13.34 seconds.** The committed evidence is
[`issue-4-results.json`](issue-4-results.json). It includes execution time, exact
tested revision, runtime versions, per-test status, payment IDs, before/after
balances, SQL errors, and expected/actual results. The application baseline is
`ec83f20f3e42ad430ace48a7fc585bd6474958f7`; teammate PR #1 was not included.

Validation used Python 3.12.14 and MySQL 9.5.0. MySQL 8.0 was not run locally.
The suite uses the actual schema, views, and procedures from `sql/part2_app.sql`,
with only the database name replaced by a unique `care_test_*` name. Each test
loads a fresh schema and drops it afterward. The application's `pds` database is
never selected or reset by this test harness.

| Case | Inputs and independent expectation | Observed result |
| --- | --- | --- |
| PAY-01 | One adult × 5 nights × $20 = $100. Staff records $30 by Credit Card; customer pays the remaining $70 by Bank Transfer. | PASS: exactly two payment rows; billed/paid/balance changes from 100/0/100 to 100/30/70 to 100/100/0. |
| PAY-01 persistence | Reload My Trip, receipt, and staff pages; log out and log in again. | PASS: payment history, receipt amounts, selected group financial summary, and SQL view agree. |
| PAY-01 repeat checkout | Submit checkout after the balance reaches zero. | PASS: HTTP 400; no third payment and unchanged balances. |
| PAY-02 zero | $0 payment through staff form and direct stored-procedure invocation. | PASS: HTTP 400 and SQL error 1644; no ledger/balance change. |
| PAY-02 negative | -$1 payment through staff form and stored procedure. | PASS: HTTP 400 and SQL error 1644; no ledger/balance change. |
| PAY-02 overpayment | $100.01 against a $100 balance through staff form and stored procedure. | PASS: HTTP 400 and SQL error 1644; no ledger/balance change. |
| PAY-02 unsupported method | $10 with method `Cash` through staff form and stored procedure. | PASS: HTTP 400 and SQL error 1644; no ledger/balance change. |
| PAY-03, three isolated runs | Two worker threads synchronize at a barrier and each requests $60 against the same $100 starting balance, using separate MySQL connections. | PASS in all 3 runs: one payment accepted, one rejected with SQL error 1644; one $60 row, $60 paid and $40 remaining. |
| PAY-04 partly paid | $100 room fare + $100 package; $150 paid. Edit guest name and remove the package, which would reduce billed to $100. | PASS: HTTP 400; original guest row, package purchase, payment ledger, and 200/150/50 balances preserved. |
| PAY-04 fully paid | Same booking with $200 paid; attempt the same edit. | PASS: HTTP 400; guest, purchase, ledger and 200/200/0 balances preserved. |

No payment application defect was reproduced and no production code was changed
for this issue.

## Reproduce

Use a local disposable MySQL server and a database account allowed to create and
drop the test schemas. Install the app and test dependencies, then run from the
repository root:

```bash
python -m pip install -r requirements-test.txt
CARE_RUN_DB_TESTS=1 CARE_TEST_MYSQL_PORT=23306 \
  python -m pytest tests/integration/test_payments.py -v \
  --evidence-dir .test-results/issue-4
```

The harness also accepts `CARE_TEST_MYSQL_HOST`, `CARE_TEST_MYSQL_USER`,
`CARE_TEST_MYSQL_PASSWORD`, and `CARE_TEST_MYSQL_BIN`. Hosts are restricted to
loopback. The command intentionally opts into database tests; without the opt-in,
they are skipped, not reported as passed. No persistent app server is needed:
TestClient executes the real routes, authentication, CSRF validation, templates,
and MySQL access in process.

## SQL evidence

The assertions use these queries, with the new group ID supplied as a bound
parameter. IDs are recorded in the JSON evidence. Test schemas are dropped at the
end of each case, so use the queries against a separate throwaway manual fixture
if inspecting them interactively.

```sql
SELECT BILLED, PAID, BILLED - PAID AS BALANCE
FROM XAA_V_GROUP_BALANCE
WHERE GROUP_ID = %s;

SELECT PAYMENT_ID, GROUP_ID, AMOUNT, METHOD
FROM XAA_PAYMENT
WHERE GROUP_ID = %s
ORDER BY PAYMENT_ID;

SELECT * FROM XAA_PASSENGER WHERE PASSENGER_ID = %s;
SELECT * FROM XAA_PURCHASE WHERE BOOKING_ID = %s;
```

For each invalid request, complete before/after payment rows and balances must
match. Rollback cases additionally compare the entire passenger row and purchase
set. Concurrent payments assert both individual outcomes and the final ledger,
rather than treating an HTTP status alone as success.

## Limits and report-ready summary

These are HTTP/SQL integration results, not browser screenshots or load-test
capacity measurements. The race uses two concurrent stored-procedure callers and
three clean fixtures; it does not establish behavior at arbitrary production
load. The test runner emitted one third-party Starlette warning about future
`httpx` migration; it did not affect the result.

Report summary: payment verification confirmed persistent partial and full
payments, consistent customer/staff balances and receipts, rejection of invalid
amounts/methods, prevention of concurrent overpayment, and rollback when guest or
package edits would reduce the bill below the amount already paid.
