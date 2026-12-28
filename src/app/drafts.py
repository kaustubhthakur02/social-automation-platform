"""Writes the text of a planned post with the AI and saves it: slide texts, captions, steps and cost."""

import logging
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.ai import PROVIDER, AiError
from app.checker import Carousel, Rules, full_caption
from app.models import (
    AssetKind,
    Business,
    GeneratedAsset,
    Post,
    PostStatus,
    PostType,
    RunStep,
    UsageRecord,
)
from app.prompts import Brand, PackError
from app.writer import Context, Step, write_carousel

log = logging.getLogger("drafts")

WRITABLE = {PostStatus.PLANNED, PostStatus.SYNCED, PostStatus.PREPARE_FAILED}
TEXT_KINDS = (AssetKind.SLIDE_TEXT, AssetKind.INSTAGRAM_CAPTION, AssetKind.FACEBOOK_CAPTION)
# Longer than the slowest possible run, so a post still "preparing" after this was cut off by a restart
STUCK_AFTER = timedelta(minutes=15)
SUMMARY_LENGTH = 8000


class DraftError(Exception):
    """Writing can't start. The message is shown to the admin."""


def is_stuck(post: Post) -> bool:
    return post.status == PostStatus.PREPARING and post.updated_at < datetime.now(UTC) - STUCK_AFTER


def can_write(post: Post) -> bool:
    return post.type == PostType.CAROUSEL and (post.status in WRITABLE or is_stuck(post))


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


def clear_draft(db: Session, post: Post) -> None:
    """Remove text nobody has been asked to approve yet."""
    version = len(post.approvals) + 1
    db.execute(
        delete(GeneratedAsset).where(
            GeneratedAsset.post_id == post.id,
            GeneratedAsset.version == version,
            GeneratedAsset.kind.in_(TEXT_KINDS),
        )
    )
    db.expire(post, ["assets"])


def save_draft(db: Session, post: Post, carousel: Carousel, rules: Rules) -> None:
    clear_draft(db, post)
    version = len(post.approvals) + 1
    texts = [
        (AssetKind.SLIDE_TEXT, position, f"{slide.headline}\n{slide.body}")
        for position, slide in enumerate(carousel.slides, start=1)
    ]
    texts += [
        (AssetKind.INSTAGRAM_CAPTION, 1, full_caption(carousel.instagram_caption, carousel, rules)),
        (AssetKind.FACEBOOK_CAPTION, 1, full_caption(carousel.facebook_caption, carousel, rules)),
    ]
    db.add_all(
        GeneratedAsset(post_id=post.id, version=version, kind=kind, position=position, text=text)
        for kind, position, text in texts
    )


def start(db: Session, post_id: int) -> Post:
    """Check that the post can be written, and mark it so nobody edits it or starts it twice."""
    post = db.scalar(select(Post).where(Post.id == post_id).with_for_update())
    if post is None:
        raise DraftError("Post not found.")
    if post.type != PostType.CAROUSEL:
        raise DraftError("Only carousels can be written for now.")
    if not can_write(post):
        raise DraftError("This post is already being made.")
    limit = post.business.monthly_ai_limit_usd
    if limit is not None and spent_this_month(db, post.business) >= limit:
        raise DraftError(f"{post.business.name} has reached its AI limit of ${limit} for this month.")
    post.status, post.error = PostStatus.PREPARING, None
    post.updated_at = datetime.now(UTC)  # also when a stuck post starts again
    db.commit()
    return post


def write_draft(db: Session, post_id: int) -> Post:
    """Raises DraftError if it can't start. If the AI fails, the post becomes prepare_failed with the reason.

    On success the post goes back to planned: its text exists, but its slides don't yet.
    """
    post = start(db, post_id)
    run_id, business_id = uuid.uuid4().hex, post.business_id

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

    try:
        context = Context(brand_of(post.business), post.topic, post.notes, save_step)
        db.commit()  # don't keep a database connection busy while the AI is thinking
        result = write_carousel(context)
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
        save_draft(db, post, result.carousel, result.prompt.rules)
        post.status = PostStatus.PLANNED
    db.commit()
    return post
