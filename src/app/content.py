"""The finished content of a post: captions and images added by hand, before asking for approval."""

import re

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.approvals import is_complete, preview_of
from app.models import AssetKind, GeneratedAsset, Post, PostStatus, PostType

CHANGEABLE = {
    PostStatus.PLANNED,
    PostStatus.SYNCED,
    PostStatus.PREPARE_FAILED,
    PostStatus.PREPARED,
    PostStatus.DISAPPROVED,
}
MAX_IMAGES = {PostType.SINGLE: 1, PostType.CAROUSEL: 10}
MIN_IMAGES = {PostType.SINGLE: 1, PostType.CAROUSEL: 2}
MAX_CAPTION = {"Instagram": 2200, "Facebook": 5000}
MAX_HASHTAGS = 30  # Instagram's limit


class ContentError(Exception):
    """The message is shown to the admin."""


def working_version(post: Post) -> int:
    """The version not yet sent for approval."""
    return len(post.approvals) + 1


def assets_of(post: Post, kind: AssetKind) -> list[GeneratedAsset]:
    """What the working version has. After a "no" from the client, the last version is the start."""
    for version in (working_version(post), working_version(post) - 1):
        found = [asset for asset in post.assets if asset.version == version and asset.kind == kind]
        if found:
            return found
    return []


def clear(db: Session, post: Post, *kinds: AssetKind) -> None:
    """Remove these from the working version. Versions we asked about are never touched."""
    db.execute(
        delete(GeneratedAsset).where(
            GeneratedAsset.post_id == post.id,
            GeneratedAsset.version == working_version(post),
            GeneratedAsset.kind.in_(kinds),
        )
    )
    db.expire(post, ["assets"])


def set_status(db: Session, post: Post) -> None:
    """Prepared when there is something to approve, otherwise planned."""
    db.flush()
    db.expire(post, ["assets"])
    ready = is_complete(preview_of(post, working_version(post)))
    post.status = PostStatus.PREPARED if ready else PostStatus.PLANNED
    post.error = None


def check_caption(name: str, caption: str) -> None:
    if len(caption) > MAX_CAPTION[name]:
        raise ContentError(f"The {name} caption has {len(caption)} characters; the limit is {MAX_CAPTION[name]}.")
    if len(re.findall(r"#\w", caption)) > MAX_HASHTAGS:
        raise ContentError(f"The {name} caption has more than {MAX_HASHTAGS} hashtags.")


def save_content(db: Session, post_id: int, instagram: str, facebook: str, image_urls: list[str]) -> Post:
    """Save the captions, and the images if new ones were uploaded. An empty Facebook caption uses Instagram's."""
    post = db.scalar(select(Post).where(Post.id == post_id).with_for_update())
    if post is None:
        raise ContentError("Post not found.")
    if post.status not in CHANGEABLE:
        raise ContentError("This post can't be changed now.")
    if post.type not in MAX_IMAGES:
        raise ContentError("Reels can't be uploaded yet.")

    captions = {"Instagram": instagram, "Facebook": facebook}
    # Browsers send line breaks as \r\n
    captions = {name: text.replace("\r\n", "\n").strip() for name, text in captions.items()}
    captions["Facebook"] = captions["Facebook"] or captions["Instagram"]
    for name, text in captions.items():
        check_caption(name, text)

    urls = image_urls or [asset.file_url for asset in assets_of(post, AssetKind.SLIDE)]
    low, high = MIN_IMAGES[post.type], MAX_IMAGES[post.type]
    if urls and not low <= len(urls) <= high:
        needed = "exactly 1 image" if high == 1 else f"{low} to {high} images"
        raise ContentError(f"A {post.type.label.lower()} post needs {needed}, not {len(urls)}.")
    slide_texts = [(asset.position, asset.text) for asset in assets_of(post, AssetKind.SLIDE_TEXT)]

    version = working_version(post)
    clear(db, post, *AssetKind)
    rows = [{"kind": AssetKind.SLIDE, "position": n, "file_url": url} for n, url in enumerate(urls, start=1)]
    rows += [{"kind": AssetKind.SLIDE_TEXT, "position": n, "text": text} for n, text in slide_texts]
    rows += [
        {"kind": kind, "text": captions[name]}
        for name, kind in (
            ("Instagram", AssetKind.INSTAGRAM_CAPTION),
            ("Facebook", AssetKind.FACEBOOK_CAPTION),
        )
        if captions[name]
    ]
    db.add_all(GeneratedAsset(post_id=post.id, version=version, **row) for row in rows)
    set_status(db, post)
    db.commit()
    return post
