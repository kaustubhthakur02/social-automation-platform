"""Publish one image to Instagram through the Meta Graph API."""

import os
import time

import httpx
from dotenv import load_dotenv

load_dotenv()

GRAPH = "https://graph.facebook.com/v23.0"


class PublishError(Exception):
    pass


def _call(method: str, path: str, **params) -> dict:
    params["access_token"] = os.environ["IG_ACCESS_TOKEN"]
    response = httpx.request(method, f"{GRAPH}/{path}", data=params if method == "POST" else None,
                             params=params if method == "GET" else None, timeout=30)
    data = response.json()
    if "error" in data:
        raise PublishError(data["error"].get("message", "Unknown Meta error"))
    return data


def publish_image(image_url: str, caption: str) -> dict:
    """Create a container, wait until Instagram has processed it, then publish."""
    ig_id = os.environ["IG_USER_ID"]

    container = _call("POST", f"{ig_id}/media", image_url=image_url, caption=caption)["id"]

    for _ in range(10):
        status = _call("GET", container, fields="status_code")["status_code"]
        if status == "FINISHED":
            break
        if status == "ERROR":
            raise PublishError("Instagram could not process the image (use a public JPEG link).")
        time.sleep(3)
    else:
        raise PublishError("Instagram took too long to process the image.")

    media_id = _call("POST", f"{ig_id}/media_publish", creation_id=container)["id"]
    permalink = _call("GET", media_id, fields="permalink").get("permalink", "")
    return {"media_id": media_id, "permalink": permalink}


def _page_token(page_id: str) -> str:
    """Exchange the saved login token for the Page token, if it is a user token."""
    token = os.environ["FB_PAGE_ACCESS_TOKEN"]
    data = httpx.get(f"{GRAPH}/{page_id}", params={"fields": "access_token", "access_token": token}, timeout=30).json()
    if "error" in data:
        raise PublishError(
            "Facebook did not give access to the Page: " + data["error"].get("message", "unknown error")
        )
    return data.get("access_token", token)


def publish_facebook(image_url: str, caption: str) -> dict:
    """Post a photo with its caption to the Facebook Page."""
    page_id = os.environ.get("FB_PAGE_ID", "")
    if not page_id or not os.environ.get("FB_PAGE_ACCESS_TOKEN"):
        raise PublishError("Facebook is not set up yet (FB_PAGE_ID and FB_PAGE_ACCESS_TOKEN are missing).")
    response = httpx.post(
        f"{GRAPH}/{page_id}/photos",
        data={"url": image_url, "message": caption, "published": "true", "access_token": _page_token(page_id)},
        timeout=60,
    )
    data = response.json()
    if "error" in data:
        raise PublishError(data["error"].get("message", "Unknown Meta error"))
    post_id = data.get("post_id") or data["id"]
    return {"media_id": post_id, "permalink": f"https://www.facebook.com/{post_id}"}
