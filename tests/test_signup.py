"""Signup check against a running LOCAL app (it creates one test account):
    docker compose up -d --build && python3 tests/test_signup.py
"""
import http.cookiejar
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"
EMAIL = f"signup-test-{int(time.time())}@example.com"
GOOD = dict(first_name="Zoë", last_name="O'Test", birth_date="1990-05-01", gender="F", nationality="Canadian",
            phone="+1 555 010 0000", street="1 Test St", city="Toronto", region="ON", country="Canada",
            postal_code="M5V 1A1", email=EMAIL.upper(), password="Sail#2026x", password2="Sail#2026x", next="/trips")


def client():
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))


def call(c, path, data=None):
    try:
        r = c.open(BASE + path, urllib.parse.urlencode(data).encode() if data else None)
    except urllib.error.HTTPError as e:
        r = e
    return r.status, urllib.parse.urlparse(r.url).path, r.read().decode()


def post(c, path, data):
    tok = re.search(r'name="csrf_token" value="([^"]+)"', call(c, path)[2]).group(1)
    return call(c, path, {**data, "csrf_token": tok})


def rejected(text, status=400, **change):
    got, _, html = post(client(), "/signup", {**GOOD, **change})
    assert got == status and text in html, (change, got)
    assert "Sail#2026x" not in html, "password echoed back"


rejected("not strong enough", password="password", password2="password")
rejected("not strong enough", password="é1#" * 20, password2="é1#" * 20)  # 60 characters but 80 bytes
rejected("do not match", password2="Other#2026")
rejected("18 or older", birth_date=f"{time.localtime().tm_year - 10}-01-01")
rejected("E-mail is not valid", email="nope")
assert call(client(), "/signup", GOOD)[0] == 400, "missing CSRF token must be refused"

c = client()
status, path, html = post(c, "/signup", GOOD)
assert (status, path) == (200, "/trips") and "Welcome aboard, Zo" in html, (status, path)
rejected("already exists", 409)
assert post(client(), "/login", {"email": EMAIL, "password": GOOD["password"], "next": "/"})[1] == "/"
assert post(client(), "/signup", {**GOOD, "email": "x" + EMAIL, "next": "//evil.com"})[1] == "/"
print("signup ok:", EMAIL)
