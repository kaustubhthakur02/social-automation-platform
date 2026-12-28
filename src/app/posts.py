"""Admin pages to plan posts and write them with the AI. The login protects them."""

from datetime import UTC, date, datetime, time
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.approvals import preview_of
from app.database import get_db
from app.drafts import DraftError, can_write, clear_draft, write_draft
from app.models import AssetKind, Business, Post, PostStatus, PostType, UsageRecord
from app.templating import templates

router = APIRouter(prefix="/posts", include_in_schema=False, default_response_class=HTMLResponse)
Db = Annotated[Session, Depends(get_db)]
Field = Annotated[str, Form()]

# Once the system starts making the post, changing its details would no longer match the slides
EDITABLE = {PostStatus.PLANNED, PostStatus.SYNCED, PostStatus.INPUT_ERROR, PostStatus.PREPARE_FAILED}
MAX_LENGTH = {"topic": 300, "drive_folder": 300, "notes": 2000}
LIST_LIMIT = 200


def all_businesses(db: Session) -> list[Business]:
    return list(db.scalars(select(Business).order_by(Business.name, Business.id)))


def local_time(post: Post) -> datetime | None:
    """The posting time on the client's own clock."""
    return post.scheduled_at and post.scheduled_at.astimezone(ZoneInfo(post.business.timezone))


def parse_id(value: str) -> int | None:
    return int(value) if value.isascii() and value.isdigit() and len(value) < 10 else None


def check_form(form: dict[str, str], db: Session) -> tuple[dict, dict[str, str]]:
    """Return the values to save and the errors by field, like a Django form's cleaned_data and errors."""
    values, errors = {}, {}

    business_id = parse_id(form["business_id"])
    business = db.get(Business, business_id) if business_id else None
    if business is None:
        errors["business_id"] = "Choose a client."
    values["business"] = business

    for name, limit in MAX_LENGTH.items():
        # Browsers send line breaks as \r\n
        values[name] = form[name].replace("\r\n", "\n").strip()
        if len(values[name]) > limit:
            errors[name] = f"Use at most {limit} characters."
    if not values["topic"]:
        errors["topic"] = "Enter a topic."
    values["drive_folder"] = values["drive_folder"] or None

    try:
        values["type"] = PostType(form["type"])
    except ValueError:
        errors["type"] = "Choose Carousel or Reel."

    try:
        day, clock = date.fromisoformat(form["day"]), time.fromisoformat(form["clock"])
    except ValueError:
        errors["day"] = "Enter a date and a time."
    else:
        if business:
            when = datetime.combine(day, clock.replace(tzinfo=None), ZoneInfo(business.timezone))
            if when <= datetime.now(UTC):
                errors["day"] = "This date and time has already passed."
            values["scheduled_at"] = when

    values["urgent"] = bool(form["urgent"])
    return values, errors


def show_form(request: Request, db: Session, form: dict, post: Post | None = None, errors: dict | None = None):
    context = {
        "form": form,
        "post": post,
        "errors": errors or {},
        "businesses": all_businesses(db),
        "types": list(PostType),
        "limits": MAX_LENGTH,
    }
    return templates.TemplateResponse(request, "post_form.html", context, status_code=422 if errors else 200)


def form_data(
    business_id: Field = "",
    topic: Field = "",
    type: Field = "",
    day: Field = "",
    clock: Field = "",
    drive_folder: Field = "",
    notes: Field = "",
    urgent: Field = "",
) -> dict[str, str]:
    return dict(locals())


FormData = Annotated[dict[str, str], Depends(form_data)]


def editable_post(db: Session, post_id: int, lock: bool = False) -> Post:
    query = select(Post).where(Post.id == post_id)
    post = db.scalar(query.with_for_update() if lock else query)
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")
    if post.status not in EDITABLE:
        raise HTTPException(status_code=409, detail="This post is already being made, so it can't be edited")
    return post


@router.get("")
def list_posts(request: Request, db: Db, business_id: str = ""):
    selected = parse_id(business_id)
    query = (
        select(Post)
        .options(joinedload(Post.business))
        .order_by(Post.scheduled_at.desc().nulls_first(), Post.id.desc())
        .limit(LIST_LIMIT)
    )
    if selected:
        query = query.where(Post.business_id == selected)
    rows = [
        {"post": post, "when": local_time(post), "editable": post.status in EDITABLE} for post in db.scalars(query)
    ]
    context = {"rows": rows, "businesses": all_businesses(db), "selected": selected, "limit": LIST_LIMIT}
    return templates.TemplateResponse(request, "post_list.html", context)


@router.get("/new")
def new_post(request: Request, db: Db, business_id: str = ""):
    return show_form(request, db, {"business_id": business_id})


@router.post("/new")
def create_post(request: Request, db: Db, form: FormData):
    values, errors = check_form(form, db)
    if errors:
        return show_form(request, db, form, errors=errors)
    post = Post(**values)
    db.add(post)
    db.commit()
    return RedirectResponse(f"/posts?business_id={post.business_id}", status_code=303)


@router.get("/{post_id}/edit")
def edit_post(post_id: int, request: Request, db: Db):
    post = editable_post(db, post_id)
    when = local_time(post)
    form = {
        "business_id": str(post.business_id),
        "topic": post.topic,
        "type": post.type.value if post.type else "",
        "day": when.strftime("%Y-%m-%d") if when else "",
        "clock": when.strftime("%H:%M") if when else "",
        "drive_folder": post.drive_folder or "",
        "notes": post.notes,
        "urgent": post.urgent,
    }
    return show_form(request, db, form, post)


@router.post("/{post_id}/edit")
def update_post(post_id: int, request: Request, db: Db, form: FormData):
    post = editable_post(db, post_id, lock=True)
    values, errors = check_form(form, db)
    if errors:
        return show_form(request, db, form, post, errors)
    if any(getattr(post, name) != values[name] for name in ("business", "topic", "type", "notes")):
        clear_draft(db, post)  # it was written for the old details
    for name, value in values.items():
        setattr(post, name, value)
    # Start again from the beginning: the photos and any old error belong to the old details
    post.status = PostStatus.PLANNED
    post.error = None
    db.commit()
    return RedirectResponse(f"/posts?business_id={post.business_id}", status_code=303)


def show_post(request: Request, db: Session, post_id: int, message: str = "", status_code: int = 200):
    post = db.get(Post, post_id)
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")
    # The version being worked on, or the last one we asked about
    version = max((asset.version for asset in post.assets), default=1)
    texts = [a.text for a in post.assets if a.kind == AssetKind.SLIDE_TEXT and a.version == version]
    context = {
        "post": post,
        "when": local_time(post),
        "message": message,
        "can_write": can_write(post),
        "editable": post.status in EDITABLE,
        "slides": [text.split("\n", 1) for text in texts],
        "captions": preview_of(post, version)["captions"],
        "cost": db.scalar(select(func.sum(UsageRecord.cost_usd)).where(UsageRecord.post_id == post.id)),
    }
    return templates.TemplateResponse(request, "post_detail.html", context, status_code=status_code)


@router.get("/{post_id}")
def view_post(post_id: int, request: Request, db: Db):
    return show_post(request, db, post_id)


@router.post("/{post_id}/write")
def write_post(post_id: int, request: Request, db: Db):
    """Waits for the AI. FastAPI runs this in its own thread, so other pages keep working."""
    try:
        write_draft(db, post_id)
    except DraftError as error:
        db.rollback()
        return show_post(request, db, post_id, str(error), 409)
    return RedirectResponse(f"/posts/{post_id}", status_code=303)
