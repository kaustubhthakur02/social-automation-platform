"""Publishes approved posts at their posting time, on each account of the client.

Nothing goes out twice: there is one Publication for each post and platform, it is saved as "sending" before
the call, and when we can't know if a post went online, a person looks before it is tried again.
Only the worker publishes. The buttons on the post page just change what it finds here.
"""

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import buffer, publisher
from app.approvals import preview_of
from app.config import settings
from app.images import path_of
from app.jobs import locked, missing_for_publishing
from app.models import (
    AssetKind,
    Decision,
    Platform,
    Post,
    PostStatus,
    PostType,
    Provider,
    Publication,
    PublicationStatus,
    SocialAccount,
)
from app.publisher import PublishError, Sent, TryAgain, Unsure

log = logging.getLogger("publishing")

BY_HAND = {PostStatus.APPROVED, PostStatus.READY}  # approved, and nothing was sent yet
TO_CHECK = {PublicationStatus.FAILED, PublicationStatus.UNSURE}
MAX_LATE = timedelta(hours=2)  # after this, a person decides if the post still makes sense
MAX_TRIES = 3
WAIT = timedelta(minutes=5)  # before the second try, and twice as long before the third
INTERRUPTED = timedelta(minutes=15)  # no try takes this long, so the worker was stopped in the middle
MAX_PROCESSING = timedelta(hours=1)


class PublishingError(Exception):
    """The message is shown to the admin."""


def publish_due(db: Session) -> None:
    now = datetime.now(UTC)
    ready = select(Post.id).where(Post.status == PostStatus.READY, Post.scheduled_at <= now)
    for post_id in db.scalars(ready.order_by(Post.scheduled_at, Post.id)).all():
        start(db, post_id)
    now = datetime.now(UTC)  # later than the try_at of the posts just started, so they go out in this run

    def with_status(status: PublicationStatus, *conditions) -> list[int]:
        query = select(Publication.id).where(Publication.status == status, *conditions)
        return list(db.scalars(query.order_by(Publication.try_at, Publication.id)))

    # Before sending, so a try that is cut off now is only judged by a later run
    for publication_id in with_status(PublicationStatus.SENDING, Publication.sent_at <= now - INTERRUPTED):
        finish(db, publication_id, PublicationStatus.UNSURE, "The worker was stopped while publishing this.")
    for publication_id in with_status(PublicationStatus.PROCESSING):
        follow_up(db, publication_id)
    for publication_id in with_status(PublicationStatus.PENDING, Publication.try_at <= now):
        send(db, publication_id)


def start(db: Session, post_id: int) -> None:
    """Plan one publication for each account that was connected before the posting time.

    A post from before that may have been posted by hand already.
    """
    now = datetime.now(UTC)
    post = locked(db, post_id)
    if post and post.status == PostStatus.READY and post.scheduled_at <= now:
        accounts = [account for account in post.business.accounts if account.created_at <= post.scheduled_at]
        late = now - post.scheduled_at > MAX_LATE
        for account in accounts:
            post.publications.append(
                Publication(
                    platform=account.platform,
                    account_name=account.name,
                    status=PublicationStatus.FAILED if late else PublicationStatus.PENDING,
                    error="The posting time was missed, so it wasn't published automatically." if late else None,
                    try_at=now,
                )
            )
        if accounts:
            settle(post)
    db.commit()


def settle(post: Post) -> None:
    """The post's status follows from its publications."""
    statuses = {publication.status for publication in post.publications}
    if statuses == {PublicationStatus.PUBLISHED}:
        post.status, post.error = PostStatus.PUBLISHED, None
    elif statuses <= TO_CHECK | {PublicationStatus.PUBLISHED}:
        problems = [f"{p.platform.label}: {p.error}" for p in post.publications if p.status in TO_CHECK]
        post.status, post.error = PostStatus.PUBLISH_FAILED, "\n".join(problems)
    else:
        post.status, post.error = PostStatus.PUBLISHING, None


def locked_publication(db: Session, publication_id: int) -> Publication | None:
    """Locks the post too, always first, so two of them can't wait for each other."""
    post_id = db.scalar(select(Publication.post_id).where(Publication.id == publication_id))
    if post_id is None or locked(db, post_id) is None:
        return None
    return db.get(Publication, publication_id, with_for_update=True, populate_existing=True)


def finish(
    db: Session, publication_id: int, status: PublicationStatus, error: str | None = None, sent: Sent | None = None
) -> None:
    """Save how it went, also on the post."""
    publication = locked_publication(db, publication_id)
    if publication is None:
        db.rollback()
        return
    publication.status, publication.error = status, error
    if sent:
        publication.external_id = sent.post_id
        publication.link = sent.link or publication.link
    if status == PublicationStatus.PUBLISHED:
        publication.published_at = datetime.now(UTC)
    if status == PublicationStatus.PENDING:
        publication.try_at = datetime.now(UTC) + WAIT * publication.tries
    settle(publication.post)
    level = logging.ERROR if status in TO_CHECK else logging.INFO
    log.log(level, "Post %s on %s: %s. %s", publication.post_id, publication.platform, status, error or "")
    db.commit()


def send(db: Session, publication_id: int) -> None:
    publication = locked_publication(db, publication_id)
    if publication is None or publication.status != PublicationStatus.PENDING:
        db.rollback()
        return
    try:
        account, urls, caption = what_to_send(publication)
    except PublishError as error:
        finish(db, publication_id, PublicationStatus.FAILED, str(error))
        return
    platform, provider, account_id = publication.platform, account.provider, account.external_id
    reel = publication.post.type == PostType.REEL
    publication.provider, publication.account_name = provider, account.name
    publication.status, publication.sent_at = PublicationStatus.SENDING, datetime.now(UTC)
    publication.error = None
    publication.tries += 1
    last_try = publication.tries >= MAX_TRIES
    db.commit()  # must be saved before the call

    try:
        sent = call(provider, platform, account_id, urls, caption, reel)
    except Unsure as error:
        finish(db, publication_id, PublicationStatus.UNSURE, str(error))
    except TryAgain as error:
        finish(db, publication_id, PublicationStatus.FAILED if last_try else PublicationStatus.PENDING, str(error))
    except PublishError as error:
        finish(db, publication_id, PublicationStatus.FAILED, str(error))
    except Exception:
        log.exception("Publishing %s failed", publication_id)
        finish(db, publication_id, PublicationStatus.UNSURE, "Something went wrong. The details are in the worker's log.")
    else:
        status = PublicationStatus.PUBLISHED if sent.online else PublicationStatus.PROCESSING
        finish(db, publication_id, status, sent=sent)


def what_to_send(publication: Publication) -> tuple[SocialAccount, list[str], str]:
    """The account, and exactly what the client approved."""
    post, platform = publication.post, publication.platform
    account = next((a for a in post.business.accounts if a.platform == platform), None)
    if account is None:
        raise PublishError(f"The client has no {platform.label} account connected any more.")
    problem = missing_for_publishing(post)
    if problem:
        raise PublishError(problem)
    version = post.approvals[-1].round
    urls = preview_of(post, version)["reels" if post.type == PostType.REEL else "slides"]
    if not urls:
        raise PublishError("The approved version has nothing to publish.")
    kind = AssetKind.INSTAGRAM_CAPTION if platform == Platform.INSTAGRAM else AssetKind.FACEBOOK_CAPTION
    caption = next((a.text for a in post.assets if a.version == version and a.kind == kind), None)
    if caption is None:
        raise PublishError(f"The approved version has no {platform.label} caption.")
    return account, urls, caption


def call(provider: Provider, platform: Platform, account_id: str, urls: list[str], caption: str, reel: bool) -> Sent:
    if provider == Provider.BUFFER:
        return buffer.publish(account_id, platform, urls, caption, reel)
    if reel and platform == Platform.FACEBOOK:
        return publisher.publish_facebook_reel(account_id, path_of(urls[0]).read_bytes(), caption)
    if settings.is_local and any(url.startswith("/") for url in urls):
        raise PublishError("Meta can't open files on this laptop. Publish from the server.")
    urls = [settings.public_url.rstrip("/") + url if url.startswith("/") else url for url in urls]
    if reel:
        return publisher.publish_instagram_reel(account_id, urls[0], caption)
    publish = publisher.publish_instagram if platform == Platform.INSTAGRAM else publisher.publish_facebook
    return publish(account_id, urls, caption)


def follow_up(db: Session, publication_id: int) -> None:
    """Ask Buffer, or Facebook for a Reel, if a post it accepted is online."""
    publication = db.get(Publication, publication_id)
    external_id, sent_at = publication.external_id, publication.sent_at
    ours = publication.provider == Provider.META
    service = "Facebook" if ours else "Buffer"
    db.rollback()  # don't keep the database waiting for the answer
    problem = f"{service} has not published it after an hour."
    try:
        sent = publisher.check_facebook_reel(settings.fb_page_id, external_id) if ours else buffer.check(external_id)
    except PublishError as error:
        log.warning("Publication %s: %s", publication_id, error)
        sent, problem = None, f"We can't see if {service} has published it. {error}"
    except Exception:
        log.exception("Checking publication %s failed", publication_id)
        sent, problem = None, f"We can't see if {service} has published it. The details are in the worker's log."
    if sent and sent.failed:
        finish(db, publication_id, PublicationStatus.FAILED, sent.failed)
    elif sent and sent.online:
        finish(db, publication_id, PublicationStatus.PUBLISHED, sent=sent)
    elif datetime.now(UTC) - sent_at > MAX_PROCESSING:
        finish(db, publication_id, PublicationStatus.UNSURE, problem)


# What a person can do on the post page


def waiting_post(db: Session, post_id: int) -> Post:
    post = locked(db, post_id)
    if post is None or post.status not in BY_HAND:
        raise PublishingError("This is no longer possible: the post has changed since you opened this page.")
    return post


def mark_posted(db: Session, post_id: int) -> None:
    """Someone posted it by hand, so the worker must not."""
    post = waiting_post(db, post_id)
    post.status, post.error = PostStatus.PUBLISHED, None
    db.commit()


def stop(db: Session, post_id: int) -> None:
    post = waiting_post(db, post_id)
    post.status, post.error = PostStatus.SKIPPED, "You chose not to publish it."
    db.commit()


def can_resume(post: Post) -> bool:
    """Only a post that was approved and then stopped, before its posting time."""
    return bool(
        post.status == PostStatus.SKIPPED
        and post.approvals
        and post.approvals[-1].decision == Decision.APPROVED
        and post.scheduled_at > datetime.now(UTC)
    )


def resume(db: Session, post_id: int) -> None:
    post = locked(db, post_id)
    if post is None or not can_resume(post):
        raise PublishingError("This post can't be published any more.")
    post.status, post.error = PostStatus.APPROVED, None  # the worker checks it again
    db.commit()


def publication_to_check(db: Session, post_id: int, publication_id: int) -> Publication:
    publication = locked_publication(db, publication_id)
    if publication is None or publication.post_id != post_id or publication.status not in TO_CHECK:
        raise PublishingError("This is no longer possible: the post has changed since you opened this page.")
    return publication


def try_again(db: Session, post_id: int, publication_id: int) -> None:
    publication = publication_to_check(db, post_id, publication_id)
    publication.status, publication.try_at = PublicationStatus.PENDING, datetime.now(UTC)
    publication.tries, publication.error = 0, None
    publication.external_id = publication.link = None
    settle(publication.post)
    db.commit()


def mark_online(db: Session, post_id: int, publication_id: int, link: str = "") -> None:
    link = link.strip()
    if link and (not link.startswith("https://") or len(link) > 1000):
        raise PublishingError("The link must start with https://")
    publication = publication_to_check(db, post_id, publication_id)
    publication.status, publication.error = PublicationStatus.PUBLISHED, None
    publication.link, publication.published_at = link or publication.link, datetime.now(UTC)
    settle(publication.post)
    db.commit()
