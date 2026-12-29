"""The calendar and the results: for you about every client, and under /my for a client about themselves.

A client never sees our internal errors, notes or costs.
"""

import calendar
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, selectinload

from app import results
from app.approvals import can_decide, local_time, preview_of
from app.businesses import CurrentBusiness
from app.database import get_db
from app.insights import total
from app.lessons import lessons_of
from app.logins import Client
from app.models import Business, Post, PostStatus
from app.posts import all_businesses, parse_id
from app.templating import templates

router = APIRouter(include_in_schema=False, default_response_class=HTMLResponse)
Db = Annotated[Session, Depends(get_db)]

PERIODS = {30: "30 days", 90: "3 months", 365: "1 year"}
MEASURES = {"reach": "People reached", "interactions": "Likes, comments, shares and saves"}
SHOWN_NEXT = 5
SHOWN_LATEST = 4
HOME = "Asia/Kolkata"  # only decides which day is "today" when all clients are shown
# The pages can hold approve links
HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex"}


def page(request: Request, name: str, context: dict):
    return templates.TemplateResponse(request, name, context, headers=HEADERS)


def label_of(post: Post) -> str:
    """The status in the client's words."""
    match post.status:
        case PostStatus.PUBLISHED if post.scheduled_at > datetime.now(UTC) and not post.publications:
            return "Scheduled"  # by hand, in Buffer
        case PostStatus.PUBLISHED | PostStatus.TRACKED:
            return "Published"
        case PostStatus.AWAITING_APPROVAL:
            return "Waiting for approval"
        case PostStatus.DISAPPROVED:
            return "Being changed"
        case PostStatus.APPROVED | PostStatus.READY | PostStatus.PUBLISHING | PostStatus.PUBLISH_FAILED:
            return "Approved"
        case PostStatus.SKIPPED:
            return "Not published"
    return "Planned"


def client_link(post: Post) -> str | None:
    """The page where the client approves this post, or sees what they answered."""
    return f"/approve/{post.approvals[-1].token}" if post.approvals else None


def seen_image(post: Post) -> str | None:
    """The first image of the version that we asked the client about, never of a newer draft. A Reel has none."""
    return next(iter(preview_of(post, post.approvals[-1].round)["slides"]), None) if post.approvals else None


def month_of(text: str, today: date) -> date:
    try:
        month = datetime.strptime(text, "%Y-%m").date()
    except ValueError:
        return today.replace(day=1)
    return month if 2000 < month.year < 2100 else today.replace(day=1)


def show_calendar(request: Request, db: Session, month: str, address: str, context: dict, business: Business | None):
    """Each post is on its day on that client's own calendar."""
    admin = context["base"] == "admin.html"
    today = datetime.now(ZoneInfo(business.timezone if business else HOME)).date()
    first = month_of(month, today)
    weeks = calendar.Calendar().monthdatescalendar(first.year, first.month)
    start = datetime.combine(weeks[0][0], time(), UTC)
    end = datetime.combine(weeks[-1][-1], time(), UTC) + timedelta(days=1)
    query = (
        select(Post)
        .where(Post.scheduled_at.between(start - timedelta(days=1), end + timedelta(days=1)))
        .options(joinedload(Post.business), selectinload(Post.approvals), selectinload(Post.publications))
        .order_by(Post.scheduled_at, Post.id)
    )
    if business:
        query = query.where(Post.business_id == business.id)
    days: dict[date, list[dict]] = {}
    for post in db.scalars(query):
        when = local_time(post)
        link = f"/posts/{post.id}" if admin else client_link(post)
        days.setdefault(when.date(), []).append({"post": post, "when": when, "label": label_of(post), "link": link})
    context |= {
        "weeks": [[(day, days.get(day, [])) for day in week] for week in weeks],
        "first": first,
        "count": sum(len(posts) for day, posts in days.items() if (day.year, day.month) == (first.year, first.month)),
        "today": today,
        "previous": f"{address}month={first - timedelta(days=1):%Y-%m}",
        "next": f"{address}month={first + timedelta(days=31):%Y-%m}",
        "admin": admin,
    }
    return page(request, "calendar.html", context)


def show_results(request: Request, db: Session, business: Business, base: str, days: str, by: str):
    period = parse_id(days) if parse_id(days) in PERIODS else 90
    found = results.results_of(db, business, timedelta(days=period))
    measure = by if by in MEASURES else results.best_measure(found)
    topics = results.by_topic(found, measure)
    tables = [
        ("Type of post", results.by_type(found, measure)),
        ("Day of the week", results.by_weekday(found, measure)),
        ("Time of day", results.by_part_of_day(found, measure)),
    ]
    context = {
        "base": base,
        "admin": base == "admin.html",
        "business": business,
        "period": period,
        "periods": PERIODS,
        "measure": measure,
        "measures": MEASURES,
        "found": found,
        "reach": total(r.reach for r in found),
        "interactions": total(r.interactions for r in found),
        "topics": topics,
        "tables": [(title, groups) for title, groups in tables if len(groups) > 1],
        "ideas": results.ideas_for(db, business),
        "months": results.learning(db, business),
        "lessons": lessons_of(db, business.id),
    }
    return page(request, "results.html", context)


# For you


@router.get("/calendar")
def all_calendars(request: Request, db: Db, month: str = "", business_id: str = ""):
    selected = db.get(Business, parse_id(business_id) or 0)
    address = f"/calendar?business_id={selected.id}&" if selected else "/calendar?"
    context = {"base": "admin.html", "businesses": all_businesses(db), "selected": selected and selected.id}
    return show_calendar(request, db, month, address, context, selected)


@router.get("/clients/{business_id}/results")
def client_results(request: Request, business: CurrentBusiness, db: Db, days: str = "", by: str = ""):
    return show_results(request, db, business, "admin.html", days, by)


# For the client who is logged in. Client is the only source of the business: never take it from the address


@router.get("/my")
def my_overview(request: Request, business: Client, db: Db):
    now = datetime.now(UTC)
    query = (
        select(Post)
        .where(Post.business_id == business.id, Post.scheduled_at > now, Post.status != PostStatus.SKIPPED)
        .options(joinedload(Post.business), selectinload(Post.approvals), selectinload(Post.publications))
        .order_by(Post.scheduled_at, Post.id)
    )
    rows = [{"post": post, "when": local_time(post), "label": label_of(post), "link": client_link(post)} for post in db.scalars(query)]
    waiting = [row for row in rows if row["post"].approvals and can_decide(row["post"].approvals[-1])]
    for row in waiting:
        row["thumb"] = seen_image(row["post"])
    coming = [row for row in rows if row not in waiting]
    approved = sum(row["label"] in ("Approved", "Scheduled", "Published") for row in coming)
    found = results.results_of(db, business, timedelta(days=30))
    recent = results.results_of(db, business, timedelta(days=90))
    measure = results.best_measure(recent)
    context = {
        "base": "client.html",
        "business": business,
        "waiting": waiting,
        "now": datetime.now(ZoneInfo(business.timezone)),
        "next": coming[:SHOWN_NEXT],
        "approved": approved,
        "making": len(coming) - approved,
        "found": found,
        "latest": [{"result": r, "thumb": seen_image(r.post)} for r in recent[:SHOWN_LATEST]],
        "reach": total(r.reach for r in found),
        "interactions": total(r.interactions for r in found),
        "best": [g for g in results.by_topic(recent, measure) if getattr(g, measure)][:3],
        "measure": measure,
        "measures": MEASURES,
    }
    return page(request, "my_overview.html", context)


@router.get("/my/calendar")
def my_calendar(request: Request, business: Client, db: Db, month: str = ""):
    return show_calendar(request, db, month, "/my/calendar?", {"base": "client.html", "business": business}, business)


@router.get("/my/results")
def my_results(request: Request, business: Client, db: Db, days: str = "", by: str = ""):
    return show_results(request, db, business, "client.html", days, by)
