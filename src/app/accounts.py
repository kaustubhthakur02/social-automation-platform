"""Admin page that connects a client to the Instagram and Facebook accounts where their posts are published."""

from dataclasses import dataclass
from typing import Annotated

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import buffer
from app.approvals import local_time
from app.businesses import CurrentBusiness
from app.config import settings
from app.database import get_db
from app.models import Business, Platform, Post, Provider, SocialAccount
from app.publisher import PublishError
from app.publishing import BY_HAND
from app.templating import templates

router = APIRouter(prefix="/clients", include_in_schema=False, default_response_class=HTMLResponse)
Db = Annotated[Session, Depends(get_db)]


@dataclass
class Choice:
    provider: Provider
    platform: Platform
    external_id: str
    name: str
    problem: str | None = None

    @property
    def value(self) -> str:
        return f"{self.provider}:{self.external_id}"


def available() -> tuple[list[Choice], str]:
    """The accounts we can publish to, and why Buffer's are missing, if they are."""
    choices, problem = [], ""
    if settings.buffer_api_key:
        try:
            choices = [Choice(Provider.BUFFER, c.platform, c.id, c.name, c.problem) for c in buffer.channels()]
        except PublishError as error:
            problem = str(error)
    if settings.ig_user_id and settings.ig_access_token:
        choices.append(Choice(Provider.META, Platform.INSTAGRAM, settings.ig_user_id, "KriyoLabs"))
    if settings.fb_page_id and settings.fb_page_access_token:
        choices.append(Choice(Provider.META, Platform.FACEBOOK, settings.fb_page_id, "KriyoLabs"))
    return choices, problem


def show(request: Request, db: Session, business: Business, message: str = "", status_code: int = 200):
    choices, problem = available()
    saved = {
        a.platform: Choice(a.provider, a.platform, a.external_id, a.name) for a in business.accounts
    }
    # A connected account stays in the list when Buffer can't be reached, so saving doesn't disconnect it
    known = {(c.platform, c.value) for c in choices}
    choices += [c for c in saved.values() if (c.platform, c.value) not in known]
    posts = db.scalars(
        select(Post).where(Post.business_id == business.id, Post.status.in_(BY_HAND)).order_by(Post.scheduled_at)
    )
    context = {
        "business": business,
        "platforms": [(p, [c for c in choices if c.platform == p], saved[p].value if p in saved else "") for p in Platform],
        "has_buffer": bool(settings.buffer_api_key),
        "message": message or problem,
        "waiting": [(post, local_time(post)) for post in posts],
    }
    return templates.TemplateResponse(request, "client_accounts.html", context, status_code=status_code)


@router.get("/{business_id}/accounts")
def accounts_page(request: Request, business: CurrentBusiness, db: Db):
    return show(request, db, business)


@router.post("/{business_id}/accounts")
def update_accounts(
    request: Request,
    business: CurrentBusiness,
    db: Db,
    instagram: Annotated[str, Form()] = "",
    facebook: Annotated[str, Form()] = "",
):
    chosen = {Platform.INSTAGRAM: instagram, Platform.FACEBOOK: facebook}
    saved = {account.platform: account for account in business.accounts}
    unchanged = {p: p in saved and f"{saved[p].provider}:{saved[p].external_id}" == value for p, value in chosen.items()}
    changes = {p: value for p, value in chosen.items() if not unchanged[p]}
    choices = available()[0] if any(changes.values()) else []

    for platform, value in changes.items():
        account = saved.get(platform)
        if not value:
            if account:
                db.delete(account)
            continue
        choice = next((c for c in choices if c.platform == platform and c.value == value), None)
        if choice is None:
            db.rollback()
            return show(request, db, business, f"Nothing was saved. Choose the {platform.label} account again.", 422)
        other = db.scalar(
            select(SocialAccount).where(
                SocialAccount.platform == platform,
                SocialAccount.external_id == choice.external_id,
                SocialAccount.business_id != business.id,
            )
        )
        if other:
            message = f"Nothing was saved. {choice.name} on {platform.label} already belongs to {other.business.name}."
            db.rollback()
            return show(request, db, business, message, 422)
        if account is None:
            account = SocialAccount(business_id=business.id, platform=platform)
            db.add(account)
        account.provider, account.external_id, account.name = choice.provider, choice.external_id, choice.name[:200]
    db.commit()
    return RedirectResponse(f"/clients/{business.id}/accounts", status_code=303)
