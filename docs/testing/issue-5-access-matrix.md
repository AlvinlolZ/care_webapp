# Issue #5: access and security validation

The production login, session, role checks, ownership checks, CSRF validation and MySQL queries passed the cases below. No production-code change was needed for these cases.

- Issue: https://github.com/AlvinlolZ/care_webapp/issues/5
- Tested application baseline: `ec83f20f3e42ad430ace48a7fc585bd6474958f7` (`main`); PR #1 is not included.
- Tested test-suite commit: `90089c94916e4dff2e92bd8e99332d664716bf63` with a clean working tree.
- Executed at: `2026-12-12T05:04:20.776708+00:00`.
- Environment: Python `3.12.14`, MySQL `9.5.0`, FastAPI TestClient with real MySQL connections and stored procedures.
- Result: **21 passed, 0 failed, 0 skipped**, in **17.30 seconds**.
- One upstream Starlette warning recommends migrating TestClient from `httpx` to `httpx2`; it did not fail a test.

## Reproduce

Start a dedicated local MySQL server (the recorded run used port 23306), then run from the repository root:

```sh
python -m pip install -r requirements-test.txt
CARE_RUN_DB_TESTS=1 CARE_TEST_MYSQL_PORT=23306 python -m pytest tests/integration/test_access.py -v --evidence-dir .test-results/issue-5
```

Optional connection variables are `CARE_TEST_MYSQL_HOST`, `CARE_TEST_MYSQL_USER`, `CARE_TEST_MYSQL_PASSWORD` and `CARE_TEST_MYSQL_BIN`. Only a local host is accepted. Each test loads the real SQL into a new random `care_test_*` schema and drops that schema on completion. The application `pds` schema is not reset. The test session secret is generated in memory. Do not point these tests at a shared deployment.

The fixture creates two future bookings through the real customer forms, one owned by each seeded customer, with distinct synthetic guests. Each receives a small real stored-procedure payment so receipt and balance checks have positive controls. Dates remain relative to the current date and latest seeded sailing; tests do not depend on the January 2027 sample trips remaining in the future.

## Executed access matrix

| Session / case | Request or action | Expected | Actual | Status |
|---|---|---|---|---|
| Signed out (7 endpoints) | Customer home/trips/checkout/add-ons/receipt; admin dashboard/payments | 303 to the matching login without protected content | All 7 redirected; response bodies contained no passenger/admin details | PASS |
| Customer session | Read admin packages; POST a package creation with valid CSRF | 403 for both; database unchanged | 403/403; package and group rows unchanged | PASS |
| Admin session | Read customer trips; POST a customer booking with valid CSRF | 403 for both; database unchanged | 403/403; package and group rows unchanged | PASS |
| Customer A, own records | Checkout, add-ons, receipt and My Trip | 200 with the owned booking | All returned 200 and the owned guest was visible in My Trip | PASS |
| Customer A, customer B's IDs | Direct checkout, add-ons and receipt | 404 with no B data | All returned 404 | PASS |
| Customer A, foreign My Trip selection | `/trips?group=B` | Do not expose or select B | 200 with an owned fallback; no B option, guest or receipt link | PASS |
| Customer A, own group + B's payment ID | Receipt URL | 404 | 404; B's receipt was absent | PASS |
| Customer A, B's booking + valid CSRF | Pay and edit B's guest name | 404; no payment/guest/purchase/balance mutation | 404/404; complete before/after group snapshots match | PASS |
| Customer A, own valid form | Edit a guest name | Persist successfully; bill and payments unchanged | 303, updated name visible after refresh; bill/payments unchanged | PASS |
| Customer A, missing/invalid CSRF (2 cases) | Submit an otherwise valid owned add-ons form | 400; no mutation | Both 400 with Form expired; snapshots match | PASS |
| Customer/admin logout (2 cases) | Logout then request a protected page | Protected page requires login again | Both changed from 200 to 303 login redirects | PASS |
| Signed out SQL injection probe | Login identifier containing an OR tautology | No authenticated session or user mutation | 401 login, then 303 protected page; users unchanged | PASS |
| Admin SQL injection probe | Search for a quote/OR/comment payload | Treat it as a literal string | 200 with zero passenger/group/trip matches; passenger count unchanged | PASS |
| Admin reflected XSS probe | Search for a harmless script marker | Escaped text with no active script node | Escaped text, no marker in script nodes, CSP and nosniff present | PASS |
| Admin stored XSS + CRUD control | Create/read/edit/delete a package with a script marker; view it in passenger review | Successful CRUD, escaped output on both portals | 303 on writes, database insert/edit/delete verified, marker escaped on both portals | PASS |

## Evidence and limits

- [Machine-readable results and HTTP/SQL evidence](issue-5-results.json) records all 21 tests and their expected/actual observations. The foreign-write case includes full before/after rows and balances for the synthetic booking; the CRUD case includes inserted/updated/deleted package observations.
- [Captured pytest output](issue-5-pytest.txt) records the pass summary and warning. Local checkout/environment path prefixes were replaced with placeholders; no credentials, session cookies or CSRF values are recorded.
- These are HTTP integration tests, not browser visual tests or a comprehensive penetration test. XSS assertions inspect rendered HTML, script nodes and response headers; they do not claim to have exercised every browser attack vector.
- MySQL 9.5.0 is the locally installed MySQL used for this run. A MySQL 8 run has not been performed.
- Registration is absent from the tested `main` baseline and is introduced by the separate open PR #1. This suite does not claim to validate that unmerged registration flow.
- Logout checks verify a cleared client session. They do not assert server-side revocation of a copied stateless session cookie.

## Report-ready summary

Access-control checks passed for signed-out users, customer/admin role boundaries and booking ownership. Customers could access and update their own bookings but could not read, pay or edit another customer's booking. Rejected mutations left MySQL rows and calculated balances unchanged. Missing/invalid CSRF tokens were rejected. Representative SQL injection inputs remained data, and reflected/stored script markers were HTML-escaped on the tested pages. All 21 executed integration cases passed on the stated local environment.
