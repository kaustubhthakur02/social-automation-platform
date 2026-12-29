"""Login for the one admin (you) and for the clients. Every page needs it except PUBLIC_PATHS and PUBLIC_PREFIXES.

A client only gets the pages under /my, which show only that client: logins.py checks which one it is.

Set or change the password with: uv run python -m app.auth
"""

import getpass
import hashlib
import hmac
import secrets
import time
from pathlib import Path
from threading import Lock
from typing import Annotated

from dotenv import set_key
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.models import Business

# /webhook is called by Meta, which can't log in: it has its own token and signature checks
PUBLIC_PATHS = {"/login", "/health", "/webhook"}
# /approve/<token> is opened by approvers: the token in the link is the check
# /media/<name> is opened by approvers and Meta: the long random name is the check
PUBLIC_PREFIXES = ("/approve/", "/media/")
CLIENT_HOME = "/my"
MIN_PASSWORD_LENGTH = 12
MAX_FAILURES = 5
FAILURE_WINDOW = 15 * 60  # seconds

router = APIRouter(include_in_schema=False)

PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Log in - KriyoLabs</title>
<style>
 body{{font-family:system-ui,sans-serif;max-width:340px;margin:80px auto;padding:0 16px;color:#222}}
 input{{width:100%;box-sizing:border-box;padding:10px;margin:6px 0 14px;font:inherit}}
 button{{width:100%;padding:12px;border:0;border-radius:8px;font:inherit;cursor:pointer;background:#16a34a;color:#fff}}
 .hint{{color:#595959;font-size:.9rem}}
 .bad{{padding:12px;border-radius:8px;margin-bottom:16px;background:#fee2e2}}
</style></head><body>
<h1>KriyoLabs</h1>
{message}
<form method="post" action="/login">
 <label for="name">Login name</label>
 <input id="name" name="name" autocomplete="username" autocapitalize="none" maxlength="100" autofocus>
 <label for="password">Password</label>
 <input id="password" type="password" name="password" autocomplete="current-password" required>
 <button type="submit">Log in</button>
 <p class="hint">KriyoLabs team: leave the login name empty.</p>
</form></body></html>"""


def _scrypt(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=2**26)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"{salt.hex()}:{_scrypt(password, salt).hex()}"


def password_ok(password: str, stored: str) -> bool:
    salt, _, expected = stored.partition(":")
    return hmac.compare_digest(_scrypt(password, bytes.fromhex(salt)).hex(), expected)


class LoginLimiter:
    """Allows MAX_FAILURES wrong passwords per address in FAILURE_WINDOW. Resets when the app restarts."""

    def __init__(self):
        self._attempts: dict[str, list[float]] = {}
        self._lock = Lock()

    def allow(self, address: str) -> bool:
        """Count the attempt before the password is checked, so parallel guesses can't slip through."""
        oldest = time.monotonic() - FAILURE_WINDOW
        with self._lock:
            self._attempts = {a: times for a, times in self._attempts.items() if times[-1] > oldest}
            recent = [t for t in self._attempts.get(address, []) if t > oldest]
            if len(recent) >= MAX_FAILURES:
                return False
            self._attempts[address] = [*recent, time.monotonic()]
            return True

    def forgive(self, address: str) -> None:
        """Forget only the last attempt. A client who logs in must not get new guesses for the admin's password."""
        with self._lock:
            times = self._attempts.get(address, [])[:-1]
            if times:
                self._attempts[address] = times
            else:
                self._attempts.pop(address, None)

    def reset(self, address: str) -> None:
        with self._lock:
            self._attempts.pop(address, None)


limiter = LoginLimiter()


async def require_login(request: Request, call_next):
    """Middleware: runs before every route, so new routes are locked by default."""
    path = request.url.path
    if path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES) or request.session.get("admin"):
        return await call_next(request)
    if request.session.get("client"):
        if path == CLIENT_HOME or path.startswith(f"{CLIENT_HOME}/") or path == "/logout":
            return await call_next(request)
        if request.method == "GET" and "text/html" in request.headers.get("accept", ""):
            return RedirectResponse(CLIENT_HOME, status_code=303)
        return JSONResponse({"detail": "Not allowed"}, status_code=403)
    if request.method == "GET" and "text/html" in request.headers.get("accept", ""):
        return RedirectResponse("/login", status_code=303)
    return JSONResponse({"detail": "Not logged in"}, status_code=401)


def login_page(error: str = "", status_code: int = 200) -> HTMLResponse:
    message = f'<div class="bad">{error}</div>' if error else ""
    return HTMLResponse(PAGE.format(message=message), status_code=status_code)


@router.get("/login")
def show_login():
    return login_page()


def fingerprint(stored: str) -> str:
    """Kept in the client's cookie, so a new password logs out every browser that used the old one."""
    return hashlib.sha256(stored.encode()).hexdigest()[:32]


NOBODY = hash_password(secrets.token_urlsafe(32))  # checked when a name doesn't exist, so that takes as long


def log_in_client(request: Request, db: Session, name: str, password: str):
    address = request.client.host if request.client else ""
    if not limiter.allow(address):
        return login_page("Too many wrong passwords. Try again in 15 minutes.", 429)
    business = db.scalar(select(Business).where(Business.login_name == name, Business.login_hash.is_not(None)))
    if not password_ok(password, business.login_hash if business else NOBODY) or business is None:
        return login_page("Wrong login name or password.", 401)
    limiter.forgive(address)
    request.session.clear()
    request.session["client"] = business.id
    request.session["key"] = fingerprint(business.login_hash)
    return RedirectResponse(CLIENT_HOME, status_code=303)


@router.post("/login")
def log_in(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    password: Annotated[str, Form(max_length=1000)],
    name: Annotated[str, Form(max_length=100)] = "",
):
    if name.strip():
        return log_in_client(request, db, name.strip().lower(), password)
    if not settings.admin_password_hash:
        return login_page("No password is set. Run: uv run python -m app.auth, then restart the app.", 503)
    address = request.client.host if request.client else ""
    if not limiter.allow(address):
        return login_page("Too many wrong passwords. Try again in 15 minutes.", 429)
    if not password_ok(password, settings.admin_password_hash):
        return login_page("Wrong password.", 401)
    limiter.reset(address)
    request.session.clear()
    request.session["admin"] = True
    return RedirectResponse("/", status_code=303)


@router.post("/logout")
def log_out(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


def set_password() -> None:
    """Ask for a password and save its hash in .env. The new secret also logs out every browser."""
    env_file = Path(".env")
    if not env_file.exists():
        raise SystemExit("No .env here. Run this from the platform folder.")
    password = getpass.getpass(f"New password (at least {MIN_PASSWORD_LENGTH} characters): ")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise SystemExit("Too short. Nothing was changed.")
    if getpass.getpass("Same password again: ") != password:
        raise SystemExit("They don't match. Nothing was changed.")
    set_key(env_file, "ADMIN_PASSWORD_HASH", hash_password(password), quote_mode="never")
    set_key(env_file, "SESSION_SECRET", secrets.token_urlsafe(32), quote_mode="never")
    print("Saved in .env. Restart the app to use it.")


if __name__ == "__main__":
    set_password()
