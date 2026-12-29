"""Client logins, the calendar and the results. A client must never see anything of another client."""

from datetime import UTC, date, datetime, timedelta

import pytest

from app import results
from app.auth import MAX_FAILURES
from app.main import app
from app.models import (
    Approval,
    AssetKind,
    BrandProfile,
    Business,
    Decision,
    FeedbackRule,
    GeneratedAsset,
    LessonCategory,
    Metric,
    Platform,
    Post,
    PostStatus,
    PostType,
    Provider,
    Publication,
    PublicationStatus,
)
from app.schemas import BrandProfileCreate

HTML = {"accept": "text/html"}
MY_PAGES = ("/my", "/my/calendar", "/my/results")


def make_business(db, name, industry="software"):
    business = Business(
        name=name, industry=industry, timezone="Asia/Kolkata", approval_mode="web",
        brand_profile=BrandProfile(**BrandProfileCreate().model_dump()),
    )  # fmt: skip
    db.add(business)
    db.commit()
    return business


def add_post(db, business, topic, days_ago=10.0, reach=None, likes=None, type=PostType.CAROUSEL, status=PostStatus.PUBLISHED, **more):
    when = datetime.now(UTC) - timedelta(days=days_ago)
    post = Post(business=business, topic=topic, type=type, scheduled_at=when, status=status, **more)
    db.add(post)
    db.flush()
    if reach is not None or likes is not None:
        db.add(Metric(post_id=post.id, platform=Platform.INSTAGRAM, day=date.today(), reach=reach, likes=likes))
    db.commit()
    return post


def make_login(client, business, name="smile@example.com"):
    page = client.post(f"/clients/{business.id}/login", data={"name": name})
    assert page.status_code == 200, page.text
    return page.text.split("Password: ")[1].split("<")[0].strip()


@pytest.fixture
def me(client, business):
    """The client of `business`, logged in with their own login."""
    password = make_login(client, business)
    client.post("/logout")
    answer = client.post("/login", data={"name": " Smile@Example.com ", "password": password})
    assert (answer.status_code, answer.headers["location"]) == (303, "/my")
    client.password = password
    return client


def test_the_password_is_shown_once_and_never_saved(client, db, business):
    password = make_login(client, business)
    assert len(password) == 19 and password not in client.get(f"/clients/{business.id}/login").text
    db.refresh(business)
    assert password not in business.login_hash and business.login_name == "smile@example.com"


def test_login_names(client, db, business):
    for wrong in ("", "ab", "two words", "<b>bold</b>"):
        assert client.post(f"/clients/{business.id}/login", data={"name": wrong}).status_code == 422
    make_login(client, business)
    other = make_business(db, "Other")
    answer = client.post(f"/clients/{other.id}/login", data={"name": "SMILE@example.com"})
    assert answer.status_code == 422 and "Another client" in answer.text


def test_a_client_only_gets_their_own_pages(me, business, db, post):
    for path in MY_PAGES:
        assert me.get(path).status_code == 200
    for route in app.routes:
        path = getattr(route, "path", "")
        if path.startswith(("/my", "/login", "/logout", "/health", "/webhook", "/approve", "/media", "/static")) or not path:
            continue
        for name in ("business_id", "post_id"):
            path = path.replace(f"{{{name}}}", "1")
        for method in route.methods:
            assert me.request(method, path).status_code == 403, f"{method} {path} is open to clients"
    for path in ("/myself", "/", "/docs", "/openapi.json", "/posts"):
        assert me.get(path).status_code == 403
        assert me.get(path, headers=HTML).headers["location"] == "/my"


def test_a_client_never_sees_another_client(me, business, db):
    other = make_business(db, "Secret Software")
    add_post(db, business, "My own topic", reach=10)
    add_post(db, other, "Hidden published topic", reach=999)
    add_post(db, other, "Hidden planned topic", days_ago=-2, status=PostStatus.PLANNED)
    asked = add_post(db, other, "Hidden waiting topic", days_ago=-2, status=PostStatus.AWAITING_APPROVAL)
    db.add_all([Approval(post=asked), FeedbackRule(business_id=other.id, category=LessonCategory.TEXT, text="Hidden lesson")])
    db.commit()
    for path in (*MY_PAGES, f"/my/calendar?business_id={other.id}", f"/my/results?business_id={other.id}"):
        page = me.get(path).text
        assert "Hidden" not in page and "Secret" not in page and "999" not in page, path
    assert "My own topic" in me.get("/my/results").text


def test_a_client_sees_no_internal_details(me, business, db):
    add_post(db, business, "Broken", days_ago=-1, status=PostStatus.PREPARE_FAILED, error="OpenAI is over its limit", notes="Private note")
    pages = "".join(me.get(path).text for path in MY_PAGES)
    assert "Broken" in pages and "OpenAI" not in pages and "Private note" not in pages and "/posts" not in pages


@pytest.mark.parametrize("change", ["new password", "removed"])
def test_an_old_login_stops_working_at_once(me, business, db, change):
    db.refresh(business)
    if change == "removed":
        business.login_name = business.login_hash = None
    else:
        business.login_hash = business.login_hash[:-1] + ("0" if business.login_hash[-1] != "0" else "1")
    db.commit()
    assert me.get("/my").headers["location"] == "/login"
    assert me.get("/my").status_code in (303, 401)
    assert me.post("/login", data={"name": "smile@example.com", "password": me.password}).status_code == 401


def test_a_client_login_never_becomes_the_admin(me, business):
    assert me.get("/businesses").status_code == 403
    me.post("/logout")
    assert me.get("/my").status_code == 401
    assert me.post("/login", data={"password": me.password}).status_code == 401  # it isn't the admin's


def test_the_admin_is_sent_to_the_admin_pages(client):
    assert client.get("/my").headers["location"] == "/posts"
    assert client.get("/posts").status_code == 200  # still logged in


def test_logging_in_as_a_client_gives_no_new_guesses(me):
    right = {"name": "smile@example.com", "password": me.password}
    for _ in range(MAX_FAILURES - 1):
        me.post("/login", data={"password": "a guess"})
        assert me.post("/login", data=right).status_code == 303
    assert me.post("/login", data={"password": "a guess"}).status_code == 401
    assert me.post("/login", data={"password": "a guess"}).status_code == 429


def test_overview(me, business, db, post):
    db.add(Approval(post=post))
    db.commit()
    page = me.get("/my")
    assert f"/approve/{post.approvals[0].token}" in page.text and "Waiting for your approval (1)" in page.text
    assert page.headers["referrer-policy"] == "no-referrer" and page.headers["cache-control"] == "no-store"


def add_slide(db, post, version, url):
    db.add(GeneratedAsset(post_id=post.id, kind=AssetKind.SLIDE, version=version, file_url=url))
    db.commit()


def test_overview_never_shows_a_newer_draft(me, business, db, post):
    done = add_post(db, business, "Whitening done", days_ago=3, reach=1234)
    for one in (post, done):
        db.add(Approval(post=one))
        add_slide(db, one, 1, f"/media/seen-{one.id}.jpg")
        add_slide(db, one, 2, f"/media/draft-{one.id}.jpg")
    page = me.get("/my").text
    assert page.count("/media/seen-") == 2 and "/media/draft-" not in page
    assert "1 post waits for your answer." in page and "Whitening done" in page and "1,234" in page


def test_coming_next_opens_only_what_the_client_was_asked_about(me, business, db):
    asked = add_post(db, business, "Approved topic", days_ago=-3, status=PostStatus.APPROVED)
    add_post(db, business, "Planned topic", days_ago=-4, status=PostStatus.PLANNED)
    db.add(Approval(post=asked, decision=Decision.APPROVED, decided_at=datetime.now(UTC)))
    db.commit()
    page = me.get("/my").text
    assert f'<a class="title" href="/approve/{asked.approvals[0].token}">Approved topic</a>' in page
    assert "<b>Planned topic</b>" in page


def test_overview_without_posts(me):
    page = me.get("/my").text
    assert "Your first posts are on their way." in page and "Nothing is planned yet." in page


def test_the_approve_page_leads_back_only_for_that_client(me, db, post):
    db.add(Approval(post=post))
    db.commit()
    link = f"/approve/{post.approvals[0].token}"
    assert 'href="/my"' in me.get(link).text
    me.post("/logout")
    assert 'href="/my"' not in me.get(link).text


def test_it_is_called_username(client, business):
    pages = client.get("/login").text + client.get(f"/clients/{business.id}/login").text
    assert pages.count(">Username</label>") == 2 and "login name" not in pages.lower()
    wrong = client.post("/login", data={"name": "nobody", "password": "wrong"})
    assert "Wrong username or password." in wrong.text


def test_calendar_uses_the_clients_clock(client, db, business):
    # 31 January, 20:00 in London is already 1 February in India
    post = add_post(db, business, "Midnight", status=PostStatus.PLANNED)
    post.scheduled_at = datetime(2027, 1, 31, 20, 0, tzinfo=UTC)
    db.commit()
    page = client.get("/calendar?month=2027-02").text
    assert "Midnight" in page and "1:30 AM" in page and "Monday 1 February" in page
    assert "Midnight" not in client.get("/calendar?month=2027-03").text
    other = make_business(db, "Other")
    assert "Midnight" not in client.get(f"/calendar?month=2027-02&business_id={other.id}").text
    for month in ("", "nonsense", "0001-01", "9999-12"):
        assert client.get(f"/calendar?month={month}").status_code == 200


def test_topics_are_compared_per_post(db, business):
    add_post(db, business, "Teeth Whitening", reach=100, likes=5)
    add_post(db, business, "teeth whitening!", reach=300)
    add_post(db, business, "Flossing", reach=250, likes=50)
    add_post(db, business, "No numbers")
    add_post(db, business, "Too old", days_ago=100, reach=9999)
    add_post(db, business, "Not online", status=PostStatus.SKIPPED)
    add_post(db, business, "Later", days_ago=-1)  # scheduled by hand
    found = results.results_of(db, business, timedelta(days=90))
    topics = results.by_topic(found, "reach")
    assert results.by_topic(found, "interactions")[0].name == "Flossing"
    whitening = next(g for g in topics if "hitening" in g.name)
    assert (whitening.reach, whitening.interactions, len(whitening.results)) == (200, 5, 2)
    assert [(g.name.lower().strip("!"), g.reach) for g in topics] == [("flossing", 250), ("teeth whitening", 200), ("no numbers", None)]


def test_platforms_are_added_and_typed_numbers_only_fill_gaps(db, business):
    post = add_post(db, business, "Gums", reach=None, likes=10)
    today = date.today()
    db.add_all([
        Metric(post_id=post.id, platform=Platform.INSTAGRAM, typed=True, day=today, reach=70, likes=1),
        Metric(post_id=post.id, platform=Platform.FACEBOOK, typed=True, day=today - timedelta(days=1), reach=5),
        Metric(post_id=post.id, platform=Platform.FACEBOOK, typed=True, day=today, reach=30, comments=2),
    ])  # fmt: skip
    db.commit()
    [result] = results.results_of(db, business, timedelta(days=90))
    assert (result.reach, result.interactions) == (100, 12)


def test_a_post_online_on_one_platform_counts(db, business):
    post = add_post(db, business, "Half", status=PostStatus.PUBLISH_FAILED)
    sent = datetime.now(UTC) - timedelta(days=2)
    db.add_all([
        Publication(post=post, platform=Platform.INSTAGRAM, provider=Provider.META, status=PublicationStatus.PUBLISHED, sent_at=sent),
        Publication(post=post, platform=Platform.FACEBOOK, status=PublicationStatus.FAILED),
    ])  # fmt: skip
    db.commit()
    [result] = results.results_of(db, business, timedelta(days=90))
    assert result.when == sent and result.is_new


def test_ideas(db, business):
    add_post(db, business, "Winner", days_ago=100, reach=500)
    add_post(db, business, "Recent winner", days_ago=100, reach=900)
    add_post(db, business, "Recent winner", days_ago=5, reach=900)
    add_post(db, business, "Why gums bleed when you brush", days_ago=-3, status=PostStatus.PLANNED)
    ideas = results.ideas_for(db, business)
    assert [i.topic for i in ideas if "reached" in i.why] == ["Winner"]
    new = [i.topic for i in ideas if "Not posted" in i.why]
    assert len(new) == results.MAX_NEW and "Why gums bleed when you brush" not in new


def test_learning(db, business):
    good, bad, waiting = (add_post(db, business, t, days_ago=40) for t in ("Good", "Bad", "Waiting"))
    when = datetime.now(UTC)
    db.add_all([
        Approval(post=good, decision=Decision.APPROVED, decided_at=when),
        Approval(post=bad, decision=Decision.DISAPPROVED, decided_at=when),
        Approval(post=bad, round=2, decision=Decision.APPROVED, decided_at=when),
        Approval(post=waiting),
    ])  # fmt: skip
    db.commit()
    [month] = results.learning(db, business)
    assert (month.posts, month.first_try, month.versions) == (2, 50, 1.5)


def test_results_page(client, db, business):
    url = f"/clients/{business.id}/results"
    assert "No posts were published" in client.get(url).text
    post = add_post(db, business, "<b>Whitening</b>", reach=1200, likes=30)
    add_post(db, business, "Reel", days_ago=1, reach=0, type=PostType.REEL)
    for query in ("", "?days=30&by=interactions", "?days=5&by=nonsense", "?days=365"):
        page = client.get(url + query)
        assert page.status_code == 200 and "1,200" in page.text and "<b>Whitening" not in page.text
    assert f"/posts/{post.id}" in page.text and "Plan it" in page.text and "Still counting" in page.text
    idea = client.get(f"/posts/new?business_id={business.id}&topic=Healthy%20snacks").text
    assert 'value="Healthy snacks"' in idea
    links = client.get("/clients").text
    assert url in links and f"/clients/{business.id}/login" in links
