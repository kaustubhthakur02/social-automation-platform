"""Each client's own login: the admin page that makes it, and the check of who is logged in.

We make the password, so it is always a strong one. Only its hash is saved: it is shown once.
"""

import re
import secrets
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import fingerprint, hash_password
from app.businesses import CurrentBusiness
from app.config import settings
from app.database import get_db
from app.models import Business
from app.templating import templates

router = APIRouter(prefix="/clients", include_in_schema=False, default_response_class=HTMLResponse)
Db = Annotated[Session, Depends(get_db)]

NAME = re.compile(r"[a-z0-9][a-z0-9._@+-]{2,99}")
LETTERS = "abcdefghjkmnpqrstuvwxyz23456789"  # without the ones that look alike


def new_password() -> str:
    return "-".join("".join(secrets.choice(LETTERS) for _ in range(4)) for _ in range(4))


def logged_in_client(request: Request, db: Db) -> Business:
    """The only way the /my pages learn which client to show. It never comes from the address."""
    business = db.get(Business, request.session.get("client") or 0)
    if business is None or not business.login_hash or request.session.get("key") != fingerprint(business.login_hash):
        request.session.pop("client", None)  # the login was removed, or has a new password
        request.session.pop("key", None)
        raise HTTPException(303, headers={"Location": "/posts" if request.session.get("admin") else "/login"})
    return business


Client = Annotated[Business, Depends(logged_in_client)]


def show(request: Request, business: Business, message: str = "", status_code: int = 200, **extra):
    context = {
        "business": business, "message": message, "name": business.login_name or "", "password": "",
        "address": f"{settings.public_url.rstrip('/')}/login", **extra,
    }  # fmt: skip
    headers = {"Cache-Control": "no-store"}  # the page can show a password
    return templates.TemplateResponse(request, "client_login.html", context, status_code=status_code, headers=headers)


@router.get("/{business_id}/login")
def login_settings(request: Request, business: CurrentBusiness):
    return show(request, business)


@router.post("/{business_id}/login")
def make_login(request: Request, business: CurrentBusiness, db: Db, name: Annotated[str, Form()] = ""):
    """Also for a forgotten password: the old one stops working, and every browser that used it is logged out."""
    name = name.strip().lower()
    if not NAME.fullmatch(name):
        message = "Nothing was saved. Use 3 to 100 letters and numbers, or an email address."
        return show(request, business, message, 422, name=name)
    password = new_password()
    business.login_name, business.login_hash = name, hash_password(password)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return show(request, business, "Nothing was saved. Another client already has this login name.", 422, name=name)
    return show(request, business, password=password)


@router.post("/{business_id}/login/remove")
def remove_login(business: CurrentBusiness, db: Db):
    business.login_name = business.login_hash = None
    db.commit()
    return RedirectResponse(f"/clients/{business.id}/login", status_code=303)
