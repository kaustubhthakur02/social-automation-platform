"""What each client's feedback taught us: what the AI gets of it, and the admin page to change it."""

from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.businesses import CurrentBusiness
from app.checker import LIMITS, MEASURED, split_caption, tighten
from app.database import get_db
from app.models import (
    Approval,
    AssetKind,
    Business,
    Decision,
    FeedbackRule,
    LessonCategory,
    Measure,
    Post,
)
from app.prompts import Memory
from app.templating import templates

router = APIRouter(prefix="/clients", include_in_schema=False, default_response_class=HTMLResponse)
Db = Annotated[Session, Depends(get_db)]

MAX_LESSONS = 30  # with a longer list, the AI follows each lesson less well
MAX_EXAMPLES = 3
MAX_TEXT = 300


def lessons_of(db: Session, business_id: int) -> list[FeedbackRule]:
    """The newest first, because the newest feedback wins."""
    query = select(FeedbackRule).where(FeedbackRule.business_id == business_id, FeedbackRule.active)
    return list(db.scalars(query.order_by(FeedbackRule.id.desc())))


def limit_text(measure: Measure, max_words: int) -> str:
    return f"{measure.label}: at most {max_words} words"


def lowest_and_highest(measure: Measure) -> tuple[int, int]:
    """The word limits that make a difference."""
    name, lowest = MEASURED[measure]
    normal = [getattr(limits, name) for limits in LIMITS.values()]
    return lowest, max(n if isinstance(n, int) else n[1] for n in normal) - 1


def add_lesson(
    db: Session, business_id: int, category: LessonCategory, text: str, measure: Measure | None = None,
    max_words: int | None = None, approval_id: int | None = None,
) -> None:  # fmt: skip
    """The caller commits. A new word limit takes the place of the old one for the same text."""
    if measure:
        category, text = LessonCategory.TEXT, limit_text(measure, max_words)
        for old in lessons_of(db, business_id):
            if old.measure == measure:
                old.active = False
    db.add(
        FeedbackRule(
            business_id=business_id, approval_id=approval_id, category=category, text=text, measure=measure,
            max_words=max_words,
        )
    )
    db.flush()


def examples_of(db: Session, business_id: int, post_type: str, word_limits: dict[str, int]) -> list[str]:
    """The latest posts approved at the first try, except those longer than the client wants by now."""
    query = (
        select(Post)
        .join(Post.approvals)
        .where(
            Post.business_id == business_id,
            Post.type == post_type,
            Approval.round == 1,
            Approval.decision == Decision.APPROVED,
        )
        .order_by(Approval.decided_at.desc())
        .limit(MAX_EXAMPLES * 4)
    )
    limits = tighten(LIMITS[post_type], word_limits)
    examples = []
    for post in db.scalars(query):
        first = [asset for asset in post.assets if asset.version == 1]
        slides = [a.text.split("\n", 1) for a in first if a.kind == AssetKind.SLIDE_TEXT]
        captions = [split_caption(a.text)[0] for a in first if a.kind == AssetKind.INSTAGRAM_CAPTION]
        if not slides or not captions:  # finished images were uploaded, so the AI can't read them
            continue
        fits = all(
            len(headline.split()) <= limits.headline_words and len(body.split()) <= limits.body_words
            for headline, body in slides
        )
        if fits and len(captions[0].split()) <= limits.instagram_words[1]:
            lines = [f"Slide {n}: {headline} | {body}" for n, (headline, body) in enumerate(slides, start=1)]
            examples.append("\n".join([*lines, f"Instagram caption: {captions[0]}"]))
    return examples[:MAX_EXAMPLES]


def memory_of(db: Session, business_id: int, post_type: str) -> Memory:
    """Only from this business. Photo and design lessons are for people: the AI writes only text."""
    lessons = lessons_of(db, business_id)
    word_limits: dict[str, int] = {}
    for lesson in lessons:
        if lesson.measure:
            word_limits.setdefault(lesson.measure.value, lesson.max_words)
    texts = [lesson.text for lesson in lessons if lesson.category == LessonCategory.TEXT and not lesson.measure]
    return Memory(texts[:MAX_LESSONS], word_limits, examples_of(db, business_id, post_type, word_limits))


def show(request: Request, db: Session, business: Business, message: str = "", status_code: int = 200, typed: str = ""):
    lessons = lessons_of(db, business.id)
    context = {
        "business": business,
        "for_ai": [lesson for lesson in lessons if lesson.category == LessonCategory.TEXT],
        "for_people": [lesson for lesson in lessons if lesson.category != LessonCategory.TEXT],
        "max_lessons": MAX_LESSONS,
        "max_text": MAX_TEXT,
        "message": message,
        "typed": typed,
    }
    return templates.TemplateResponse(request, "client_lessons.html", context, status_code=status_code)


def usable(text: str) -> str:
    """One line. Empty if it can't be saved."""
    text = " ".join(text.split())
    return text if len(text) <= MAX_TEXT else ""


@router.get("/{business_id}/lessons")
def lessons_page(request: Request, business: CurrentBusiness, db: Db):
    return show(request, db, business)


@router.post("/{business_id}/lessons")
def new_lesson(request: Request, business: CurrentBusiness, db: Db, text: Annotated[str, Form()] = ""):
    if not usable(text):
        return show(request, db, business, f"Nothing was saved. Write a lesson of at most {MAX_TEXT} characters.", 422, text)
    add_lesson(db, business.id, LessonCategory.TEXT, usable(text))
    db.commit()
    return RedirectResponse(f"/clients/{business.id}/lessons", status_code=303)


@router.post("/{business_id}/lessons/{lesson_id}")
def update_lesson(
    lesson_id: int,
    request: Request,
    business: CurrentBusiness,
    db: Db,
    text: Annotated[str, Form()] = "",
    max_words: Annotated[str, Form()] = "",
    delete: Annotated[str, Form()] = "",
):
    lesson = db.scalar(
        select(FeedbackRule).where(FeedbackRule.id == lesson_id, FeedbackRule.business_id == business.id)
    )
    if lesson is None:
        raise HTTPException(status_code=404, detail="Lesson not found")
    if delete:
        db.delete(lesson)
    elif lesson.measure:
        lowest, highest = lowest_and_highest(lesson.measure)
        words = int(max_words) if max_words.isascii() and max_words.isdigit() and len(max_words) < 5 else 0
        if not lowest <= words <= highest:
            message = f"Nothing was saved. This limit must be {lowest} to {highest} words. Delete it to use the normal length."
            return show(request, db, business, message, 422)
        lesson.max_words, lesson.text = words, limit_text(lesson.measure, words)
    elif usable(text):
        lesson.text = usable(text)
    else:
        return show(request, db, business, f"Nothing was saved. A lesson has 1 to {MAX_TEXT} characters.", 422)
    db.commit()
    return RedirectResponse(f"/clients/{business.id}/lessons", status_code=303)
