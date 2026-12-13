# CARE integration validation

These tests exercise the real FastAPI routes and the SQL in `sql/part2_app.sql` with real MySQL connections. The original evidence covers `main` at `ec83f20f3e42ad430ace48a7fc585bd6474958f7`, before the signup and connection pool changes in PR #1. With the pooled app, each test opens its own pool and closes it before removing its schema.

## Run safely

Use a **local disposable MySQL instance** and a user allowed to create/drop test schemas. Never load the seed script directly against a shared installation: the original script resets `pds`. The test fixture changes that name to a random `care_test_<uuid>` schema, loads the actual tables/data/views/procedures, and drops only that schema in teardown. Every test starts with fresh data. Non-local host names are rejected. Interrupted runs can leave a `care_test_...` schema; inspect it and remove that exact schema if necessary.

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-test.txt
CARE_RUN_DB_TESTS=1 CARE_TEST_MYSQL_PORT=23306 \
  python -m pytest tests/integration/test_booking.py -v \
  --evidence-dir .test-results/issue-2
```

Configure the port for your disposable server. Optional variables are `CARE_TEST_MYSQL_HOST` (default `127.0.0.1`), `CARE_TEST_MYSQL_USER` (default `root`), `CARE_TEST_MYSQL_PASSWORD`, and `CARE_TEST_MYSQL_BIN`. The MySQL command-line client is needed to load the real `DELIMITER`/stored-procedure script. Application `CARE_DB_*` settings are not used. A random test session-signing key is generated in memory. Without `CARE_RUN_DB_TESTS=1`, database tests are explicitly **skipped**, not counted as passing.

Run all available integration files with `python -m pytest tests/integration -v` under the same environment. Each issue's PR adds its own test file, results summary, verification SQL and sanitized JSON evidence. Evidence includes expected/actual values and HTTP outcomes; cookies, passwords and CSRF tokens are not recorded. It also records the tested commit, working-tree state, runtime versions and each executed test status. Historical evidence remains a record of that run, not a guarantee about later changes.

## What this evidence proves

The original run used Python 3.12.14 and **MySQL 9.5.0** on macOS. HTTP checks inspect server-rendered pages and exercise real signed sessions, CSRF handling and database transactions. They do not cover MySQL 8, browser layout or a deployed site.

The first PR provides the shared harness and issue #2 booking coverage. The pricing, payment and access PRs build on it, with their own results. The signup smoke check runs separately against a running local app and creates test accounts.
