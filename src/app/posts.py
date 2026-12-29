"""Admin pages to plan posts, write them with the AI, make the slides or Reel and ask for approval. The login protects them."""

from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.approvals import (
    ApprovalError,
    approval_link,
    local_time,
    reminder_due,
    request_approval,
    take_back,
    whatsapp_link,
)
from app.config import settings
from app.content import (
    CHANGEABLE,
    MAX_IMAGES,
    ContentError,
    assets_of,
    clear,
    file_kind,
    files_of,
    make_slides,
    photos_to_draw,
    save_content,
    set_status,
    spread,
)
from app.database import get_db
from app.drafts import DraftError, can_write, refusal, write_draft
from app.drive import DriveError
from app.feedback import lessons_from
from app.images import (
    MAX_UPLOAD_MB,
    ImageError,
    file_order,
    read_upload,
    store,
    store_photo,
)
from app.insights import FIELDS, Numbers
from app.jobs import is_automatic, is_due, is_remake_due, prepare_from
from app.models import (
    MAX_ROUNDS,
    AssetKind,
    Business,
    MediaAsset,
    Platform,
    Post,
    PostStatus,
    PostType,
    PublicationStatus,
    UsageRecord,
)
from app.photos import get_photos
from app.publishing import (
    BY_HAND,
    PublishingError,
    can_resume,
    mark_online,
    mark_posted,
    resume,
    stop,
    try_again,
)
from app.templating import templates
from app.tracking import newest, save_typed

router = APIRouter(prefix="/posts", include_in_schema=False, default_response_class=HTMLResponse)
Db = Annotated[Session, Depends(get_db)]
Field = Annotated[str, Form()]

# While the AI is writing, or once we have asked for approval, the details must stay the same
EDITABLE = CHANGEABLE | {PostStatus.INPUT_ERROR}
MAX_LENGTH = {"topic": 300, "drive_folder": 300, "notes": 2000}
LIST_LIMIT = 200
# Where a post is on its way: the address of the list (/posts?show=check), the words, and the statuses
STAGES = {
    "make": ("To make", {PostStatus.PLANNED, PostStatus.SYNCED, PostStatus.INPUT_ERROR, PostStatus.PREPARING, PostStatus.PREPARE_FAILED}),
    "check": ("To check", {PostStatus.PREPARED, PostStatus.DISAPPROVED}),
    "client": ("With the client", {PostStatus.AWAITING_APPROVAL}),
    "approved": ("Approved", {PostStatus.APPROVED, PostStatus.READY, PostStatus.PUBLISHING, PostStatus.PUBLISH_FAILED}),
    "published": ("Published", {PostStatus.PUBLISHED, PostStatus.TRACKED}),
}
SHOW_SKIPPED = timedelta(days=3)  # in the "Needs you" list, counted from the posting time


def all_businesses(db: Session) -> list[Business]:
    return list(db.scalars(select(Business).order_by(Business.name, Business.id)))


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
        errors["type"] = "Choose a type."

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
        raise HTTPException(status_code=409, detail="This post can't be edited now. If it is waiting for approval, take it back first")
    return post


def needed(post: Post) -> str | None:
    """What a person has to do for this post now, or nothing."""
    late = bool(post.scheduled_at and post.scheduled_at <= datetime.now(UTC))
    match post.status:
        case PostStatus.PREPARED if late:
            return "The posting time has passed. Change it."
        case PostStatus.PREPARED if post.approvals:
            return f"Version {len(post.approvals) + 1} is ready. Check it and send it to the client."
        case PostStatus.PREPARED:
            return "Check it and ask the client."
        case PostStatus.AWAITING_APPROVAL if post.approvals and reminder_due(post.approvals[-1]):
            return "No answer yet. Send a reminder."
        case PostStatus.PREPARE_FAILED | PostStatus.INPUT_ERROR | PostStatus.PUBLISH_FAILED:
            return post.error or "Something went wrong."
        case PostStatus.DISAPPROVED if late:
            return "The client said no, and the posting time has passed. Change it."
        case PostStatus.PLANNED | PostStatus.SYNCED | PostStatus.DISAPPROVED | PostStatus.APPROVED:
            return post.error
        case PostStatus.READY if not late and not post.business.accounts:
            return "Approved. Schedule it in Buffer."
        case PostStatus.SKIPPED if post.scheduled_at and post.scheduled_at > datetime.now(UTC) - SHOW_SKIPPED:
            return f"Skipped. {post.error or ''}"
    return None


def thumb_of(post: Post) -> str | None:
    """The first image of the newest version. A Reel has none."""
    slides = [asset for asset in post.assets if asset.kind == AssetKind.SLIDE]
    return min(slides, key=lambda asset: (-asset.version, asset.position)).file_url if slides else None


def stages(db: Session, business_id: int | None = None) -> list[dict]:
    """How many posts are at each stage. Skipped posts are at none."""
    query = select(Post.status, func.count()).group_by(Post.status)
    if business_id:
        query = query.where(Post.business_id == business_id)
    counts = dict(db.execute(query).tuples().all())
    return [
        {"name": name, "label": label, "count": sum(counts.get(status, 0) for status in statuses)}
        for name, (label, statuses) in STAGES.items()
    ]


def post_rows(db: Session, business_id: int | None = None, stage: str = "") -> list[dict]:
    """The latest posts first, with what a person has to do for each."""
    query = (
        select(Post)
        .options(joinedload(Post.business), selectinload(Post.assets), selectinload(Post.approvals))
        .order_by(Post.scheduled_at.desc().nulls_first(), Post.id.desc())
        .limit(LIST_LIMIT)
    )
    if business_id:
        query = query.where(Post.business_id == business_id)
    if stage in STAGES:
        query = query.where(Post.status.in_(STAGES[stage][1]))
    return [
        {"post": post, "when": local_time(post), "editable": post.status in EDITABLE, "needed": needed(post), "thumb": thumb_of(post)}
        for post in db.scalars(query)
    ]


@router.get("")
def list_posts(request: Request, db: Db, business_id: str = "", show: str = ""):
    selected = parse_id(business_id)
    show = show if show in STAGES else ""
    rows = post_rows(db, selected, show)
    context = {
        "rows": rows,
        "todo": [] if show else [row for row in reversed(rows) if row["needed"]],  # the soonest first
        "businesses": all_businesses(db),
        "selected": selected,
        "limit": LIST_LIMIT,
        "stages": stages(db, selected),
        "show": show,
    }
    return templates.TemplateResponse(request, "post_list.html", context)


@router.get("/new")
def new_post(request: Request, db: Db, business_id: str = "", topic: str = ""):
    return show_form(request, db, {"business_id": business_id, "topic": topic[: MAX_LENGTH["topic"]]})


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
    if post.approvals and values["business"] and values["business"] != post.business:
        errors["business_id"] = "This client has already answered about this post. Add a new post for the other client."
    if errors:
        return show_form(request, db, form, post, errors)
    if any(getattr(post, name) != values[name] for name in ("business", "topic", "type", "notes")):
        clear(db, post, *AssetKind)  # it was made for the old details
        if refusal(post):
            post.approvals[-1].start_over = True  # so was the version the client saw
    if any(getattr(post, name) != values[name] for name in ("business", "drive_folder")):
        db.execute(delete(MediaAsset).where(MediaAsset.post_id == post.id))  # photos of the old folder
    for name, value in values.items():
        setattr(post, name, value)
    set_status(db, post)  # also removes any old error
    db.commit()
    return RedirectResponse(f"/posts?business_id={post.business_id}", status_code=303)


def is_online(post: Post) -> bool:
    if post.scheduled_at is None or post.scheduled_at > datetime.now(UTC):
        return False
    return post.status == PostStatus.PUBLISHED or any(p.status == PublicationStatus.PUBLISHED for p in post.publications)


def numbers_form(db: Session, post: Post) -> list[dict]:
    """For each platform: what we fetched, and what a person typed."""
    saved = newest(db, [post.id])
    problems = {p.platform: p.track_error for p in post.publications}
    return [
        {
            "platform": platform,
            "fetched": saved.get((post.id, platform, False)) or Numbers(),
            "typed": saved.get((post.id, platform, True)) or Numbers(),
            "problem": problems.get(platform),
        }
        for platform in Platform
    ]


def show_post(
    request: Request, db: Session, post_id: int, message: str = "", status_code: int = 200, typed: dict | None = None
):
    """typed: the captions or slides from a form that couldn't be saved, so they aren't lost."""
    post = db.get(Post, post_id)
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")
    last = post.approvals[-1] if post.approvals else None
    asking = last if post.status == PostStatus.AWAITING_APPROVAL else None
    no = refusal(post)
    late = bool(post.scheduled_at and post.scheduled_at <= datetime.now(UTC))

    def content(kind: AssetKind) -> list:
        # Once we have asked, show exactly the version we asked about
        if post.status in EDITABLE or not post.approvals:
            return files_of(post) if kind == file_kind(post) else assets_of(post, kind)
        return [a for a in post.assets if a.kind == kind and a.version == post.approvals[-1].round]

    captions = {
        "instagram": "".join(a.text for a in content(AssetKind.INSTAGRAM_CAPTION)),
        "facebook": "".join(a.text for a in content(AssetKind.FACEBOOK_CAPTION)),
    }
    slides = [a.text.split("\n", 1) for a in content(AssetKind.SLIDE_TEXT)]
    context = {
        "post": post,
        "when": local_time(post),
        "late": late,
        "message": message,
        "can_write": can_write(post),
        "automatic": is_automatic(post),
        "due": is_due(post),
        "made_on": prepare_from(post) if post.scheduled_at else None,
        "editable": post.status in EDITABLE,
        "changeable": post.status in CHANGEABLE and post.type is not None,
        "slides": slides,
        "is_reel": post.type == PostType.REEL,
        "images": [a.file_url for a in content(file_kind(post))],  # or the Reel
        "photos": photos_to_draw(post, len(slides)),
        "captions": captions,
        "max_images": MAX_IMAGES.get(post.type),
        "max_mb": MAX_UPLOAD_MB,
        "answers": [a for a in post.approvals if a.decision],
        "max_rounds": MAX_ROUNDS,
        "lessons": lessons_from(db, post),
        "remaking": bool(no and not post.error and (is_remake_due(post) or (no.changes is None and not late and can_write(post)))),
        "numbers": numbers_form(db, post) if is_online(post) else None,
        "number_fields": FIELDS,
        "approved": post.status in BY_HAND,
        "stopped": can_resume(post),
        "no_answer": post.status == PostStatus.SKIPPED and last is not None and last.decision is None,
        "whatsapp": whatsapp_link(asking) if asking else None,
        "remind": bool(asking and reminder_due(asking)),
        "reminded": bool(asking and asking.reminded_at),
        "link": approval_link(asking) if asking else None,
        "link_is_local": settings.is_local,
        "cost": db.scalar(select(func.sum(UsageRecord.cost_usd)).where(UsageRecord.post_id == post.id)),
    } | (typed or {})
    headers = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}  # the page can show an approve link
    return templates.TemplateResponse(request, "post_detail.html", context, status_code=status_code, headers=headers)


def back_to(post_id: int) -> RedirectResponse:
    return RedirectResponse(f"/posts/{post_id}", status_code=303)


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
    return back_to(post_id)


@router.post("/{post_id}/content")
def update_content(
    post_id: int,
    request: Request,
    db: Db,
    instagram: Field = "",
    facebook: Field = "",
    images: Annotated[list[UploadFile] | None, File()] = None,
):
    # A form without a chosen file still sends one empty file
    files = [file for file in images or [] if file.filename]
    try:
        if len(files) > max(MAX_IMAGES.values()):
            raise ImageError(f"Choose at most {max(MAX_IMAGES.values())} images.")
        urls = store([(file.filename, read_upload(file)) for file in files])
        save_content(db, post_id, instagram, facebook, urls)
    except (ImageError, ContentError) as error:
        db.rollback()
        message = f"Nothing was saved. {error}" + (" Choose the images again." if files else "")
        typed = {"captions": {"instagram": instagram, "facebook": facebook}}
        return show_post(request, db, post_id, message, 422, typed)
    return back_to(post_id)


@router.post("/{post_id}/photos")
def get_drive_photos(post_id: int, request: Request, db: Db):
    try:
        left_out = get_photos(db, post_id)
    except (DriveError, ContentError) as error:
        db.rollback()
        return show_post(request, db, post_id, f"No photos were copied. {error}", 422)
    if left_out:
        return show_post(request, db, post_id, "The photos were copied, but not all: " + " ".join(left_out))
    return back_to(post_id)


def pick_from_drive(db: Session, post_id: int, picked: list[str], everything: bool, count: int) -> dict[int, str]:
    """The Drive photos chosen in the form, by slide number. Only this post's own photos are accepted."""
    urls = list(db.scalars(select(MediaAsset.file_url).where(MediaAsset.post_id == post_id).order_by(MediaAsset.position)))
    if any(url and url not in urls for url in picked):
        raise ContentError("The Drive photos have changed since you opened this page. Choose them again.")
    return (spread(urls, count) if everything else {}) | {n: url for n, url in enumerate(picked, start=1) if url}


async def photos_by_slide(request: Request) -> dict[int, UploadFile]:
    """The files of photo_1, photo_2 and so on. One shared name can't work: FastAPI skips inputs without a file."""
    form = await request.form()  # already read by FastAPI, not read twice
    files = {n: form.get(f"photo_{n}") for n in range(1, max(MAX_IMAGES.values()) + 1)}
    return {n: file for n, file in files.items() if getattr(file, "filename", None)}


@router.post("/{post_id}/slides")
def update_slides(
    post_id: int,
    request: Request,
    db: Db,
    single: Annotated[dict[int, UploadFile], Depends(photos_by_slide)],
    headline: Annotated[list[str] | None, Form()] = None,
    body: Annotated[list[str] | None, Form()] = None,
    no_photo: Annotated[list[int] | None, Form()] = None,
    photos: Annotated[list[UploadFile] | None, File()] = None,
    drive_photo: Annotated[list[str] | None, Form()] = None,
    drive_all: Field = "",
):
    """photos are for all slides, in file name order. photo_2 is only for slide 2.

    drive_photo has one Drive photo for each slide, or nothing. An uploaded photo wins over one from Drive.
    """
    texts = list(zip(headline or [], body or [], strict=False))
    many = sorted((file for file in photos or [] if file.filename), key=lambda file: file_order(file.filename))
    try:
        if len(many) > len(texts):
            raise ImageError(f"Choose at most {len(texts)} photos, one for each slide.")
        from_drive = pick_from_drive(db, post_id, drive_photo or [], bool(drive_all), len(texts))
        # One at a time: phone photos are large in memory
        urls = [store_photo(file.filename, read_upload(file)) for file in many]
        chosen = from_drive | spread(urls, len(texts))
        chosen |= {n: store_photo(file.filename, read_upload(file)) for n, file in single.items()}
        make_slides(db, post_id, texts, chosen, set(no_photo or []))
    except (ImageError, ContentError) as error:
        db.rollback()
        message = f"Nothing was saved. {error}" + (" Choose the photos again." if many or single else "")
        return show_post(request, db, post_id, message, 422, {"slides": texts} if texts else None)
    return back_to(post_id)


@router.post("/{post_id}/ask")
def ask_for_approval(post_id: int, request: Request, db: Db):
    try:
        request_approval(db, post_id)
    except ApprovalError as error:
        db.rollback()
        return show_post(request, db, post_id, f"{error}.", 409)
    return back_to(post_id)


@router.post("/{post_id}/take-back")
def take_back_post(post_id: int, request: Request, db: Db):
    try:
        take_back(db, post_id)
    except ApprovalError as error:
        db.rollback()
        return show_post(request, db, post_id, f"{error}.", 409)
    return back_to(post_id)


@router.post("/{post_id}/remind")
def remind(post_id: int, request: Request, db: Db):
    """Opens WhatsApp with the reminder, and notes that it was sent, so it is asked for only once."""
    post = db.scalar(select(Post).where(Post.id == post_id).with_for_update())
    if post is None or post.status != PostStatus.AWAITING_APPROVAL or not post.approvals:
        db.rollback()
        return show_post(request, db, post_id, "This post isn't waiting for an answer any more.", 409)
    approval = post.approvals[-1]
    approval.reminded_at = datetime.now(UTC)
    link = whatsapp_link(approval, reminder=True)
    db.commit()
    return RedirectResponse(link, status_code=303, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


def publishing_action(request: Request, db: Session, post_id: int, action, *details):
    try:
        action(db, post_id, *details)
    except PublishingError as error:
        db.rollback()
        return show_post(request, db, post_id, str(error), 409)
    return back_to(post_id)


@router.post("/{post_id}/posted")
def post_was_posted_by_hand(post_id: int, request: Request, db: Db):
    return publishing_action(request, db, post_id, mark_posted)


@router.post("/{post_id}/stop")
def stop_post(post_id: int, request: Request, db: Db):
    return publishing_action(request, db, post_id, stop)


@router.post("/{post_id}/resume")
def resume_post(post_id: int, request: Request, db: Db):
    return publishing_action(request, db, post_id, resume)


@router.post("/{post_id}/publications/{publication_id}/try-again")
def publish_again(post_id: int, publication_id: int, request: Request, db: Db):
    """The worker publishes, not this page, so two clicks can't post twice."""
    return publishing_action(request, db, post_id, try_again, publication_id)


@router.post("/{post_id}/publications/{publication_id}/online")
def publication_is_online(post_id: int, publication_id: int, request: Request, db: Db, link: Field = ""):
    return publishing_action(request, db, post_id, mark_online, publication_id, link)


async def typed_numbers(request: Request) -> dict[str, str]:
    form = await request.form()
    names = [f"{platform}_{field}" for platform in Platform for field in FIELDS]
    return {name: value.strip() for name in names if isinstance(value := form.get(name), str) and value.strip()}


@router.post("/{post_id}/numbers")
def update_numbers(post_id: int, request: Request, db: Db, typed: Annotated[dict[str, str], Depends(typed_numbers)]):
    """For the numbers that we can't fetch, copied by a person from Instagram or Facebook."""
    post = db.scalar(select(Post).where(Post.id == post_id).with_for_update())
    if post is None or not is_online(post):
        db.rollback()
        return show_post(request, db, post_id, "This post isn't online yet, so it has no numbers.", 409)
    numbers = {name: parse_id(value.replace(",", "")) for name, value in typed.items()}
    if None in numbers.values():
        db.rollback()
        return show_post(request, db, post_id, "Nothing was saved. Use whole numbers, such as 1250.", 422)
    for platform in Platform:
        save_typed(db, post, platform, Numbers(**{field: numbers.get(f"{platform}_{field}") for field in FIELDS}))
    db.commit()
    return back_to(post_id)
