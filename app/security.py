"""Authentication, authorization and web-security helpers."""
import re
import secrets
import time
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal

import bcrypt
from fastapi import Request
from fastapi.templating import Jinja2Templates
from starlette.datastructures import FormData

from . import db

# ---------------------------------------------------------------- passwords
BCRYPT_ROUNDS = 12


def hash_password(plain: str) -> str:
    return bcrypt.hashpw(plain.encode("utf-8"), bcrypt.gensalt(BCRYPT_ROUNDS)).decode()


def verify_password(plain: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))
    except ValueError:
        return False


PASSWORD_RULE = "At least 8 characters with a letter, a number and a symbol."


def password_ok(pw: str) -> bool:
    return (
        len(pw) >= 8 and len(pw.encode("utf-8")) <= 72  # bcrypt's limit is 72 bytes
        and bool(re.search(r"[A-Za-z]", pw))
        and bool(re.search(r"\d", pw))
        and bool(re.search(r"[^A-Za-z0-9]", pw))
    )


# ------------------------------------------------- login throttling (brute force)
_FAILS = defaultdict(list)
MAX_FAILS = 5
LOCK_SECONDS = 300


def login_locked(key: str, limit: int = MAX_FAILS) -> bool:
    now = time.time()
    _FAILS[key] = [t for t in _FAILS[key] if now - t < LOCK_SECONDS]
    return len(_FAILS[key]) >= limit


def record_login_failure(key: str):
    _FAILS[key].append(time.time())


def clear_login_failures(key: str):
    _FAILS.pop(key, None)


# ------------------------------------------------------------------ sessions
class LoginRequired(Exception):
    def __init__(self, area="customer"):
        self.area = area


class Forbidden(Exception):
    pass


def start_session(request: Request, user: dict):
    """Log a user in. The old session is cleared first (prevents session fixation)."""
    request.session.clear()
    request.session.update(
        uid=user["USER_ID"],
        role=user["USER_ROLE"],
        csrf=secrets.token_urlsafe(32),
        t=int(time.time()),
    )


def current_user(request: Request):
    uid = request.session.get("uid")
    if not uid:
        return None
    if not hasattr(request.state, "user"):  # State keeps attrs in _state, not __dict__
        user = db.query_one(
            "SELECT USER_ID, EMAIL, USER_ROLE, PASSENGER_ID, DISPLAY_NAME, IS_ACTIVE "
            "FROM XAA_USER WHERE USER_ID = %s",
            (uid,),
        )
        if not user or user["IS_ACTIVE"] != "Y":
            request.session.clear()
            user = None
        request.state.user = user
    return request.state.user


def require_customer(request: Request) -> dict:
    user = current_user(request)
    if not user:
        raise LoginRequired("customer")
    if user["USER_ROLE"] != "CUSTOMER":
        raise Forbidden()
    return user


def require_admin(request: Request) -> dict:
    user = current_user(request)
    if not user:
        raise LoginRequired("admin")
    if user["USER_ROLE"] != "ADMIN":
        raise Forbidden()
    return user


# ---------------------------------------------------------------------- CSRF
def csrf_token(request: Request) -> str:
    tok = request.session.get("csrf")
    if not tok:
        tok = secrets.token_urlsafe(32)
        request.session["csrf"] = tok
    return tok


class CSRFError(Exception):
    pass


async def checked_form(request: Request) -> FormData:
    """Read a POSTed form and reject it unless it carries this session's CSRF token."""
    form = await request.form()
    sent = form.get("csrf_token", "")
    if not sent or not secrets.compare_digest(str(sent), request.session.get("csrf", "")):
        raise CSRFError()
    return form


# ------------------------------------------------------------- flash messages
def flash(request: Request, message: str, kind: str = "ok"):
    msgs = request.session.get("flash", [])
    msgs.append([kind, message])
    request.session["flash"] = msgs[-5:]


def pop_flashes(request: Request):
    return request.session.pop("flash", [])


# ----------------------------------------------------------- input validation
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_RE = re.compile(r"^[0-9+()\-. ]{6,30}$")
NAME_RE = re.compile(r"^[^<>{}\[\]\\;`$]{1,40}$")


class Invalid(Exception):
    pass


def clean_text(value, label, max_len, required=True, pattern=None):
    v = (value or "").strip()
    if not v:
        if required:
            raise Invalid(f"{label} is required.")
        return None
    if len(v) > max_len:
        raise Invalid(f"{label} must be at most {max_len} characters.")
    if any(ord(c) < 32 for c in v):
        raise Invalid(f"{label} contains invalid characters.")
    if pattern is not None and not pattern.match(v):
        raise Invalid(f"{label} is not valid.")
    return v


def clean_int(value, label, lo=None, hi=None, required=True):
    v = (str(value) if value is not None else "").strip()
    if not v:
        if required:
            raise Invalid(f"{label} is required.")
        return None
    if not re.fullmatch(r"-?\d{1,10}", v):
        raise Invalid(f"{label} must be a whole number.")
    n = int(v)
    if (lo is not None and n < lo) or (hi is not None and n > hi):
        raise Invalid(f"{label} is out of range.")
    return n


def clean_decimal(value, label, lo=None, hi=None, required=True):
    v = (str(value) if value is not None else "").strip()
    if not v:
        if required:
            raise Invalid(f"{label} is required.")
        return None
    if not re.fullmatch(r"-?\d{1,9}(\.\d{1,2})?", v):
        raise Invalid(f"{label} must be a number with at most 2 decimals.")
    d = Decimal(v)
    if (lo is not None and d < Decimal(str(lo))) or (hi is not None and d > Decimal(str(hi))):
        raise Invalid(f"{label} is out of range.")
    return d


def clean_date(value, label, required=True):
    v = (value or "").strip()
    if not v:
        if required:
            raise Invalid(f"{label} is required.")
        return None
    try:
        return datetime.strptime(v, "%Y-%m-%d").date()
    except ValueError:
        raise Invalid(f"{label} must be a valid date.")


def clean_datetime(value, label, required=True):
    v = (value or "").strip()
    if not v:
        if required:
            raise Invalid(f"{label} is required.")
        return None
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(v, fmt)
        except ValueError:
            pass
    raise Invalid(f"{label} must be a valid date and time.")


def clean_time(value, label, required=True):
    v = (value or "").strip()
    if not v:
        if required:
            raise Invalid(f"{label} is required.")
        return None
    for fmt in ("%H:%M", "%H:%M:%S"):
        try:
            return datetime.strptime(v, fmt).time()
        except ValueError:
            pass
    raise Invalid(f"{label} must be a valid time.")


def clean_choice(value, label, choices, required=True):
    v = (value or "").strip()
    if not v and not required:
        return None
    if v not in choices:
        raise Invalid(f"{label} must be one of: {', '.join(choices)}.")
    return v


def safe_next(url: str, default: str) -> str:
    """Only allow local redirects (prevents open-redirect attacks)."""
    if url and url.startswith("/") and not url.startswith("//") and "\\" not in url:
        return url
    return default


# ---------------------------------------------------------------- templates
def money(v):
    if v is None:
        return "-"
    v = Decimal(v)
    if v == v.to_integral_value():
        return "${:,.0f}".format(v)
    return "${:,.2f}".format(v)


def fmt_date(v, fmt="%b %-d, %Y"):
    if not v:
        return ""
    if isinstance(v, str):
        return v
    return v.strftime(fmt)


def hhmm(v):
    """MySQL TIME arrives as a timedelta; show it as HH:MM."""
    if v is None or v == "":
        return ""
    if hasattr(v, "total_seconds"):
        m = int(v.total_seconds()) // 60
        return f"{(m // 60) % 24:02d}:{m % 60:02d}"
    if hasattr(v, "strftime"):
        return v.strftime("%H:%M")
    s = str(v)
    return s[:5] if len(s) >= 5 and s[2] == ":" else s


def age_on(birth: date, on) -> int:
    if isinstance(on, datetime):
        on = on.date()
    return on.year - birth.year - ((on.month, on.day) < (birth.month, birth.day))


def make_templates(directory: str) -> Jinja2Templates:
    # Jinja2Templates enables autoescaping for .html files: every {{ value }}
    # is HTML-escaped, which is the main defence against stored/reflected XSS.
    t = Jinja2Templates(directory=directory)
    t.env.autoescape = True
    t.env.filters["money"] = money
    t.env.filters["d"] = fmt_date
    t.env.filters["hhmm"] = hhmm
    t.env.add_extension("jinja2.ext.loopcontrols")
    t.env.globals["csrf_token"] = csrf_token
    t.env.globals["age_on"] = age_on
    return t
