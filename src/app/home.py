"""The first page after you log in: what needs you, the coming week, and how each client is doing."""

from datetime import UTC, datetime, timedelta
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app import results
from app.approvals import local_time
from app.clients import setup_of
from app.dashboard import HOME
from app.database import get_db
from app.insights import total
from app.models import Post, PostStatus
from app.posts import all_businesses, post_rows, stages
from app.templating import templates

router = APIRouter(include_in_schema=False, default_response_class=HTMLResponse)

SHOWN = 5
DAYS = 7


@router.get("/")
def home(request: Request, db: Annotated[Session, Depends(get_db)]):
    now = datetime.now(ZoneInfo(HOME))
    todo = [row for row in reversed(post_rows(db)) if row["needed"]]
    coming = list(
        db.scalars(
            select(Post)
            .where(Post.scheduled_at > datetime.now(UTC), Post.status != PostStatus.SKIPPED)
            .options(joinedload(Post.business))
            .order_by(Post.scheduled_at, Post.id)
        )
    )
    week = {(now + timedelta(days=n)).date(): [] for n in range(DAYS)}
    for post in coming:
        when = local_time(post)
        if when.date() in week:
            week[when.date()].append({"post": post, "when": when})

    clients, found = [], []
    for business in all_businesses(db):
        theirs = [post for post in coming if post.business_id == business.id]
        clients.append({
            "business": business,
            "next": local_time(theirs[0]) if theirs else None,
            "planned": len(theirs),
            "missing": [step for step in setup_of(business) if not step.done],
        })  # fmt: skip
        found += results.results_of(db, business, timedelta(days=30))
    context = {
        "now": now,
        "todo": todo,
        "shown": SHOWN,
        "week": week,
        "stages": stages(db),
        "next": {"post": coming[0], "when": local_time(coming[0])} if coming else None,
        "clients": clients,
        "published": len(found),
        "reach": total(r.reach for r in found),
        "interactions": total(r.interactions for r in found),
    }
    return templates.TemplateResponse(request, "home.html", context)
