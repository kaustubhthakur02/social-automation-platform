"""Publishes images and Reels to Instagram and Facebook through our own Meta app (Graph API).

The three errors matter: they decide whether trying again could post the same thing twice.
"""

import json
import time
from dataclasses import dataclass

import httpx

from app.config import settings

GRAPH = "https://graph.facebook.com/v23.0"
RUPLOAD = "https://rupload.facebook.com/video-upload/v23.0"
CHECKS, PAUSE = 20, 3  # wait up to a minute for Instagram to process an image
VIDEO_CHECKS, VIDEO_PAUSE = 60, 5  # and up to 5 minutes for a video

# https://developers.facebook.com/docs/graph-api/guides/error-handling
UNKNOWN = {1, 2}  # Meta doesn't say whether it did what we asked
BUSY = {4, 17, 32, 341, 613, 9007, 80002}  # too many requests, or the image isn't ready yet


class PublishError(Exception):
    """It is not online, and trying again won't help until a person fixes something. Shown to the admin."""


class TryAgain(PublishError):
    """It is not online, and a later try may work."""


class Unsure(PublishError):
    """The connection broke after we asked to publish, so it may be online."""


@dataclass
class Sent:
    post_id: str
    link: str | None = None
    online: bool = True  # False: accepted, but not online yet
    failed: str | None = None  # accepted, but it could not be put online


def request(service: str, method: str, url: str, final: bool = False, **options) -> tuple[int, dict]:
    """Send one request. final: this is the one that puts the post online.

    Tokens go in the headers, because the addresses are written to the log.
    """
    try:
        response = httpx.request(method, url, timeout=60, **options)
    except (httpx.ConnectError, httpx.ConnectTimeout) as error:
        raise TryAgain(f"{service} could not be reached.") from error
    except httpx.TransportError as error:
        raise (Unsure if final else TryAgain)(f"The connection to {service} broke.") from error
    try:
        data = response.json()
    except ValueError:
        data = None
    if response.status_code >= 500 and not (isinstance(data, dict) and ("error" in data or "errors" in data)):
        raise (Unsure if final else TryAgain)(f"{service} has a problem (error {response.status_code}).")
    if isinstance(data, dict):
        return response.status_code, data
    if response.is_success:
        raise (Unsure if final else TryAgain)(f"{service} sent an answer we can't read.")
    return response.status_code, {"message": response.text[:300]}


def _call(method: str, path: str, token: str, final: bool = False, **params) -> dict:
    where = {"data": params} if method == "POST" else {"params": params}
    status, data = request(
        "Meta", method, f"{GRAPH}/{path}", final, headers={"Authorization": f"Bearer {token}"}, **where
    )
    error = data.get("error")
    if error:
        message = error.get("error_user_msg") or error.get("message") or "Unknown error"
        code = error.get("code")
        if code in BUSY:
            raise TryAgain(f"Meta: {message}")
        if code in UNKNOWN or error.get("is_transient") or status >= 500:
            raise (Unsure if final else TryAgain)(f"Meta: {message}")
        raise PublishError(f"Meta: {message}")
    if status >= 400:
        raise PublishError(f"Meta: error {status}")
    return data


def _id(data: dict, final: bool = False) -> str:
    if not data.get("id"):
        raise (Unsure if final else TryAgain)("Meta sent an answer without an ID.")
    return str(data["id"])


def _link(path: str, token: str, field: str) -> str | None:
    """The post is online by now, so a problem here must not look like a failed post."""
    try:
        link = _call("GET", path, token, fields=field).get(field)
    except PublishError:
        return None
    return link if str(link).startswith("https://") else None


def _wait_until_ready(container: str, token: str, checks: int = CHECKS, pause: int = PAUSE) -> None:
    for _ in range(checks):
        status = _call("GET", container, token, fields="status_code").get("status_code")
        if status == "FINISHED":
            return
        if status in ("ERROR", "EXPIRED"):
            raise PublishError("Instagram could not process the file. It must be a JPEG or MP4 that anyone can open.")
        time.sleep(pause)
    raise TryAgain("Instagram took too long to process the post.")


def _instagram_token(account_id: str) -> str:
    if not account_id or not settings.ig_access_token:
        raise PublishError("Instagram is not set up (IG_USER_ID and IG_ACCESS_TOKEN in .env).")
    return settings.ig_access_token


def _publish_container(account_id: str, container: str, token: str) -> Sent:
    media_id = _id(_call("POST", f"{account_id}/media_publish", token, final=True, creation_id=container), final=True)
    return Sent(media_id, _link(media_id, token, "permalink"))


def publish_instagram(account_id: str, image_urls: list[str], caption: str) -> Sent:
    """Prepare each image, put them together, wait until Instagram has processed them, then publish."""
    token = _instagram_token(account_id)

    def prepare(**params) -> str:
        container = _id(_call("POST", f"{account_id}/media", token, **params))
        _wait_until_ready(container, token)
        return container

    if len(image_urls) == 1:
        container = prepare(image_url=image_urls[0], caption=caption)
    else:
        children = [prepare(image_url=url, is_carousel_item="true") for url in image_urls]
        container = prepare(media_type="CAROUSEL", children=",".join(children), caption=caption)
    return _publish_container(account_id, container, token)


def publish_instagram_reel(account_id: str, video_url: str, caption: str) -> Sent:
    """https://developers.facebook.com/docs/instagram-platform/instagram-graph-api/reference/ig-user/media"""
    token = _instagram_token(account_id)
    container = _id(
        _call("POST", f"{account_id}/media", token, media_type="REELS", video_url=video_url, caption=caption, share_to_feed="true")
    )  # fmt: skip
    _wait_until_ready(container, token, VIDEO_CHECKS, VIDEO_PAUSE)
    return _publish_container(account_id, container, token)


def _page_token(page_id: str) -> str:
    """Exchange the saved login token for the Page's own token, if it is a user token."""
    token = settings.fb_page_access_token
    if not page_id or not token:
        raise PublishError("Facebook is not set up (FB_PAGE_ID and FB_PAGE_ACCESS_TOKEN in .env).")
    return _call("GET", page_id, token, fields="access_token").get("access_token", token)


def publish_facebook(page_id: str, image_urls: list[str], caption: str) -> Sent:
    token = _page_token(page_id)
    if len(image_urls) == 1:
        data = _call("POST", f"{page_id}/photos", token, final=True, url=image_urls[0], message=caption, published="true")
        post_id = str(data.get("post_id") or _id(data, final=True))
    else:
        # Unpublished photos are invisible, and Facebook deletes unused ones after a day
        photos = [_id(_call("POST", f"{page_id}/photos", token, url=url, published="false")) for url in image_urls]
        attached = {f"attached_media[{n}]": json.dumps({"media_fbid": photo}) for n, photo in enumerate(photos)}
        post_id = _id(_call("POST", f"{page_id}/feed", token, final=True, message=caption, **attached), final=True)
    return Sent(post_id, _link(post_id, token, "permalink_url") or f"https://www.facebook.com/{post_id}")


def publish_facebook_reel(page_id: str, video: bytes, caption: str) -> Sent:
    """Start, upload the file, publish: https://developers.facebook.com/docs/video-api/guides/reels-publishing

    Facebook processes it after that, so ask with check_facebook_reel() if it is online.
    """
    token = _page_token(page_id)
    video_id = _call("POST", f"{page_id}/video_reels", token, upload_phase="start").get("video_id")
    if not video_id:
        raise TryAgain("Meta sent an answer without a video ID.")
    headers = {"Authorization": f"OAuth {token}", "offset": "0", "file_size": str(len(video))}
    status, data = request("Meta", "POST", f"{RUPLOAD}/{video_id}", headers=headers, content=video)
    if status >= 400 or not data.get("success"):
        problem = data.get("debug_info") or data.get("error") or {}
        message = problem.get("message") if isinstance(problem, dict) else problem
        # Nothing is visible before the last step, so trying again is safe
        raise TryAgain(f"Meta did not accept the video: {message or f'error {status}'}")
    answer = _call(
        "POST", f"{page_id}/video_reels", token, final=True,
        upload_phase="finish", video_id=video_id, video_state="PUBLISHED", description=caption,
    )  # fmt: skip
    if not answer.get("success"):
        raise Unsure("Meta did not say if the Reel is published.")
    return Sent(str(video_id), online=False)


def check_facebook_reel(page_id: str, video_id: str) -> Sent:
    """Is it online yet, or did it fail? An exception only means that we couldn't find out."""
    data = _call("GET", video_id, _page_token(page_id), fields="status,permalink_url")
    status = data.get("status") or {}
    phases = [status.get(f"{name}_phase") or {} for name in ("uploading", "processing", "publishing")]
    if status.get("video_status") in ("error", "upload_failed", "expired") or any(p.get("status") == "error" for p in phases):
        errors = [p["error"].get("message") for p in phases if isinstance(p.get("error"), dict)]
        return Sent(video_id, failed=f"Facebook: {next(filter(None, errors), 'it could not process the video.')}")
    publishing = phases[2]
    # Meta's page has both "complete" and "completed"
    online = publishing.get("status") in ("complete", "completed") and publishing.get("publish_status") in (None, "published")
    path = str(data.get("permalink_url") or f"/reel/{video_id}/")
    return Sent(video_id, path if path.startswith("https://") else f"https://www.facebook.com{path}", online)
