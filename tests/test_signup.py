"""Explicit smoke check against a running local app. Creates two test accounts.

    python3 tests/test_signup.py [http://localhost:8000]
    CARE_RUN_SIGNUP_TESTS=1 python -m pytest tests/test_signup.py
"""
import http.cookiejar
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from unittest import SkipTest

LOCAL_APP = "http://localhost:8000"


def client():
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))


def check_signup(base):
    email = f"signup-test-{time.time_ns()}@example.com"
    boundary = "éA1#" * 14 + "Ab"  # 58 characters, exactly 72 UTF-8 bytes
    good = dict(first_name="Zoë", last_name="O'Test", birth_date="1990-05-01", gender="F", nationality="Canadian",
                phone="+1 555 010 0000", street="1 Test St", city="Toronto", region="ON", country="Canada",
                postal_code="M5V 1A1", email=email.upper(), password=boundary, password2=boundary, next="/trips")

    def call(c, path, data=None):
        try:
            r = c.open(base + path, urllib.parse.urlencode(data).encode() if data else None)
        except urllib.error.HTTPError as e:
            r = e
        return r.status, urllib.parse.urlparse(r.url).path, r.read().decode()

    def post(c, path, data):
        tok = re.search(r'name="csrf_token" value="([^"]+)"', call(c, path)[2]).group(1)
        return call(c, path, {**data, "csrf_token": tok})

    def rejected(text, status=400, **change):
        got, _, html = post(client(), "/signup", {**good, **change})
        assert got == status and text in html, (change, got)
        assert good["password"] not in html, "password echoed back"

    rejected("not strong enough", password="password", password2="password")
    too_long = boundary + "1"
    rejected("not strong enough", password=too_long, password2=too_long)
    rejected("do not match", password2="Other#2026")
    rejected("18 or older", birth_date=f"{time.localtime().tm_year - 10}-01-01")
    rejected("E-mail is not valid", email="nope")
    assert call(client(), "/signup", good)[0] == 400, "missing CSRF token must be refused"

    c = client()
    status, path, html = post(c, "/signup", good)
    assert (status, path) == (200, "/trips") and "Welcome aboard, Zo" in html, (status, path)
    rejected("already exists", 409)
    assert post(client(), "/login", {"email": email, "password": good["password"], "next": "/"})[1] == "/"
    assert post(client(), "/signup", {**good, "email": "x" + email, "next": "//evil.com"})[1] == "/"
    print("signup ok:", email)


def test_signup():
    if os.environ.get("CARE_RUN_SIGNUP_TESTS") != "1":
        raise SkipTest("Set CARE_RUN_SIGNUP_TESTS=1 to create accounts on the local app")
    check_signup(LOCAL_APP)


if __name__ == "__main__":
    check_signup(sys.argv[1].rstrip("/") if len(sys.argv) > 1 else LOCAL_APP)
