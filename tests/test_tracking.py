"""The numbers of published posts, with a fake Meta and a fake Buffer."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from app import buffer, tracking
from app.config import settings
from app.insights import Numbers
from app.models import (
    Metric,
    Platform,
    PostStatus,
    PostType,
    Provider,
    Publication,
    PublicationStatus,
)
from app.tracking import fetch_numbers, newest

IG, FB = Platform.INSTAGRAM, Platform.FACEBOOK
REFUSED = {"error": {"code": 10, "message": "Application does not have permission for this action"}}


@pytest.fixture
def answers(monkeypatch):
    """What each part of a request gets back. Everything else is refused, like a missing permission."""
    answers, asked = {}, []

    def request(method, url, headers=None, params=None, json=None, **rest):
        assert method == "GET" or json, "only reads"
        what = f"{url} {params or json}"
        assert "secret" not in what
        asked.append(what)
        for part, answer in answers.items():
            if part in what:
                if isinstance(answer, Exception):
                    raise answer
                return httpx.Response(200, json=answer)
        return httpx.Response(400, json=REFUSED)

    monkeypatch.setattr(httpx, "request", request)
    for name in ("buffer_api_key", "ig_access_token", "fb_page_access_token"):
        monkeypatch.setattr(settings, name, "secret")
    monkeypatch.setattr(settings, "ig_user_id", "ig1")
    monkeypatch.setattr(settings, "fb_page_id", "page1")
    answers["access_token"] = {"access_token": "secret"}
    answers["asked"] = asked
    del answers["asked"]
    request.asked = asked
    return answers


def published(db, post, platform=IG, provider=Provider.META, days_ago=1, external_id="m1"):
    when = datetime.now(UTC) - timedelta(days=days_ago)
    post.status, post.scheduled_at = PostStatus.PUBLISHED, when
    publication = Publication(
        post=post, platform=platform, provider=provider, status=PublicationStatus.PUBLISHED,
        external_id=external_id, sent_at=when, published_at=when,
    )  # fmt: skip
    db.add(publication)
    db.commit()
    return publication


def insight(**values):
    return {"data": [{"name": name, "values": [{"value": value}]} for name, value in values.items()]}


def rows(db):
    return list(db.scalars(select(Metric).order_by(Metric.id)))


def test_instagram(db, post, answers):
    publication = published(db, post)
    answers["like_count"] = {"like_count": 12, "comments_count": 0}
    answers["m1/insights"] = insight(reach=300, views=450, saved=4, shares=2)
    fetch_numbers(db)
    fetch_numbers(db)  # once a day
    [row] = rows(db)
    assert tracking.numbers_of(row) == Numbers(300, 450, 12, 0, 2, 4)
    assert not row.typed and publication.track_error is None


def test_likes_are_saved_when_reach_is_refused(db, post, answers):
    publication = published(db, post)
    answers["like_count"] = {"like_count": 1, "comments_count": 0}
    fetch_numbers(db)
    [row] = rows(db)
    assert (row.likes, row.comments, row.reach) == (1, 0, None)
    assert "permission" in publication.track_error


def test_facebook(db, post, answers):
    published(db, post, FB)
    answers["reactions"] = {"reactions": {"summary": {"total_count": 5}}}
    answers["comments"] = {"comments": {"summary": {"total_count": 1}}}
    answers["shares"] = {"id": "m1"}  # left out when there are none
    answers["m1/insights"] = insight(post_total_media_view_unique=80, post_media_view=95)
    fetch_numbers(db)
    assert tracking.numbers_of(rows(db)[0]) == Numbers(80, 95, 5, 1)


def test_facebook_reel(db, post, answers):
    published(db, post, FB)
    post.type = PostType.REEL
    db.commit()
    answers["likes"] = {"likes": {"summary": {"total_count": 7}}}
    answers["blue_reels"] = insight(blue_reels_play_count=200)
    answers["social_actions"] = insight(post_video_social_actions={"COMMENT": 1, "SHARE": 3})
    fetch_numbers(db)
    assert tracking.numbers_of(rows(db)[0]) == Numbers(views=200, likes=7, shares=3)


def test_everything_refused_saves_nothing(db, post, answers):
    publication = published(db, post, FB)
    fetch_numbers(db)
    assert rows(db) == [] and "permission" in publication.track_error


def metrics(**values):
    return {"data": {"post": {"metrics": [{"type": name, "value": float(value)} for name, value in values.items()] or None}}}


def test_buffer(db, post, answers):
    publication = published(db, post, provider=Provider.BUFFER)
    answers["Numbers"] = metrics()
    fetch_numbers(db)
    assert rows(db) == [] and "no numbers" in publication.track_error

    answers["Numbers"] = metrics(reactions=9, comments=2, reach=0, views=50, saves=1, shares=0, engagementRate=4.5)
    fetch_numbers(db)
    # Nobody can like what nobody saw, so this 0 means unknown
    assert tracking.numbers_of(rows(db)[0]) == Numbers(None, 50, 9, 2, 0, 1)
    assert publication.track_error is None


def test_buffer_zero_is_zero_for_a_post_without_any_reaction(answers):
    answers["Numbers"] = metrics(reactions=0, reach=0)
    assert buffer.numbers("b1")[0] == Numbers(reach=0, likes=0)


def test_one_bad_post_does_not_stop_the_others(db, business, post, answers):
    from app.models import Post

    bad = published(db, post, external_id="bad")
    other = Post(business=business, topic="Gums", type=PostType.SINGLE)
    published(db, other, external_id="good")
    answers["graph.facebook.com/v23.0/bad"] = httpx.ConnectError("down")
    answers["like_count"] = {"like_count": 3, "comments_count": 1}
    fetch_numbers(db)
    assert [row.post_id for row in rows(db)] == [other.id]
    assert "could not be reached" in bad.track_error
    del answers["graph.facebook.com/v23.0/bad"]
    fetch_numbers(db)  # a later run on the same day
    assert len(rows(db)) == 2


def test_old_posts_and_posts_by_hand_are_not_asked_for(db, post, answers):
    published(db, post, days_ago=31)
    published(db, post, FB, external_id=None)
    fetch_numbers(db)
    assert httpx.request.asked == [] and rows(db) == []


def test_a_number_that_disappears_keeps_its_last_value(db, post, answers):
    published(db, post)
    db.add(Metric(post_id=post.id, platform=IG, day=datetime.now(UTC).date() - timedelta(days=3), reach=300, likes=2))
    db.commit()
    answers["like_count"] = {"like_count": 5, "comments_count": 1}
    fetch_numbers(db)
    assert newest(db, [post.id])[post.id, IG, False] == Numbers(reach=300, likes=5, comments=1)


def test_type_numbers_by_hand(client, db, post):
    url = f"/posts/{post.id}"
    assert client.post(f"{url}/numbers", data={"instagram_reach": "5"}).status_code == 409  # not online yet
    post.status, post.scheduled_at = PostStatus.PUBLISHED, datetime.now(UTC) - timedelta(days=1)
    db.commit()
    assert "Save numbers" in client.get(url).text

    assert client.post(f"{url}/numbers", data={"instagram_reach": "1,250", "instagram_likes": "0"}).status_code == 303
    assert newest(db, [post.id]) == {(post.id, IG, True): Numbers(reach=1250, likes=0)}
    assert 'value="1250"' in client.get(url).text

    for wrong in ("-1", "many", "1.5", "99999999999"):
        assert client.post(f"{url}/numbers", data={"facebook_likes": wrong}).status_code == 422
    client.post(f"{url}/numbers", data={"instagram_likes": "3"})  # the same day, so it is replaced
    assert [tracking.numbers_of(row) for row in rows(db)] == [Numbers(likes=3)]
    client.post(f"{url}/numbers", data={})
    assert rows(db) == []


def test_fetched_numbers_have_no_box(client, db, post):
    published(db, post)
    today = datetime.now(UTC).date()
    db.add_all([
        Metric(post_id=post.id, platform=IG, day=today, likes=7),
        Metric(post_id=post.id, platform=IG, day=today, reach=70, likes=1, typed=True),
    ])  # fmt: skip
    db.commit()
    page = client.get(f"/posts/{post.id}").text
    assert '<input name="instagram_likes"' not in page and '<input name="instagram_reach" value="70"' in page
