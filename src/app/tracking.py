"""Saves the numbers of published posts: once a day from Buffer or Meta, or typed by a person on the post page.

Typed numbers only fill what we can't fetch, so both can exist for the same post.
"""

import logging
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from app import buffer, insights
from app.insights import FIELDS, Numbers
from app.models import (
    Business,
    Metric,
    Platform,
    Post,
    PostType,
    Provider,
    Publication,
    PublicationStatus,
)
from app.publisher import PublishError

log = logging.getLogger("tracking")

FOLLOWED_FOR = timedelta(days=30)  # Buffer stops updating then, and by that time a post hardly changes


def today_of(business: Business) -> date:
    return datetime.now(ZoneInfo(business.timezone)).date()


def numbers_of(metric: Metric | None) -> Numbers | None:
    return metric and Numbers(**{name: getattr(metric, name) for name in FIELDS})


def newest(db: Session, post_ids: list[int]) -> dict[tuple[int, Platform, bool], Numbers]:
    """The latest numbers by post, platform and whether a person typed them."""
    query = (
        select(Metric)
        .where(Metric.post_id.in_(post_ids))
        .ext(distinct_on(Metric.post_id, Metric.platform, Metric.typed))
        .order_by(Metric.post_id, Metric.platform, Metric.typed, Metric.day.desc())
    )
    return {(m.post_id, m.platform, m.typed): numbers_of(m) for m in db.scalars(query)}


def fetch_numbers(db: Session) -> None:
    """One bad post never stops the others. What failed is tried again a few hours later."""
    query = (
        select(Publication.id)
        .where(
            Publication.status == PublicationStatus.PUBLISHED,
            Publication.external_id.is_not(None),
            Publication.provider.is_not(None),
            Publication.published_at >= datetime.now(UTC) - FOLLOWED_FOR,
        )
        .order_by(Publication.id)
    )
    for publication_id in db.scalars(query).all():
        try:
            fetch_one(db, publication_id)
        except PublishError as error:
            log.warning("No numbers for publication %s: %s", publication_id, error)
            note(db, publication_id, str(error))
        except Exception:
            log.exception("Getting the numbers of publication %s failed", publication_id)
            note(db, publication_id, "Something went wrong. The details are in the worker's log.")


def note(db: Session, publication_id: int, problem: str | None) -> None:
    db.rollback()
    publication = db.get(Publication, publication_id)
    if publication:
        publication.track_error = problem
    db.commit()


def fetch_one(db: Session, publication_id: int) -> None:
    publication = db.get(Publication, publication_id)
    if publication is None:
        return
    post_id, platform = publication.post_id, publication.platform
    day = today_of(publication.post.business)
    done = select(Metric.id).where(
        Metric.post_id == post_id, Metric.platform == platform, Metric.day == day, Metric.typed.is_(False)
    )
    if db.scalar(done):
        return
    external_id, provider = publication.external_id, publication.provider
    reel = publication.post.type == PostType.REEL
    db.rollback()  # don't keep the database waiting for the answer

    if provider == Provider.BUFFER:
        found, problem = buffer.numbers(external_id)
    elif platform == Platform.INSTAGRAM:
        found, problem = insights.instagram(external_id)
    else:
        found, problem = (insights.facebook_reel if reel else insights.facebook)(external_id)

    if found.known and db.get(Post, post_id):
        # When Meta stops telling a number, the last one we got is still nearly right
        found = found.or_else(newest(db, [post_id]).get((post_id, platform, False)))
        db.add(Metric(post_id=post_id, platform=platform, day=day, **vars(found)))
        db.commit()
    note(db, publication_id, problem)


def save_typed(db: Session, post: Post, platform: Platform, numbers: Numbers) -> None:
    """The caller commits. Without any number, what was typed before is removed."""
    mine = (Metric.post_id == post.id, Metric.platform == platform, Metric.typed)
    if not numbers.known:
        db.execute(delete(Metric).where(*mine))
        return
    day = today_of(post.business)
    metric = db.scalar(select(Metric).where(*mine, Metric.day == day))
    if metric is None:
        metric = Metric(post_id=post.id, platform=platform, typed=True, day=day)
        db.add(metric)
    for name in FIELDS:
        setattr(metric, name, getattr(numbers, name))
