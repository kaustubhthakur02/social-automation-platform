from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app.models import Business, Post, PostStatus, PostType


@pytest.fixture
def form(business):
    return {
        "business_id": str(business.id),
        "topic": " Teeth whitening ",
        "type": "carousel",
        "day": "2099-01-10",
        "clock": "18:30",
        "drive_folder": "Whitening",
        "notes": "Line 1\r\nLine 2",
    }


@pytest.fixture
def other(client):
    response = client.post("/businesses", json={"name": "Glow Salon", "industry": "salon", "timezone": "Asia/Dubai"})
    return response.json()["id"]


def test_pages_need_login(anonymous, post):
    for path in ("/posts", "/posts/new", f"/posts/{post.id}/edit"):
        assert anonymous.get(path).status_code == 401
    assert anonymous.post("/posts/new").status_code == 401
    assert anonymous.post(f"/posts/{post.id}/edit").status_code == 401


def test_add_post(client, db, business, form):
    response = client.post("/posts/new", data=form)
    assert response.status_code == 303
    assert response.headers["location"] == f"/posts?business_id={business.id}"
    post = db.scalars(select(Post)).one()
    assert post.business_id == business.id
    assert (post.topic, post.type, post.status) == ("Teeth whitening", PostType.CAROUSEL, PostStatus.PLANNED)
    assert post.scheduled_at == datetime(2099, 1, 10, 13, 0, tzinfo=UTC)  # 6:30 PM in India
    assert post.notes == "Line 1\nLine 2" and post.urgent is False
    page = client.get("/posts").text
    assert "Teeth whitening" in page and "Sat 10 Jan 2099, 6:30 PM" in page


def test_time_uses_the_chosen_clients_timezone(client, db, form, other):
    client.post("/posts/new", data=form | {"business_id": str(other), "urgent": "1"})
    post = db.scalars(select(Post)).one()
    assert post.business_id == other and post.urgent is True
    assert post.scheduled_at == datetime(2099, 1, 10, 14, 30, tzinfo=UTC)  # 6:30 PM in Dubai


def test_no_client_is_chosen_unless_you_came_from_their_list(client, business, other):
    page = client.get("/posts/new").text
    assert "Test Dental" in page and "Glow Salon" in page
    assert " selected" not in page
    assert f'value="{other}" selected' in client.get(f"/posts/new?business_id={other}").text


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"business_id": ""}, "Choose a client."),
        ({"business_id": "999999"}, "Choose a client."),
        ({"topic": "  "}, "Enter a topic."),
        ({"topic": "x" * 301}, "at most 300"),
        ({"type": "story"}, "Choose a type."),
        ({"day": "2020-01-01"}, "already passed"),
        ({"day": "soon"}, "Enter a date and a time."),
        ({"clock": ""}, "Enter a date and a time."),
    ],
)
def test_mistakes_are_explained_and_typing_is_kept(client, db, form, change, message):
    response = client.post("/posts/new", data=form | change)
    assert response.status_code == 422
    assert message in response.text and "Whitening" in response.text
    assert db.scalars(select(Post)).all() == []


def test_add_single_image_post(client, db, form):
    assert "Single image" in client.get("/posts/new").text
    client.post("/posts/new", data=form | {"type": "single"})
    assert db.scalars(select(Post)).one().type is PostType.SINGLE
    assert "Single image" in client.get("/posts").text


def test_list_filters_by_client(client, business, form, other):
    client.post("/posts/new", data=form | {"topic": "Dental topic"})
    client.post("/posts/new", data=form | {"topic": "Salon topic", "business_id": str(other)})
    everyone = client.get("/posts?business_id=").text
    assert "Dental topic" in everyone and "Salon topic" in everyone
    salon = client.get(f"/posts?business_id={other}").text
    assert "Salon topic" in salon and "Dental topic" not in salon


def test_edit_post(client, db, form, other):
    client.post("/posts/new", data=form)
    post = db.scalars(select(Post)).one()
    post.status, post.error = PostStatus.INPUT_ERROR, "Folder is empty"
    db.commit()
    url = f"/posts/{post.id}/edit"
    page = client.get(url).text
    assert 'value="2099-01-10"' in page and 'value="18:30"' in page and "Folder is empty" in page

    assert client.post(url, data=form | {"topic": "New", "business_id": str(other)}).status_code == 303
    db.expire_all()
    assert (post.topic, post.business_id, post.status, post.error) == ("New", other, PostStatus.PLANNED, None)


def test_post_being_made_cannot_be_edited(client, db, post, form):
    assert post.status is PostStatus.AWAITING_APPROVAL
    assert client.get(f"/posts/{post.id}/edit").status_code == 409
    assert client.post(f"/posts/{post.id}/edit", data=form | {"topic": "New"}).status_code == 409
    assert f"/posts/{post.id}/edit" not in client.get("/posts").text
    db.expire_all()
    assert post.topic == "Teeth whitening"


def test_missing_post(client):
    assert client.get("/posts/999999/edit").status_code == 404


def test_form_without_any_clients(client, db):
    assert db.scalars(select(Business)).all() == []
    assert "no clients yet" in client.get("/posts/new").text


def test_html_is_escaped(client, form):
    client.post("/posts/new", data=form | {"topic": "<script>alert(1)</script>"})
    page = client.get("/posts").text
    assert "<script>alert" not in page and "&lt;script&gt;" in page
