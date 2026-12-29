"""The finished content of a post before asking for approval: captions, and images or a Reel."""

import re
from pathlib import Path

from PIL import Image
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.approvals import is_complete, preview_of
from app.images import new_file, path_of, save
from app.models import (
    AssetKind,
    Business,
    GeneratedAsset,
    Post,
    PostStatus,
    PostType,
)
from app.reels import make_reel
from app.slides import Look, SlideError, draw_slides

CHANGEABLE = {
    PostStatus.PLANNED,
    PostStatus.SYNCED,
    PostStatus.PREPARE_FAILED,
    PostStatus.PREPARED,
    PostStatus.DISAPPROVED,
}
MAX_IMAGES = {PostType.SINGLE: 1, PostType.CAROUSEL: 10}  # also the types with images
MIN_IMAGES = {PostType.SINGLE: 1, PostType.CAROUSEL: 2}
MAX_CAPTION = {"Instagram": 2200, "Facebook": 5000}
MAX_HASHTAGS = 30  # Instagram's limit


class ContentError(Exception):
    """The message is shown to the admin."""


def working_version(post: Post) -> int:
    """The version not yet sent for approval."""
    return len(post.approvals) + 1


def assets_of(post: Post, kind: AssetKind) -> list[GeneratedAsset]:
    """What the working version has. After a "no" from the client, the last version is the start.

    Not when the topic was changed after that "no": then nothing of the last version fits any more.
    """
    start_over = bool(post.approvals) and post.approvals[-1].start_over
    for version in (working_version(post), working_version(post) - 1)[: 1 if start_over else 2]:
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


def file_kind(post: Post) -> AssetKind:
    """What is published: images or a video."""
    return AssetKind.REEL if post.type == PostType.REEL else AssetKind.SLIDE


def files_of(post: Post) -> list[GeneratedAsset]:
    """The finished images, or the Reel. What we made doesn't count once its text has changed."""
    files = assets_of(post, file_kind(post))
    if files and files[0].drawn:
        version = files[0].version
        drawn_text = [a.text for a in post.assets if a.version == version and a.kind == AssetKind.SLIDE_TEXT]
        if drawn_text != [a.text for a in assets_of(post, AssetKind.SLIDE_TEXT)]:
            return []
    return files


def photos_of(post: Post) -> dict[int, str]:
    """The photo behind each slide, by slide number. A slide without one isn't in it."""
    version = working_version(post)
    if any(asset.version == version and asset.kind == file_kind(post) for asset in post.assets):
        # Its slides are made, so a missing photo was left out on purpose
        found = [a for a in post.assets if a.version == version and a.kind == AssetKind.PHOTO]
    else:
        found = assets_of(post, AssetKind.PHOTO)
    return {photo.position: photo.file_url for photo in found}


def spread(urls: list[str], count: int) -> dict[int, str]:
    """One photo per slide. With fewer photos than slides, they are used again in the same order."""
    return {n: urls[(n - 1) % len(urls)] for n in range(1, count + 1)} if urls else {}


def photos_to_draw(post: Post, count: int) -> dict[int, str]:
    """The photos for the next slides: the chosen ones, or the ones from Drive if nothing was made or chosen yet."""
    chosen = photos_of(post)
    if chosen or any(file.drawn for file in assets_of(post, file_kind(post))):
        return chosen
    return spread([photo.file_url for photo in post.photos], count)


def changeable_post(db: Session, post_id: int) -> Post:
    """Locked, so nobody else changes it meanwhile."""
    post = db.scalar(select(Post).where(Post.id == post_id).with_for_update())
    if post is None:
        raise ContentError("Post not found.")
    if post.status not in CHANGEABLE:
        raise ContentError("This post can't be changed now.")
    if post.type is None:
        raise ContentError("Choose the post's type first.")
    return post


def save_version(db: Session, post: Post, changes: dict[AssetKind, list[dict]]) -> None:
    """Replace these kinds in the working version. The other kinds stay, or are copied from the last version."""
    rows = {
        file_kind(post): [{"position": a.position, "file_url": a.file_url, "drawn": a.drawn} for a in files_of(post)],
        AssetKind.PHOTO: [{"position": n, "file_url": url} for n, url in photos_of(post).items()],
    }
    for kind in (AssetKind.SLIDE_TEXT, AssetKind.INSTAGRAM_CAPTION, AssetKind.FACEBOOK_CAPTION):
        rows[kind] = [{"position": a.position, "text": a.text} for a in assets_of(post, kind)]
    rows |= changes

    version = working_version(post)
    clear(db, post, *AssetKind)
    db.add_all(
        GeneratedAsset(post_id=post.id, version=version, kind=kind, **row) for kind in rows for row in rows[kind]
    )
    set_status(db, post)
    db.commit()


def save_content(db: Session, post_id: int, instagram: str, facebook: str, image_urls: list[str]) -> Post:
    """Save the captions, and the images if new ones were uploaded. An empty Facebook caption uses Instagram's."""
    post = changeable_post(db, post_id)
    captions = {"Instagram": instagram, "Facebook": facebook}
    # Browsers send line breaks as \r\n
    captions = {name: text.replace("\r\n", "\n").strip() for name, text in captions.items()}
    captions["Facebook"] = captions["Facebook"] or captions["Instagram"]
    for name, text in captions.items():
        check_caption(name, text)

    if post.type not in MAX_IMAGES:
        if image_urls:
            raise ContentError("A Reel is a video, so it can't use finished images. Choose photos for its scenes instead.")
    else:
        count = len(image_urls or files_of(post))
        low, high = MIN_IMAGES[post.type], MAX_IMAGES[post.type]
        if count and not low <= count <= high:
            needed = "exactly 1 image" if high == 1 else f"{low} to {high} images"
            raise ContentError(f"A {post.type.label.lower()} post needs {needed}, not {count}.")

    changes = {
        kind: [{"text": captions[name]}] if captions[name] else []
        for name, kind in (
            ("Instagram", AssetKind.INSTAGRAM_CAPTION),
            ("Facebook", AssetKind.FACEBOOK_CAPTION),
        )
    }
    if image_urls:
        changes[AssetKind.SLIDE] = [{"position": n, "file_url": url} for n, url in enumerate(image_urls, start=1)]
    save_version(db, post, changes)
    return post


def look_of(business: Business) -> Look:
    """The business's brand, as the slide maker needs it."""
    profile = business.brand_profile
    logo = path_of(profile.logo)
    return Look(
        name=business.name,
        colours=profile.colours,
        logo=open_image(logo) if logo else None,
        contact=str(profile.facts.get("phone") or profile.facts.get("website") or ""),
    )


def open_image(path: Path) -> Image.Image:
    with Image.open(path) as image:
        image.load()
    return image


def make_slides(
    db: Session, post_id: int, texts: list[tuple[str, str]], new_photos: dict[int, str], without_photo: set[int]
) -> Post:
    """Draw every slide, or make the Reel, from these texts and photos, and save the lot. Slides not named keep their photo.

    A Reel takes up to a few minutes, and the post stays locked meanwhile, so it can't change under it.
    """
    post = changeable_post(db, post_id)
    if not texts or len(texts) != len(assets_of(post, AssetKind.SLIDE_TEXT)):
        raise ContentError("The slide text has changed since you opened this page. Reload it and try again.")
    texts = [(" ".join(headline.split()), " ".join(body.split())) for headline, body in texts]

    urls = {n: url for n, url in (photos_to_draw(post, len(texts)) | new_photos).items() if n <= len(texts) and n not in without_photo}
    paths = []
    for number in range(1, len(texts) + 1):
        path = path_of(urls.get(number))
        if number in urls and path is None:
            raise ContentError(f"The photo of slide {number} is missing. Choose it again.")
        paths.append(path)
    look = look_of(post.business)
    try:
        if post.type == PostType.REEL:
            video, url = new_file("mp4")
            make_reel(texts, look, paths, path_of(post.business.brand_profile.music), video)
            made = [url]
        else:
            made = [save(slide) for slide in draw_slides(texts, look, [open_image(path) if path else None for path in paths])]
    except SlideError as error:
        raise ContentError(str(error)) from error

    changes = {
        AssetKind.SLIDE_TEXT: [{"position": n, "text": f"{h}\n{b}"} for n, (h, b) in enumerate(texts, start=1)],
        AssetKind.PHOTO: [{"position": n, "file_url": url} for n, url in urls.items()],
        file_kind(post): [{"position": n, "file_url": url, "drawn": True} for n, url in enumerate(made, start=1)],
    }
    save_version(db, post, changes)
    return post
