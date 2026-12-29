"""The only file that calls Buffer, which publishes for the clients: https://developers.buffer.com"""

import base64
from dataclasses import dataclass

from app.config import settings
from app.images import path_of
from app.insights import Numbers
from app.models import Platform
from app.publisher import PublishError, Sent, TryAgain, Unsure, request

API = "https://api.buffer.com"
UPLOADS = "https://uploads.buffer.com/uploads"

CHANNEL = "id name displayName service type organizationId isDisconnected isLocked"
CREATE_POST = """mutation Publish($input: CreatePostInput!) {
  createPost(input: $input) { ... on PostActionSuccess { post { id } } ... on MutationError { message } }
}"""
NUMBERS = "query Numbers($id: PostId!) { post(input: {id: $id}) { metrics { type value } } }"
CHECK_POST = "query Check($id: PostId!) { post(input: {id: $id}) { status externalLink error { message } } }"


@dataclass
class Channel:
    id: str
    name: str
    platform: Platform
    organization_id: str
    problem: str | None  # why it can't publish now


def _headers() -> dict[str, str]:
    if not settings.buffer_api_key:
        raise PublishError("Buffer is not connected (BUFFER_API_KEY in .env).")
    return {"Authorization": f"Bearer {settings.buffer_api_key}"}


def _query(query: str, final: bool = False, **variables) -> dict:
    status, data = request(
        "Buffer", "POST", API, final, headers=_headers(), json={"query": query, "variables": variables}
    )
    if status == 429:
        raise TryAgain("Buffer: too many requests.")
    result = data.get("data")
    if result and None not in result.values():
        return result  # there can be warnings next to a good answer
    error = (data.get("errors") or [{}])[0]
    code = (error.get("extensions") or {}).get("code")
    message = f"Buffer: {error.get('message') or data.get('message') or f'error {status}'}"
    if code == "RATE_LIMIT_EXCEEDED":
        raise TryAgain(message)
    if code in ("UNAUTHORIZED", "FORBIDDEN", "NOT_FOUND") or 400 <= status < 500:
        raise PublishError(message)
    if code and code != "UNEXPECTED":
        raise PublishError(message)  # Buffer refused the question itself
    raise (Unsure if final else TryAgain)(message)


def _channel(data: dict) -> Channel | None:
    """Nothing for the accounts Buffer can't publish to by itself, and for other networks."""
    if data["service"] not in list(Platform) or data["type"] in ("profile", "group"):
        return None
    problem = None
    if data["isDisconnected"]:
        problem = "is disconnected in Buffer. Connect it again there."
    elif data["isLocked"]:
        problem = "is locked in Buffer: the plan has too few channels."
    return Channel(
        data["id"], data["displayName"] or data["name"], Platform(data["service"]), data["organizationId"], problem
    )


def channels() -> list[Channel]:
    """Every Instagram and Facebook account in our Buffer that it can publish to."""
    found = []
    for organization in _query("query { account { organizations { id } } }")["account"]["organizations"]:
        query = f"query Channels($id: OrganizationId!) {{ channels(input: {{organizationId: $id}}) {{ {CHANNEL} }} }}"
        found += [_channel(data) for data in _query(query, id=organization["id"])["channels"]]
    return [channel for channel in found if channel]


def _upload(url: str, organization_id: str, kind: str) -> dict:
    """Give one image or video to Buffer. The file itself is sent, so it also works from the laptop."""
    path = path_of(url)
    if path is None:
        if url.startswith("https://"):
            return {kind: {"url": url}}
        raise PublishError("An image or video is missing from the media folder.")

    def encoded(text: str) -> str:
        return base64.b64encode(text.encode()).decode()

    content = path.read_bytes()
    headers = _headers() | {
        "Tus-Resumable": "1.0.0",
        "Content-Type": "application/offset+octet-stream",
        "Upload-Length": str(len(content)),
        "Upload-Metadata": f"filename {encoded(path.name)},organizationId {encoded(organization_id)}",
    }
    status, data = request("Buffer", "POST", UPLOADS, headers=headers, content=content)
    if status == 429:
        raise TryAgain("Buffer: too many uploads.")
    if status == 403:
        raise PublishError("Buffer refused the file. The API key needs the assets:read and assets:write permissions.")
    if status >= 400 or not data.get("id"):
        raise PublishError(f"Buffer did not accept the file: {data.get('message') or data.get('error') or status}")
    return {kind: {"id": data["id"]}}


def publish(channel_id: str, platform: Platform, urls: list[str], caption: str, reel: bool = False) -> Sent:
    """Buffer accepts the post now, and puts it online a little later: ask with check()."""
    query = f"query Channel($id: ChannelId!) {{ channel(input: {{id: $id}}) {{ {CHANNEL} }} }}"
    channel = _channel(_query(query, id=channel_id)["channel"])
    if channel is None or channel.platform != platform:
        raise PublishError(f"This is not a {platform.label} account that Buffer can publish to.")
    if channel.problem:
        raise PublishError(f"{channel.name} {channel.problem}")
    details = {"type": "reel" if reel else "post"} | ({"shouldShareToFeed": True} if platform == Platform.INSTAGRAM else {})
    post = {
        "channelId": channel_id,
        "text": caption,
        "assets": [_upload(url, channel.organization_id, "video" if reel else "image") for url in urls],
        "metadata": {platform.value: details},
        "schedulingType": "automatic",
        "mode": "shareNow",
    }
    answer = _query(CREATE_POST, final=True, input=post)["createPost"]
    if not answer.get("post"):
        raise PublishError(f"Buffer: {answer.get('message') or 'it did not accept the post.'}")
    return Sent(answer["post"]["id"], online=False)


def check(post_id: str) -> Sent:
    """Is it online yet, or did it fail? An exception only means that we couldn't find out."""
    post = _query(CHECK_POST, id=post_id)["post"]
    link = post["externalLink"]
    failed = None
    if post["status"] == "error":
        failed = f"Buffer: {(post['error'] or {}).get('message') or 'it could not publish this post.'}"
    return Sent(post_id, link if str(link).startswith("https://") else None, post["status"] == "sent", failed)


def numbers(post_id: str) -> tuple[Numbers, str | None]:
    """https://developers.buffer.com/guides/post-metrics.html. Buffer updates them once a day, for 30 days."""
    metrics = _query(NUMBERS, id=post_id)["post"]["metrics"]
    if not metrics:
        return Numbers(), "Buffer has no numbers for it yet. They can take a day."
    found = {metric["type"]: round(metric["value"]) for metric in metrics}
    result = Numbers(
        reach=found.get("reach"),
        views=found.get("views") or found.get("impressions"),
        likes=found.get("reactions"),
        comments=found.get("comments"),
        shares=found.get("shares"),
        saves=found.get("saves"),
    )
    # Buffer also says 0 when the platform didn't tell. Nobody can like a post that nobody saw
    if any(found.values()):
        result.reach, result.views = result.reach or None, result.views or None
    return result, None
