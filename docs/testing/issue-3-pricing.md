# Issue #3 - Room fares, age boundaries, and packages

Related issue: https://github.com/AlvinlolZ/care_webapp/issues/3

## Executed result

**8 passed, 0 failed** in 9.73 seconds on 2026-12-11 (America/New_York).
The only warning is Starlette's upstream deprecation notice about its httpx-based
TestClient. No production pricing defect was found in these cases.

- Application baseline: `ec83f20f3e42ad430ace48a7fc585bd6474958f7` (`main`).
- PR #1 is **not** included.
- Database: real **MySQL 9.5.0**, Python 3.12.14, pytest 9.2.0.
- The application routes, SQL views, constraints, and stored procedures run
  unchanged. Every test gets its own `care_test_<uuid>` schema loaded from
  `sql/part2_app.sql`; cleanup drops only that schema.
- [Machine-readable results](issue-3-results.json) retain the execution commit,
  working-tree state, HTTP statuses, expected/actual values, and SQL rows.
  The test file was present as an untracked working-tree addition during this run;
  its contents are included in this PR. This is not evidence of a clean-HEAD run.
- Scope: HTTP form submissions and assertions on rendered passenger/admin HTML,
  plus live SQL reads. No browser screenshot, JavaScript interaction, or visual
  layout audit is claimed. MySQL 8 was not executed in this run.

## Reproduce

Use the shared integration setup in [integration.md](integration.md), then run:

```bash
CARE_RUN_DB_TESTS=1 CARE_TEST_MYSQL_PORT=23306 \
  python -m pytest tests/integration/test_pricing.py -v \
  --evidence-dir .test-results/issue-3
```

Do not point the tests at a shared deployment. The fixture accepts only a local
host and creates uniquely named test schemas instead of resetting `pds`.

## Fixture/calculation table

The actual run used sailing 100021, departing 2027-08-05 and arriving 2027-08-12.
Each test calculates nights by subtracting those dates; `7` is the observed
result, not a constant in the expected-price calculation. Fixture IDs can repeat
between cases because each case uses a different database.

Prices are explicit test inputs: room rate **$123.45 per paying guest/night**,
nightly package **$10.25**, per-trip package **$49.99**, age-restricted package
**$13.37** with minimum age **21**. Expected results use Python `Decimal` and
fixture inputs, independently of the application's billing views.

| Case | Input / expected behavior | Actual result | Status |
| --- | --- | --- | --- |
| P3-AGE-+1 | Adult plus child born 2022-08-06; child is one day under 5 at sailing. Child charge $0; group $123.45 × 7 = **$864.15**. | Child age 4, charge $0, 2 guests occupy the room. SQL, passenger total and admin total all $864.15. | PASS |
| P3-AGE-+0 | Child born 2022-08-05; fifth birthday at sailing. Two paying guests: $123.45 × 7 × 2 = **$1,728.30**. | Child age 5, child fare $864.15; all three totals $1,728.30. | PASS |
| P3-AGE--1 | Child born 2022-08-04; one day over 5. Expected group **$1,728.30**. | Child age 5 and charged; all three totals $1,728.30. | PASS |
| P3-CAPACITY | One adult plus two under-5 children assigned to a 2-bed room. Expect rejection; free fare does not mean free capacity. | HTTP 400 with capacity message. Travel groups, bookings, passengers, guests, and purchases unchanged. | PASS |
| P3-PACKAGE-BASIS | Two adults each buy both package types. Room **$1,728.30**; packages ($10.25 × 7 + $49.99) × 2 = **$243.48**; billed **$1,971.78**. | Four purchase-charge rows match the per-person formulas. SQL and both displayed totals are $1,971.78; passenger fare rows show the correct separate room/package totals. | PASS |
| P3-MINAGE-+1 | Guest born 2006-08-06, one day below 21 on departure, buys minimum-age-21 package. | HTTP 400, no purchase, all five booking-related table counts unchanged. | PASS |
| P3-MINAGE-+0 | Guest born 2006-08-05 turns 21 on departure. | HTTP 303; stored guest age 21, one purchase, package total $13.37. | PASS |
| P3-ADD-REMOVE | Unpaid adult booking: add then remove $49.99 package. Expected billed **$864.15 → $914.14 → $864.15**. | Both submissions HTTP 303. Purchase count 0 → 1 → 0, view totals and refreshed passenger/admin pages match each step. | PASS |

The rejected capacity and minimum-age cases preserved these original row counts:
280 groups, 560 bookings, 1,040 passengers, 1,040 guests, and 3,880 purchases.

## SQL evidence

[Verification SQL](issue-3-verification.sql) contains the exact kinds of queries
used by the tests to inspect guest charges, package charges, group totals and raw
rows. The automated tests query these rows before fixture cleanup; the supplied
JSON preserves their results after the disposable schemas are removed.

## Business rules and limits

- Age is evaluated on the sailing date, including a birthday on that date.
- Under-5 guests pay no room fare and still use a bed.
- Package minimum age is the package's configured value. The database requires
  package minimum ages of at least 5, which these fixtures respect.
- Package quantities are per purchasing guest. A per-trip package is charged once
  for each purchasing guest; a per-night package is multiplied by trip nights.
- These cases exercise the passenger create/edit flow and admin **displayed**
  totals. They do not claim to validate every admin CRUD mutation or the payment
  transaction; payment coverage belongs to issue #4.
