"""Reads a client's comment with the AI: what must change in this post, and what to remember for the next ones."""

import logging
import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai import Answer, ask
from app.drafts import TEXT_KINDS, check_ai_limit, step_saver
from app.lessons import MAX_TEXT, add_lesson, lessons_of, lowest_and_highest, usable
from app.models import (
    Approval,
    AssetKind,
    Decision,
    FeedbackRule,
    LessonCategory,
    Measure,
    Post,
    PostType,
)
from app.prompts import PROMPTS
from app.writer import Step, ms_since

log = logging.getLogger("feedback")

UNCLEAR = "The AI couldn't tell what to change. Read the comment and change the post by hand."


class Lesson(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: Literal["text", "photo", "design"]
    rule: str
    measure: Literal["none", "slide_headline", "slide_text", "instagram_caption", "facebook_caption"]
    max_words: int
    replaces: list[int]


class Reading(BaseModel):
    """The shape of the AI's answer. OpenAI's strict mode needs every field required and no extras."""

    model_config = ConfigDict(extra="forbid")

    change_slides: list[int] = Field(description="Slide numbers whose words must change")
    change_captions: bool
    change_photos: list[int] = Field(description="Slide numbers that need another photo")
    for_person: str
    lessons: list[Lesson]


def request_text(
    topic: str, approved: bool, comment: str, slides: list[str], captions: dict[str, str], lessons: dict[int, str],
    reel: bool = False,
) -> str:  # fmt: skip
    """Has the word counts, because the AI can't count well."""

    def words(text: str) -> str:
        return f"{len(text.split())} words"

    lines = [f"Topic: {topic}", "", "This post is a Reel, a short video. Its scenes, called slides here:" if reel else "The slides:"]
    for number, slide in enumerate(slides, start=1):
        headline, _, body = slide.partition("\n")
        lines.append(f"{number}. Headline ({words(headline)}): {headline}\n   Text ({words(body)}): {body}")
    if not slides:
        lines.append("(finished images, their text isn't known)")
    lines += [f"\n{name} ({words(text)}):\n{text}" for name, text in captions.items()]
    lines += ["\nCurrent lessons:", *(f"{id}: {text}" for id, text in lessons.items())]
    if not lessons:
        lines.append("(none)")
    lines += [f"\nThe client {'approved' if approved else 'did not approve'} this post and said:", comment]
    return "\n".join(lines)


def read_comment(request: str) -> tuple[Reading | None, Answer]:
    """No reading if the AI refused or gave a broken answer. Raises AiError if it can't be reached."""
    answer = ask((PROMPTS / "feedback.txt").read_text(encoding="utf-8").strip(), request, Reading)
    if answer.refused:
        return None, answer
    try:
        return Reading.model_validate_json(answer.text), answer
    except ValidationError:
        return None, answer


def changes_from(reading: Reading | None, approved: bool, count: int) -> dict:
    """What to do with this post, with only numbers of slides that exist."""

    def existing(numbers: list[int]) -> list[int]:
        return sorted({n for n in numbers if 1 <= n <= count})

    if reading is None:
        return {"slides": [], "captions": False, "photos": [], "for_person": "" if approved else UNCLEAR}
    changes = {
        "slides": [] if approved else existing(reading.change_slides),
        "captions": not approved and reading.change_captions,
        "photos": [] if approved else existing(reading.change_photos),
        "for_person": " ".join(reading.for_person.split())[:500],
    }
    if not approved and not any(changes.values()):
        changes["for_person"] = UNCLEAR
    return changes


def save_lessons(db: Session, approval: Approval, lessons: list[Lesson]) -> None:
    business_id = approval.post.business_id
    known = {lesson.id: lesson for lesson in lessons_of(db, business_id)}  # only this client's can be replaced
    for lesson in lessons:
        rule = usable(lesson.rule)
        measure = None if lesson.measure == "none" else Measure(lesson.measure)
        if not measure and not rule:
            log.warning("A lesson was left out: it is empty or longer than %s characters", MAX_TEXT)
            continue
        for id in lesson.replaces:
            if id in known:
                known[id].active = False
        words = None
        if measure:
            lowest, highest = lowest_and_highest(measure)
            if lesson.max_words > highest:  # the normal length, so there is nothing to limit
                continue
            words = max(lesson.max_words, lowest)
        add_lesson(db, business_id, LessonCategory(lesson.category), rule, measure, words, approval.id)


def unread(db: Session) -> list[int]:
    """Answers with a comment that nobody has read yet, the oldest first."""
    query = select(Approval.id).where(Approval.decision.is_not(None), Approval.reason != "", Approval.changes.is_(None))
    return list(db.scalars(query.order_by(Approval.decided_at, Approval.id)))


def read_answer(db: Session, approval_id: int) -> None:
    """Paid once: the result is saved on the answer, also when the AI's reply can't be used.

    Raises AiError or DraftError when it can't be read now. Then nothing was paid, and it is tried again later.
    """
    approval = db.get(Approval, approval_id)
    if approval is None or approval.decision is None or approval.changes is not None:
        return
    post: Post = approval.post
    check_ai_limit(db, post.business)

    version = [asset for asset in post.assets if asset.version == approval.round]
    slides = [a.text for a in version if a.kind == AssetKind.SLIDE_TEXT]
    count = len(slides) or sum(a.kind == AssetKind.SLIDE for a in version)
    captions = {
        a.kind.value.replace("_", " ").capitalize(): a.text
        for a in version
        if a.kind in TEXT_KINDS and a.kind != AssetKind.SLIDE_TEXT
    }
    lessons = {lesson.id: lesson.text for lesson in lessons_of(db, post.business_id)}
    approved = approval.decision == Decision.APPROVED
    request = request_text(post.topic, approved, approval.reason, slides, captions, lessons, post.type == PostType.REEL)
    save_step = step_saver(db, post.business_id, post.id)
    db.commit()  # don't keep a database connection busy while the AI is thinking

    start = time.monotonic()
    reading, answer = read_comment(request)
    error = None if reading else "The answer was refused, cut off or not in the required format."
    save_step(Step("read_comment", 1, request, answer.text, ms_since(start), "", answer.usage, error))

    db.refresh(approval, with_for_update=True)
    approval.changes = changes_from(reading, approved, count)
    if reading:
        save_lessons(db, approval, reading.lessons)
    db.commit()


def lessons_from(db: Session, post: Post) -> dict[int, list[FeedbackRule]]:
    """The lessons each answer gave, by round, for the post page."""
    rounds = {approval.id: approval.round for approval in post.approvals}
    found: dict[int, list[FeedbackRule]] = {}
    for lesson in db.scalars(select(FeedbackRule).where(FeedbackRule.approval_id.in_(rounds)).order_by(FeedbackRule.id)):
        found.setdefault(rounds[lesson.approval_id], []).append(lesson)
    return found
