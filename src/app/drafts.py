"""Writes the text of a planned post with the AI and saves it: slide texts, captions, steps and cost."""

import json
import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.ai import PROVIDER, AiError
from app.checker import LIMITS, PostText, Rules, full_caption, split_caption
from app.content import clear, set_status, working_version
from app.lessons import memory_of
from app.models import (
    Approval,
    AssetKind,
    Business,
    Decision,
    GeneratedAsset,
    Post,
    PostStatus,
    RunStep,
    UsageRecord,
)
from app.prompts import Brand, PackError, Remake
from app.writer import Context, Step, write_post_text

log = logging.getLogger("drafts")

WRITABLE = {PostStatus.PLANNED, PostStatus.SYNCED, PostStatus.PREPARE_FAILED, PostStatus.DISAPPROVED}
TEXT_KINDS = (AssetKind.SLIDE_TEXT, AssetKind.INSTAGRAM_CAPTION, AssetKind.FACEBOOK_CAPTION)
# Longer than the slowest possible run, so a post still "preparing" after this was cut off by a restart
STUCK_AFTER = timedelta(minutes=15)
SUMMARY_LENGTH = 8000


class DraftError(Exception):
    """Writing can't start. The message is shown to the admin."""


def is_stuck(post: Post) -> bool:
    return post.status == PostStatus.PREPARING and post.updated_at < datetime.now(UTC) - STUCK_AFTER


def can_write(post: Post) -> bool:
    return post.type in LIMITS and (post.status in WRITABLE or is_stuck(post))


def spent_this_month(db: Session, business: Business) -> Decimal:
    """AI cost since the 1st, on the business's own calendar."""
    now = datetime.now(ZoneInfo(business.timezone))
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    total = db.scalar(
        select(func.sum(UsageRecord.cost_usd)).where(
            UsageRecord.business_id == business.id, UsageRecord.created_at >= start
        )
    )
    return total or Decimal(0)


def check_ai_limit(db: Session, business: Business) -> None:
    limit = business.monthly_ai_limit_usd
    if limit is not None and spent_this_month(db, business) >= limit:
        raise DraftError(f"{business.name} has reached its AI limit of ${limit} for this month.")


def brand_of(business: Business) -> Brand:
    profile = business.brand_profile
    return Brand(
        name=business.name,
        industry=business.industry,
        facts=profile.facts,
        services=profile.services,
        tone=profile.tone,
        language=profile.language,
        closing_line=profile.closing_line,
        hashtags=profile.hashtags,
        banned_claims=profile.banned_claims,
        style_guide=profile.style_guide,
        extra_instructions=profile.extra_instructions,
    )


def refusal(post: Post) -> Approval | None:
    """The client's last answer, if it was no: the next version has to solve it."""
    last = post.approvals[-1] if post.approvals else None
    return last if last and last.decision == Decision.DISAPPROVED else None


def texts_of(post: Post, version: int) -> dict[tuple[AssetKind, int], str]:
    return {(a.kind, a.position): a.text for a in post.assets if a.version == version and a.kind in TEXT_KINDS}


def as_json(texts: dict[tuple[AssetKind, int], str]) -> str:
    """A saved version, in the shape the AI answers in."""
    slides = [text.split("\n", 1) for (kind, _), text in sorted(texts.items()) if kind == AssetKind.SLIDE_TEXT]
    instagram, hashtags = split_caption(texts.get((AssetKind.INSTAGRAM_CAPTION, 1), ""))
    facebook, _ = split_caption(texts.get((AssetKind.FACEBOOK_CAPTION, 1), ""))
    version = {
        "slides": [{"headline": headline, "body": body} for headline, body in slides],
        "instagram_caption": instagram,
        "facebook_caption": facebook,
        "hashtags": hashtags,
    }
    return json.dumps(version, indent=1, ensure_ascii=False)


def remake_of(post: Post) -> Remake | None:
    no = refusal(post)
    if no is None:
        return None
    earlier = [a.reason for a in post.approvals[:-1] if a.reason]
    if no.start_over:
        return Remake(no.reason, earlier=earlier)
    changes = no.changes or {}
    parts = [f"slide {n}" for n in changes.get("slides", [])] + ["the captions"] * changes.get("captions", False)
    return Remake(no.reason, as_json(texts_of(post, no.round)), ", ".join(parts), earlier)


def kept_texts(post: Post, slides: int) -> dict[tuple[AssetKind, int], str]:
    """The texts the client didn't complain about. They stay as they were, whatever the AI answers."""
    no = refusal(post)
    if no is None or no.start_over or not no.changes or not (no.changes["slides"] or no.changes["captions"]):
        return {}
    old = texts_of(post, no.round)
    if sum(kind == AssetKind.SLIDE_TEXT for kind, _ in old) != slides:
        return {}
    return {
        (kind, position): text
        for (kind, position), text in old.items()
        if (position not in no.changes["slides"] if kind == AssetKind.SLIDE_TEXT else not no.changes["captions"])
    }


def save_draft(db: Session, post: Post, post_text: PostText, rules: Rules) -> None:
    kept = kept_texts(post, len(post_text.slides))
    clear(db, post, *TEXT_KINDS)
    version = working_version(post)
    # Slides or a Reel made from the old text are wrong now. Uploaded images and the photos stay
    db.execute(
        delete(GeneratedAsset).where(
            GeneratedAsset.post_id == post.id, GeneratedAsset.version == version, GeneratedAsset.drawn
        )
    )
    texts = [
        (AssetKind.SLIDE_TEXT, position, f"{slide.headline}\n{slide.body}")
        for position, slide in enumerate(post_text.slides, start=1)
    ]
    texts += [
        (AssetKind.INSTAGRAM_CAPTION, 1, full_caption(post_text.instagram_caption, post_text, rules)),
        (AssetKind.FACEBOOK_CAPTION, 1, full_caption(post_text.facebook_caption, post_text, rules)),
    ]
    db.add_all(
        GeneratedAsset(post_id=post.id, version=version, kind=kind, position=position, text=kept.get((kind, position), text))
        for kind, position, text in texts
    )


def start(db: Session, post_id: int) -> Post:
    """Check that the post can be written, and mark it so nobody edits it or starts it twice."""
    post = db.scalar(select(Post).where(Post.id == post_id).with_for_update())
    if post is None:
        raise DraftError("Post not found.")
    if post.type not in LIMITS:
        raise DraftError("Choose the post's type first.")
    if not can_write(post):
        raise DraftError("This post is already being made.")
    check_ai_limit(db, post.business)
    post.status, post.error = PostStatus.PREPARING, None
    post.updated_at = datetime.now(UTC)  # also when a stuck post starts again
    db.commit()
    return post


def step_saver(db: Session, business_id: int, post_id: int) -> Callable[[Step], None]:
    """Saves the steps of one run, and what they cost."""
    run_id = uuid.uuid4().hex

    def save_step(step: Step) -> None:
        """Saved right away, so a crash later on doesn't lose what was already paid for."""
        cost = step.cost_usd
        db.add(
            RunStep(
                run_id=run_id,
                post_id=post_id,
                step=step.name,
                attempt=step.attempt,
                input_summary=step.input[:SUMMARY_LENGTH],
                output_summary=step.output[:SUMMARY_LENGTH],
                error=step.error,
                duration_ms=step.duration_ms,
                cost_usd=cost,
                prompt_version=step.prompt_version,
            )
        )
        if step.usage:
            db.add(
                UsageRecord(
                    business_id=business_id,
                    post_id=post_id,
                    provider=PROVIDER,
                    model=step.usage.model,
                    input_tokens=step.usage.input_tokens,
                    cached_tokens=step.usage.cached_tokens,
                    cache_write_tokens=step.usage.cache_write_tokens,
                    output_tokens=step.usage.output_tokens,
                    cost_usd=cost,
                )
            )
        db.commit()

    return save_step


def write_draft(db: Session, post_id: int) -> Post:
    """After a "no" from the client it writes the next version, using their comment.

    Raises DraftError if it can't start. If the AI fails, the post becomes prepare_failed with the reason.

    On success the post goes back to planned, or to prepared if its images are already uploaded.
    """
    post = start(db, post_id)
    try:
        context = Context(
            brand_of(post.business),
            post.topic,
            post.notes,
            step_saver(db, post.business_id, post_id),
            post.type,
            memory=memory_of(db, post.business_id, post.type),
            remake=remake_of(post),
        )
        db.commit()  # don't keep a database connection busy while the AI is thinking
        result = write_post_text(context)
        error = None
        if result.problems:
            error = f"The AI text still had problems after {result.attempts} tries:\n" + "\n".join(result.problems)
    except (AiError, PackError) as problem:
        error = str(problem)
    except Exception:
        log.exception("Writing post %s failed", post_id)
        db.rollback()
        error = "Something went wrong while writing. The details are in the app log."

    post = db.scalar(select(Post).where(Post.id == post_id).with_for_update().execution_options(populate_existing=True))
    if post is None:
        raise DraftError("The post was deleted while it was being written.")
    if error:
        post.status, post.error = PostStatus.PREPARE_FAILED, error
    else:
        save_draft(db, post, result.post_text, result.prompt.rules)
        set_status(db, post)
    db.commit()
    return post
