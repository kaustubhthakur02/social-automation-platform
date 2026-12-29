"""Publishing with a fake Meta and a fake Buffer. No test reaches the internet."""

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select
from test_approvals import add_version
from test_content import picture

from app import publisher, publishing
from app.config import settings
from app.images import store
from app.models import (
    Approval,
    AssetKind,
    Business,
    Decision,
    Platform,
    PostStatus,
    Provider,
    PublicationStatus,
    SocialAccount,
)
from app.publishing import publish_due

IG, FB = Platform.INSTAGRAM, Platform.FACEBOOK
CHANNELS = [
    {"id": "c-ig", "name": "smile", "displayName": "Smile", "service": "instagram", "type": "business"},
    {"id": "c-fb", "name": "Smile Page", "displayName": None, "service": "facebook", "type": "page"},
    {"id": "c-me", "name": "me", "displayName": "Me", "service": "instagram", "type": "profile"},
    {"id": "c-group", "name": "g", "displayName": "Group", "service": "facebook", "type": "group"},
    {"id": "c-x", "name": "x", "displayName": "X", "service": "twitter", "type": "profile"},
]


class Internet:
    """Answers like Meta and Buffer. fail maps a part of a request to what happens instead."""

    def __init__(self):
        self.requests, self.fail, self.published = [], {}, []
        self.buffer_status, self.locked = "sending", False

    def request(self, method, url, headers=None, data=None, params=None, json=None, content=None, timeout=None):
        assert "token" not in url and headers["Authorization"].startswith("Bearer ")
        what = f"{method} {url} {data or ''} {params or ''} {json or ''}"
        self.requests.append(what)
        for part, answer in self.fail.items():
            if part in what:
                if isinstance(answer, Exception):
                    raise answer
                return answer
        if url.startswith("https://graph"):
            return httpx.Response(200, json=self.meta(url.split("v23.0/")[1], data, params))
        if "uploads" in url:
            return httpx.Response(201, json={"id": f"asset-{len(content)}", "status": "ready"})
        return httpx.Response(200, json={"data": self.buffer(json["query"], json["variables"])})

    def meta(self, path, data, params):
        if params:
            field = params["fields"]
            return {field: {"status_code": "FINISHED", "access_token": "page"}.get(field, f"https://x.test/{path}")}
        if path.endswith(("media_publish", "feed")) or data.get("published") == "true":
            self.published.append((path, data))
        return {"id": f"id{len(self.requests)}"}

    def buffer(self, query, variables):
        if "organizations" in query:
            return {"account": {"organizations": [{"id": "org"}]}}
        extra = {"organizationId": "org", "isDisconnected": False, "isLocked": self.locked}
        if "channels(" in query:
            return {"channels": [c | extra for c in CHANNELS]}
        if "channel(" in query:
            return {"channel": next(c | extra for c in CHANNELS if c["id"] == variables["id"])}
        if "createPost" in query:
            self.published.append((variables["input"]["channelId"], variables["input"]))
            return {"createPost": {"post": {"id": f"b-{variables['input']['channelId']}"}}}
        error = {"message": "Wrong shape"} if self.buffer_status == "error" else None
        link = "https://insta.test/p/1" if self.buffer_status == "sent" else None
        return {"post": {"status": self.buffer_status, "externalLink": link, "error": error}}


@pytest.fixture(autouse=True)
def internet(monkeypatch):
    internet = Internet()
    monkeypatch.setattr(httpx, "request", internet.request)
    monkeypatch.setattr(publisher.time, "sleep", lambda seconds: None)
    for name in ("buffer_api_key", "ig_access_token", "fb_page_access_token"):
        monkeypatch.setattr(settings, name, "secret")
    monkeypatch.setattr(settings, "ig_user_id", "ig1")
    monkeypatch.setattr(settings, "fb_page_id", "fb1")
    monkeypatch.setattr(settings, "public_url", "https://social.test/")
    return internet


def connect(db, business, provider, *platforms):
    ids = {(Provider.META, IG): "ig1", (Provider.META, FB): "fb1", (Provider.BUFFER, IG): "c-ig", (Provider.BUFFER, FB): "c-fb"}
    old = datetime.now(UTC) - timedelta(days=30)
    for platform in platforms:
        account = SocialAccount(
            business=business, platform=platform, provider=provider, external_id=ids[provider, platform], name="Smile", created_at=old
        )
        db.add(account)
    db.commit()


@pytest.fixture
def ready(db, post):
    """Approved, checked, and its posting time was a minute ago."""
    add_version(db, post, 1)
    slides = [a for a in post.assets if a.kind == AssetKind.SLIDE]
    for asset, url in zip(slides, store([("1.png", picture(color="red")), ("2.png", picture(color="blue"))]), strict=True):
        asset.file_url = url
    next(a for a in post.assets if a.kind == AssetKind.FACEBOOK_CAPTION).text = "For Facebook"
    db.add(Approval(post=post, decision=Decision.APPROVED, decided_at=datetime.now(UTC)))
    post.status, post.scheduled_at = PostStatus.READY, datetime.now(UTC) - timedelta(minutes=1)
    db.commit()
    return post


def run(db, post, times=1):
    """times: each later run is after the waiting time of a retry."""
    for n in range(times):
        if n:
            for publication in post.publications:
                publication.try_at = datetime.now(UTC)
            db.commit()
        publish_due(db)
        db.expire_all()
    return {p.platform: p for p in post.publications}


def test_carousel_through_our_own_app(db, ready, internet):
    connect(db, ready.business, Provider.META, IG, FB)
    done = run(db, ready, times=3)
    assert ready.status is PostStatus.PUBLISHED and ready.error is None
    assert [path for path, _ in internet.published] == ["ig1/media_publish", "fb1/feed"]  # each only once
    carousel = next(r for r in internet.requests if "CAROUSEL" in r)
    assert "Smile more" in carousel and "'children': 'id1,id3'" in carousel
    slides = [r for r in internet.requests if "is_carousel_item" in r]
    assert len(slides) == 2 and "https://social.test/media/" in slides[0]
    facebook = internet.published[1][1]
    assert facebook["message"] == "For Facebook"
    assert "media_fbid" in json.loads(facebook["attached_media[0]"]) and "attached_media[1]" in facebook
    assert done[IG].link.startswith("https://x.test/") and done[FB].link and done[IG].published_at


def test_single_image_through_our_own_app(db, ready, internet):
    db.delete(next(a for a in ready.assets if a.kind == AssetKind.SLIDE and a.position == 2))
    connect(db, ready.business, Provider.META, IG, FB)
    run(db, ready)
    assert ready.status is PostStatus.PUBLISHED
    assert [path for path, _ in internet.published] == ["ig1/media_publish", "fb1/photos"]
    assert not any("CAROUSEL" in r for r in internet.requests)


def test_through_buffer(client, db, ready, internet):
    connect(db, ready.business, Provider.BUFFER, IG, FB)
    done = run(db, ready)
    assert ready.status is PostStatus.PUBLISHING
    assert {p.status for p in done.values()} == {PublicationStatus.PROCESSING}
    posts = dict(internet.published)
    assert posts["c-ig"]["metadata"] == {"instagram": {"type": "post", "shouldShareToFeed": True}}
    assert posts["c-fb"]["metadata"] == {"facebook": {"type": "post"}} and posts["c-fb"]["text"] == "For Facebook"
    assert posts["c-ig"]["mode"] == "shareNow" and len(posts["c-ig"]["assets"]) == 2
    internet.buffer_status = "sent"
    done = run(db, ready)
    assert ready.status is PostStatus.PUBLISHED and len(internet.published) == 2
    assert done[IG].link == "https://insta.test/p/1"
    assert "https://insta.test/p/1" in client.get(f"/posts/{ready.id}").text


def test_buffer_could_not_publish(db, ready, internet):
    connect(db, ready.business, Provider.BUFFER, IG)
    run(db, ready)
    internet.buffer_status = "error"
    done = run(db, ready)
    assert done[IG].status is PublicationStatus.FAILED and "Wrong shape" in ready.error
    assert ready.status is PostStatus.PUBLISH_FAILED


def test_a_broken_key_does_not_look_like_a_failed_post(db, ready, internet):
    connect(db, ready.business, Provider.BUFFER, IG)
    run(db, ready)
    error = {"message": "Not authorized", "extensions": {"code": "UNAUTHORIZED"}}
    internet.fail["query Check"] = httpx.Response(200, json={"data": None, "errors": [error]})
    done = run(db, ready)
    assert done[IG].status is PublicationStatus.PROCESSING
    done[IG].sent_at -= timedelta(hours=2)
    db.commit()
    done = run(db, ready)
    assert done[IG].status is PublicationStatus.UNSURE and "Not authorized" in ready.error


def test_only_the_failed_platform_is_tried_again(client, db, ready, internet):
    connect(db, ready.business, Provider.META, IG, FB)
    internet.fail["fb1/photos"] = httpx.Response(400, json={"error": {"code": 190, "message": "Token expired"}})
    done = run(db, ready)
    assert done[IG].status is PublicationStatus.PUBLISHED and done[FB].status is PublicationStatus.FAILED
    assert ready.status is PostStatus.PUBLISH_FAILED and "Token expired" in ready.error
    assert "Token expired" in client.get("/posts").text  # in "Needs you"
    run(db, ready, times=3)
    assert len(internet.published) == 1  # never by itself
    internet.fail.clear()
    url = f"/posts/{ready.id}/publications"
    assert client.post(f"{url}/{done[IG].id}/try-again").status_code == 409  # it is online
    assert client.post(f"{url}/{done[FB].id}/try-again").status_code == 303
    assert client.post(f"{url}/{done[FB].id}/try-again").status_code == 409  # clicked twice
    run(db, ready)
    assert ready.status is PostStatus.PUBLISHED
    assert [path for path, _ in internet.published] == ["ig1/media_publish", "fb1/feed"]


@pytest.mark.parametrize(
    ("provider", "last_step"), [(Provider.META, "media_publish"), (Provider.BUFFER, "createPost")]
)
@pytest.mark.parametrize("problem", [httpx.ReadTimeout("slow"), httpx.Response(502, text="Bad gateway")])
def test_never_repeats_when_it_may_be_online(client, db, ready, internet, provider, last_step, problem):
    connect(db, ready.business, provider, IG)
    internet.fail[last_step] = problem
    done = run(db, ready, times=3)
    assert sum(last_step in r for r in internet.requests) == 1
    assert done[IG].status is PublicationStatus.UNSURE and ready.status is PostStatus.PUBLISH_FAILED
    assert "Look at the account first" in client.get(f"/posts/{ready.id}").text
    url = f"/posts/{ready.id}/publications/{done[IG].id}/online"
    assert client.post(url, data={"link": "javascript:alert(1)"}).status_code == 409
    assert client.post(url, data={"link": "https://www.instagram.com/p/x/"}).status_code == 303
    db.expire_all()
    assert ready.status is PostStatus.PUBLISHED


def test_meta_unknown_error_on_the_last_step_is_not_repeated(db, ready, internet):
    connect(db, ready.business, Provider.META, IG)
    internet.fail["media_publish"] = httpx.Response(500, json={"error": {"code": 1, "message": "Unknown"}})
    assert run(db, ready, times=2)[IG].status is PublicationStatus.UNSURE


@pytest.mark.parametrize("problem", [httpx.ConnectError("no internet"), httpx.Response(503, text="busy")])
def test_problems_before_the_last_step_are_tried_three_times(db, ready, internet, problem):
    connect(db, ready.business, Provider.META, IG)
    internet.fail["ig1/media "] = problem
    done = run(db, ready)
    assert done[IG].status is PublicationStatus.PENDING and ready.status is PostStatus.PUBLISHING
    tries = len(internet.requests)
    publish_due(db)  # too early
    assert len(internet.requests) == tries
    done = run(db, ready, times=6)
    assert done[IG].status is PublicationStatus.FAILED and done[IG].tries == 3
    assert internet.published == []


def test_a_short_problem_solves_itself(db, ready, internet):
    connect(db, ready.business, Provider.BUFFER, IG)
    internet.fail["createPost"] = httpx.Response(429, json={"errors": [{"message": "Too many"}]})
    assert run(db, ready)[IG].status is PublicationStatus.PENDING
    internet.fail.clear()
    run(db, ready, times=2)
    assert len(internet.published) == 1


def test_link_problem_after_publishing_is_not_a_failure(db, ready, internet):
    connect(db, ready.business, Provider.META, IG)
    internet.fail["permalink"] = httpx.ReadTimeout("slow")
    done = run(db, ready)
    assert ready.status is PostStatus.PUBLISHED and done[IG].link is None


def test_worker_stopped_in_the_middle(db, ready, internet, monkeypatch):
    connect(db, ready.business, Provider.META, IG)

    def die(*args):
        raise SystemExit

    with monkeypatch.context() as patch:
        patch.setattr(publishing, "call", die)
        with pytest.raises(SystemExit):
            publish_due(db)
    db.rollback()
    done = run(db, ready)
    assert done[IG].status is PublicationStatus.SENDING  # it may still be running
    done[IG].sent_at -= timedelta(minutes=20)
    db.commit()
    assert run(db, ready)[IG].status is PublicationStatus.UNSURE and internet.published == []


def test_nothing_without_approval(db, ready, internet):
    connect(db, ready.business, Provider.META, IG)
    ready.approvals[0].decision = Decision.DISAPPROVED
    db.commit()
    run(db, ready)
    assert internet.requests == [] and "no approval" in ready.error


@pytest.mark.parametrize("status", sorted(set(PostStatus) - {PostStatus.READY}))
def test_only_ready_posts(db, ready, internet, status):
    connect(db, ready.business, Provider.META, IG)
    ready.status = status
    db.commit()
    assert run(db, ready) == {} and internet.requests == []


def test_not_before_its_time(db, ready, internet):
    connect(db, ready.business, Provider.META, IG)
    ready.scheduled_at = datetime.now(UTC) + timedelta(minutes=1)
    db.commit()
    assert run(db, ready) == {} and ready.status is PostStatus.READY


def test_missed_posting_time_waits_for_a_person(client, db, ready, internet):
    connect(db, ready.business, Provider.META, IG)
    ready.scheduled_at = datetime.now(UTC) - timedelta(hours=3)
    db.commit()
    done = run(db, ready)
    assert internet.requests == [] and "time was missed" in ready.error
    client.post(f"/posts/{ready.id}/publications/{done[IG].id}/try-again")
    run(db, ready)
    assert ready.status is PostStatus.PUBLISHED


def test_posts_from_before_the_account_was_connected_are_left_alone(db, ready, internet):
    connect(db, ready.business, Provider.META, IG)
    ready.business.accounts[0].created_at = datetime.now(UTC)
    db.commit()
    assert run(db, ready) == {} and ready.status is PostStatus.READY and internet.requests == []


def test_by_hand_stop_and_resume(client, db, ready, internet):
    connect(db, ready.business, Provider.META, IG)
    ready.scheduled_at = datetime.now(UTC) + timedelta(days=1)
    db.commit()
    url = f"/posts/{ready.id}"
    assert "Published automatically" in client.get(url).text
    client.post(f"{url}/stop")
    db.expire_all()
    assert ready.status is PostStatus.SKIPPED and "Publish it after all" in client.get(url).text
    client.post(f"{url}/resume")
    db.expire_all()
    assert ready.status is PostStatus.APPROVED
    client.post(f"{url}/posted")
    db.expire_all()
    assert ready.status is PostStatus.PUBLISHED
    assert client.post(f"{url}/stop").status_code == 409
    ready.scheduled_at = datetime.now(UTC) - timedelta(minutes=1)
    db.commit()
    assert run(db, ready) == {} and internet.requests == []


def test_meta_needs_the_server(db, ready, internet, monkeypatch):
    connect(db, ready.business, Provider.META, IG)
    monkeypatch.setattr(settings, "public_url", "http://127.0.0.1:8000")
    run(db, ready)
    assert "from the server" in ready.error and internet.requests == []


def test_locked_buffer_channel(db, ready, internet):
    connect(db, ready.business, Provider.BUFFER, IG)
    internet.locked = True
    run(db, ready)
    assert "locked in Buffer" in ready.error and internet.published == []


def test_connect_accounts(client, db, business, internet):
    url = f"/clients/{business.id}/accounts"
    page = client.get(url).text
    assert "Smile Page" in page and "Group" not in page and "buffer:c-me" not in page and "KriyoLabs (our Meta app)" in page
    form = {"instagram": "buffer:c-ig", "facebook": "buffer:c-fb"}
    assert client.post(url, data=form).status_code == 303
    db.expire_all()
    assert [(a.platform, a.external_id, a.name) for a in business.accounts] == [(IG, "c-ig", "Smile"), (FB, "c-fb", "Smile Page")]

    # Buffer is down: the page works, and saving keeps the accounts
    internet.fail["organizations"] = httpx.ConnectError("no")
    page = client.get(url).text
    assert "could not be reached" in page and 'value="buffer:c-ig" selected' in page
    assert client.post(url, data=form | {"facebook": ""}).status_code == 303
    db.expire_all()
    assert [a.platform for a in business.accounts] == [IG]


def test_an_account_belongs_to_one_client(client, db, business):
    connect(db, business, Provider.BUFFER, IG)
    other = client.post("/businesses", json={"name": "Glow Salon", "industry": "salon"}).json()["id"]
    response = client.post(f"/clients/{other}/accounts", data={"instagram": "buffer:c-ig"})
    assert response.status_code == 422 and "already belongs to Test Dental" in response.text
    assert client.post(f"/clients/{other}/accounts", data={"instagram": "buffer:c-fb"}).status_code == 422
    db.expire_all()
    assert db.scalar(select(Business).where(Business.id == other)).accounts == []


def test_publishing_needs_login(anonymous, business, post):
    assert anonymous.get(f"/clients/{business.id}/accounts").status_code == 401
    for action in ("posted", "stop", "resume", "publications/1/try-again", "publications/1/online"):
        assert anonymous.post(f"/posts/{post.id}/{action}").status_code == 401
