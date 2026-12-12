"""CARE Cruise web application (FastAPI).

Run from the care_webapp folder:
    uvicorn app.main:app --reload --port 8000
Customer site: http://localhost:8000/      Admin portal: http://localhost:8000/admin
"""
import logging
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

import pymysql
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from . import db, security
from .routes_admin import router as admin_router
from .routes_customer import router as customer_router
from .templating import templates

BASE = Path(__file__).resolve().parent
log = logging.getLogger("care")


def _secret_key() -> str:
    key = os.environ.get("CARE_SECRET_KEY")
    if key:
        return key
    f = BASE.parent / ".secret_key"
    if not f.exists():
        f.write_text(secrets.token_urlsafe(48))
        try:
            f.chmod(0o600)
        except OSError:
            pass
    return f.read_text().strip()


@asynccontextmanager
async def lifespan(app):
    app.state.db = db.Database()  # create the singleton pool at startup
    yield
    app.state.db.close()


app = FastAPI(lifespan=lifespan, title="CARE Cruise", docs_url=None, redoc_url=None, openapi_url=None)

# Signed, HttpOnly, SameSite=Lax session cookie that expires after 2 hours
app.add_middleware(
    SessionMiddleware,
    secret_key=_secret_key(),
    session_cookie="care_session",
    max_age=2 * 60 * 60,
    same_site="lax",
    https_only=os.environ.get("CARE_HTTPS") == "1",  # set on EC2, where nginx serves HTTPS
)

CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'self'; "
    "form-action 'self'; frame-ancestors 'none'"
)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["Content-Security-Policy"] = CSP
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    if request.url.path != "/static" and not request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store"
    return response


app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
app.include_router(customer_router)
app.include_router(admin_router, prefix="/admin")


# ------------------------------------------------------------ error handling
def _error_page(request, status, title, message):
    return templates.TemplateResponse(
        request, "error.html", {"title": title, "message": message}, status_code=status
    )


@app.exception_handler(security.LoginRequired)
async def _login_required(request: Request, exc: security.LoginRequired):
    target = "/admin/login" if exc.area == "admin" else "/login"
    nxt = request.url.path
    return RedirectResponse(f"{target}?next={nxt}", status_code=303)


@app.exception_handler(security.Forbidden)
async def _forbidden(request: Request, exc):
    return _error_page(request, 403, "Not allowed", "Your account does not have access to this page.")


@app.exception_handler(security.CSRFError)
async def _csrf(request: Request, exc):
    return _error_page(
        request, 400, "Form expired",
        "This form was not accepted because its security token is missing or out of date. "
        "Go back, reload the page and try again.",
    )


@app.exception_handler(StarletteHTTPException)
async def _http(request: Request, exc: StarletteHTTPException):
    if exc.status_code == 404:
        return _error_page(request, 404, "Page not found", "We could not find that page.")
    return _error_page(request, exc.status_code, "Error", "The request could not be completed.")


@app.exception_handler(pymysql.err.MySQLError)
async def _db(request: Request, exc):
    log.exception("Database error")  # details go to the server log only
    return _error_page(
        request, 500, "Database error",
        db.friendly_db_error(exc),
    )


@app.exception_handler(Exception)
async def _any(request: Request, exc):
    log.exception("Unhandled error")
    return _error_page(request, 500, "Something went wrong", "Please try again later.")


@app.get("/health", response_class=HTMLResponse)
def health():
    return "ok"
