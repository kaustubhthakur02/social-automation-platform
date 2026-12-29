"""Reads the numbers of published posts from Meta: people reached, likes, comments. It never changes anything there.

Each group of numbers needs its own permission, so they are asked for separately: what we may see is still
saved when the rest is refused. App Review decides about instagram_manage_insights, read_insights and
pages_read_user_content.
"""

from dataclasses import astuple, dataclass, fields

from app.config import settings
from app.publisher import PublishError, TryAgain, _call, _instagram_token, _page_token


@dataclass
class Numbers:
    """Totals since the post was published. None means unknown, which is not 0."""

    reach: int | None = None
    views: int | None = None
    likes: int | None = None
    comments: int | None = None
    shares: int | None = None
    saves: int | None = None

    @property
    def interactions(self) -> int | None:
        return total([self.likes, self.comments, self.shares, self.saves])

    @property
    def known(self) -> bool:
        return any(value is not None for value in astuple(self))

    def or_else(self, other: "Numbers | None") -> "Numbers":
        """The other's number where ours is unknown."""
        if other is None:
            return self
        pairs = zip(astuple(self), astuple(other), strict=True)
        return Numbers(*(mine if mine is not None else theirs for mine, theirs in pairs))


FIELDS = [field.name for field in fields(Numbers)]


def total(values) -> int | None:
    known = [value for value in values if value is not None]
    return sum(known) if known else None


def _summary(data: dict, name: str) -> int | None:
    return ((data.get(name) or {}).get("summary") or {}).get("total_count")


def _insight(path: str, token: str, metrics: str, **params) -> dict:
    """The value of each metric. Meta leaves out the ones it doesn't know."""
    values = {}
    for item in _call("GET", path, token, metric=metrics, **params).get("data") or []:
        first = (item.get("values") or [item.get("total_value") or {}])[0]
        values[item.get("name")] = first.get("value")
    return values


def _collect(*questions) -> tuple[Numbers, str | None]:
    """Ask each question. Also returns why numbers are missing, for the admin."""
    found, problems = {}, []
    for question in questions:
        try:
            answer = question()
        except TryAgain:
            raise
        except PublishError as error:
            problems.append(str(error))
        else:
            found |= {name: value for name, value in answer.items() if isinstance(value, int)}
    return Numbers(**found), "\n".join(dict.fromkeys(problems)) or None


def instagram(media_id: str) -> tuple[Numbers, str | None]:
    """https://developers.facebook.com/docs/instagram-platform/reference/instagram-media/insights"""
    token = _instagram_token(settings.ig_user_id)

    def likes_and_comments() -> dict:
        data = _call("GET", media_id, token, fields="like_count,comments_count")
        return {"likes": data.get("like_count"), "comments": data.get("comments_count")}

    def the_rest() -> dict:
        data = _insight(f"{media_id}/insights", token, "reach,views,saved,shares")
        return {"reach": data.get("reach"), "views": data.get("views"), "saves": data.get("saved"), "shares": data.get("shares")}

    return _collect(likes_and_comments, the_rest)


def _count(post_id: str, token: str, edge: str, name: str):
    return lambda: {name: _summary(_call("GET", post_id, token, fields=f"{edge}.limit(0).summary(total_count)"), edge)}


def facebook(post_id: str) -> tuple[Numbers, str | None]:
    """https://developers.facebook.com/docs/graph-api/reference/insights/"""
    token = _page_token(settings.fb_page_id)

    def shares() -> dict:
        return {"shares": (_call("GET", post_id, token, fields="shares").get("shares") or {}).get("count")}

    def seen() -> dict:
        data = _insight(f"{post_id}/insights", token, "post_total_media_view_unique,post_media_view", period="lifetime")
        return {"reach": data.get("post_total_media_view_unique"), "views": data.get("post_media_view")}

    return _collect(_count(post_id, token, "reactions", "likes"), _count(post_id, token, "comments", "comments"), shares, seen)


def facebook_reel(video_id: str) -> tuple[Numbers, str | None]:
    """https://developers.facebook.com/docs/graph-api/reference/video/video_insights/"""
    token = _page_token(settings.fb_page_id)

    def metric(name: str):
        return lambda: _insight(f"{video_id}/video_insights", token, name, period="lifetime").get(name)

    def shares() -> dict:
        actions = metric("post_video_social_actions")()
        return {"shares": actions.get("SHARE") if isinstance(actions, dict) else None}

    return _collect(
        _count(video_id, token, "likes", "likes"),
        _count(video_id, token, "comments", "comments"),
        lambda: {"views": metric("blue_reels_play_count")()},
        lambda: {"reach": metric("post_impressions_unique")()},
        shares,
    )
