"""What the background jobs do: copy photos, make the posts that are due, check approved posts.

worker.py decides when they run. Nothing here depends on Celery, so the tests call it directly.
"""

import logging
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.approvals import is_complete, preview_of
from app.checker import LIMITS
from app.config import settings
from app.content import ContentError, assets_of, make_slides, slides_of
from app.drafts import DraftError, is_stuck, write_draft
from app.drive import DriveError
from app.images import path_of
from app.models import AssetKind, Business, Decision, Post, PostStatus
from app.photos import get_photos

log = logging.getLogger("jobs")

WAITING = {PostStatus.PLANNED, PostStatus.SYNCED}
PREPARE_TIME = time(6)  # on the client's own clock
THURSDAY_BEFORE = timedelta(days=4)  # counted back from the Monday of the post's week


def prepare_from(post: Post) -> datetime:
    """When a post is made: on the Thursday before its week (Monday to Sunday)."""
    zone = ZoneInfo(post.business.timezone)
    day = post.scheduled_at.astimezone(zone).date()
    monday = day - timedelta(days=day.weekday())
    return datetime.combine(monday - THURSDAY_BEFORE, PREPARE_TIME, zone)


def is_automatic(post: Post) -> bool:
    """Only first versions that nobody has started. Failed posts wait for a person, so they can't cost money again and again."""
    return bool(
        post.type in LIMITS
        and post.scheduled_at
        and post.scheduled_at > datetime.now(UTC)
        and not post.approvals
        and (post.status in WAITING or is_stuck(post))
    )


def is_due(post: Post) -> bool:
    return is_automatic(post) and (post.urgent or prepare_from(post) <= datetime.now(UTC))


def posts_to_prepare(db: Session) -> list[int]:
    """Also finds posts that were added late, or missed because the server was off. The soonest come first."""
    posts = db.scalars(
        select(Post)
        .where(Post.status.in_(WAITING | {PostStatus.PREPARING}), Post.scheduled_at > datetime.now(UTC))
        .order_by(Post.scheduled_at, Post.id)
    )
    return [post.id for post in posts if is_due(post)]


def locked(db: Session, post_id: int) -> Post | None:
    return db.scalar(
        select(Post).where(Post.id == post_id).with_for_update().execution_options(populate_existing=True)
    )


def explain(db: Session, post_id: int, message: str) -> None:
    """Show on the post why it isn't made yet. It stays planned, so the next run tries again."""
    db.rollback()
    post = locked(db, post_id)
    if post and post.status in WAITING:
        post.error = message
    db.commit()


def prepare_post(db: Session, post_id: int) -> None:
    """Photos, text, slides. Steps that are already done are skipped, so it can continue after a restart."""
    post = locked(db, post_id)
    if post is None or not is_due(post):  # it may have waited in the queue
        db.rollback()
        return
    if post.status == PostStatus.PREPARING:  # stuck: a restart cut it off
        post.status = PostStatus.PLANNED
    db.commit()
    try:
        make_post(db, post)
    except (DraftError, DriveError, ContentError) as problem:
        explain(db, post_id, str(problem))
    except Exception:
        log.exception("Preparing post %s failed", post_id)
        explain(db, post_id, "Something went wrong while making this post. The details are in the worker's log.")


def make_post(db: Session, post: Post) -> None:
    if post.drive_folder and not slides_of(post):
        try:
            for problem in get_photos(db, post.id):
                log.warning("Post %s: %s", post.id, problem)
        except DriveError as error:
            db.rollback()
            if not post.photos:  # don't pay for text yet: without its photos the post isn't finished
                raise
            log.warning("Post %s uses the photos copied earlier: %s", post.id, error)
        db.refresh(post)  # copying can take a minute, and someone may have worked on the post meanwhile
        if post.status not in WAITING:
            return

    if not assets_of(post, AssetKind.SLIDE_TEXT):
        if assets_of(post, AssetKind.INSTAGRAM_CAPTION) or assets_of(post, AssetKind.FACEBOOK_CAPTION):
            raise ContentError(
                "Not made automatically, to keep the captions you wrote."
                ' Upload the images, or press "Write with AI" to replace the captions.'
            )
        write_draft(db, post.id)
        if post.status == PostStatus.PREPARE_FAILED:
            return

    if not slides_of(post):
        texts = [tuple(asset.text.split("\n", 1)) for asset in assets_of(post, AssetKind.SLIDE_TEXT)]
        make_slides(db, post.id, texts, {}, set())
    if post.status in WAITING:
        raise ContentError("The slides are made, but the captions are missing. Add them below.")
    log.info("Post %s is %s", post.id, post.status)


def sync_photos(db: Session) -> None:
    """Copy new and changed photos of the posts that aren't made yet.

    A missing folder is normal here: the photos may come later. prepare_post explains it when it matters.
    """
    if not settings.google_key:
        return
    post_ids = db.scalars(
        select(Post.id)
        .join(Post.business)
        .where(
            Post.status.in_(WAITING),
            Post.scheduled_at > datetime.now(UTC),
            Post.drive_folder.is_not(None),
            Business.drive_folder_id.is_not(None),
        )
        .order_by(Post.scheduled_at, Post.id)
    ).all()
    for post_id in post_ids:
        try:
            get_photos(db, post_id)
        except (DriveError, ContentError) as error:
            log.info("Post %s has no new photos: %s", post_id, error)
        except Exception:
            log.exception("Copying the photos of post %s failed", post_id)
        db.rollback()  # let go of the post, also after an error


def finalize_approved(db: Session) -> None:
    """Approved posts become ready to publish, if everything the client approved is still there.

    The slides were drawn at full size from the start, so nothing is made again.
    """
    for post_id in db.scalars(select(Post.id).where(Post.status == PostStatus.APPROVED).order_by(Post.id)).all():
        post = locked(db, post_id)
        if post and post.status == PostStatus.APPROVED:
            problem = missing_for_publishing(post)
            if problem:
                log.error("Post %s is approved but not ready: %s", post_id, problem)
                post.error = problem
            else:
                post.status, post.error = PostStatus.READY, None
        db.commit()


def missing_for_publishing(post: Post) -> str | None:
    last = post.approvals[-1] if post.approvals else None
    if last is None or last.decision != Decision.APPROVED:
        return "This post has no approval from the client."
    if not is_complete(preview_of(post, last.round)):
        return "The approved version is not complete."
    urls = [asset.file_url for asset in post.assets if asset.version == last.round and asset.kind == AssetKind.SLIDE]
    if any(url.startswith("/media/") and path_of(url) is None for url in urls):
        return "An approved image is missing from the media folder."
    return None
