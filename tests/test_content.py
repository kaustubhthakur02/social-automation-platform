import io
from datetime import UTC, datetime

import pytest
from PIL import Image
from sqlalchemy import select

from app import images
from app.config import settings
from app.models import (
    Approval,
    AssetKind,
    Decision,
    GeneratedAsset,
    PostStatus,
    PostType,
)


def picture(width=1080, height=1350, color="red", format="PNG", mode="RGB", **options) -> bytes:
    file = io.BytesIO()
    Image.new(mode, (width, height), color).save(file, format, **options)
    return file.getvalue()


@pytest.fixture
def planned(db, post):
    post.status = PostStatus.PLANNED
    db.commit()
    return post


def save(client, db, post, files=(), instagram="Hello #Smile", facebook=""):
    url, data = f"/posts/{post.id}/content", {"instagram": instagram, "facebook": facebook}
    if files:
        response = client.post(url, data=data, files=[("images", file) for file in files])
    else:
        # Written out because httpx can't send what browsers send when no file is chosen: filename=""
        parts = [f'form-data; name="{name}"\r\n\r\n{value}' for name, value in data.items()]
        parts.append('form-data; name="images"; filename=""\r\nContent-Type: application/octet-stream\r\n\r\n')
        body = "".join(f"--XX\r\nContent-Disposition: {part}\r\n" for part in parts) + "--XX--\r\n"
        response = client.post(
            url, content=body.encode(), headers={"Content-Type": "multipart/form-data; boundary=XX"}
        )
    db.expire_all()
    return response


def two(first="red", second="blue"):
    return [("slide_1.png", picture(color=first)), ("slide_2.png", picture(color=second))]


def assets(db, kind, version=1):
    query = select(GeneratedAsset).where(GeneratedAsset.kind == kind, GeneratedAsset.version == version)
    return [a.file_url or a.text for a in db.scalars(query.order_by(GeneratedAsset.position))]


def test_upload_ask_and_approve(client, db, planned):
    assert save(client, db, planned, two()).status_code == 303
    assert planned.status is PostStatus.PREPARED
    assert assets(db, AssetKind.FACEBOOK_CAPTION) == ["Hello #Smile"]  # empty means the same as Instagram
    assert "Ask for approval" in client.get(f"/posts/{planned.id}").text

    assert client.post(f"/posts/{planned.id}/ask").status_code == 303
    db.expire_all()
    token = planned.approvals[0].token
    page = client.get(f"/posts/{planned.id}")
    assert planned.status is PostStatus.AWAITING_APPROVAL
    assert f"/approve/{token}" in page.text and "only on this laptop" in page.text
    assert page.headers["cache-control"] == "no-store"

    client.cookies.clear()  # the approver isn't logged in
    approve_page = client.get(f"/approve/{token}").text
    urls = assets(db, AssetKind.SLIDE)
    assert len(urls) == 2 and all(url in approve_page for url in urls)
    image = client.get(urls[0])
    assert image.status_code == 200 and image.headers["content-type"] == "image/jpeg"
    client.post(f"/approve/{token}", data={"decision": "approved"})
    db.expire_all()
    assert planned.status is PostStatus.APPROVED


def test_slides_follow_the_file_names(client, db, planned, media_folder):
    colors = {"slide_10.png": "blue", "slide_2.png": "lime", "slide_1.png": "red"}
    save(client, db, planned, [(name, picture(color=color)) for name, color in colors.items()])
    found = [Image.open(media_folder / url.rsplit("/")[-1]).getpixel((5, 5)) for url in assets(db, AssetKind.SLIDE)]
    assert [max(range(3), key=pixel.__getitem__) for pixel in found] == [0, 1, 2]


def test_captions_can_change_without_new_images(client, db, planned):
    save(client, db, planned, two())
    before = assets(db, AssetKind.SLIDE)
    save(client, db, planned, instagram="New\r\nline", facebook="Other")
    assert assets(db, AssetKind.SLIDE) == before and planned.status is PostStatus.PREPARED
    assert assets(db, AssetKind.INSTAGRAM_CAPTION) == ["New\nline"]
    assert assets(db, AssetKind.FACEBOOK_CAPTION) == ["Other"]


def test_half_finished_content_is_not_ready(client, db, planned):
    save(client, db, planned, instagram="Only a caption")
    assert planned.status is PostStatus.PLANNED
    assert client.post(f"/posts/{planned.id}/ask").status_code == 409
    save(client, db, planned, two(), instagram="")
    assert planned.status is PostStatus.PLANNED


def test_remake_keeps_the_version_the_client_saw(client, db, planned):
    save(client, db, planned, two())
    client.post(f"/posts/{planned.id}/ask")
    db.expire_all()
    client.post(f"/approve/{planned.approvals[0].token}", data={"decision": "disapproved", "comment": "Shorter text"})
    page = client.get(f"/posts/{planned.id}").text
    assert "Shorter text" in page and "Hello #Smile" in page

    old = assets(db, AssetKind.SLIDE)
    save(client, db, planned, instagram="Short")
    assert planned.status is PostStatus.PREPARED
    assert assets(db, AssetKind.INSTAGRAM_CAPTION, 1) == ["Hello #Smile"]
    assert assets(db, AssetKind.INSTAGRAM_CAPTION, 2) == ["Short"] and assets(db, AssetKind.SLIDE, 2) == old
    client.post(f"/posts/{planned.id}/ask")
    db.expire_all()
    assert [a.round for a in planned.approvals] == [1, 2]


def test_take_back(client, db, planned):
    save(client, db, planned, two())
    client.post(f"/posts/{planned.id}/ask")
    db.expire_all()
    token = planned.approvals[0].token
    assert save(client, db, planned, instagram="Changed").status_code == 422  # not while the client is looking
    assert client.post(f"/posts/{planned.id}/take-back").status_code == 303
    db.expire_all()
    assert planned.status is PostStatus.PREPARED and planned.approvals == []
    assert client.get(f"/approve/{token}").status_code == 404
    assert client.post(f"/approve/{token}", data={"decision": "approved"}).status_code == 404
    client.post(f"/posts/{planned.id}/ask")
    db.expire_all()
    assert planned.approvals[0].round == 1 and planned.approvals[0].token != token


def test_an_answered_post_cannot_be_taken_back(client, db, planned):
    db.add(Approval(post=planned, decision=Decision.APPROVED, decided_at=datetime.now(UTC)))
    planned.status = PostStatus.APPROVED
    db.commit()
    assert client.post(f"/posts/{planned.id}/take-back").status_code == 409
    assert save(client, db, planned, two()).status_code == 422
    assert planned.status is PostStatus.APPROVED and len(planned.approvals) == 1


@pytest.mark.parametrize(
    ("files", "message"),
    [
        ([("a.png", b"not an image")], "can&#39;t be read"),
        ([("a.gif", picture(format="GIF"))], "can&#39;t be read"),
        ([("a.png", picture(1080, 1920))], "too tall"),
        ([("a.png", picture(2100, 1000))], "too wide"),
        ([("a.png", picture(200, 250))], "too small"),
        ([("a.png", picture())], "needs 2 to 10 images, not 1"),
        ([("a.png", picture()), ("b.png", picture(1080, 1080))], "different shape"),
        ([(f"{n}.png", b"x") for n in range(11)], "at most 10"),
    ],
)
def test_bad_images_are_explained(client, db, planned, files, message):
    response = save(client, db, planned, files, instagram="My typed caption")
    assert response.status_code == 422
    assert message in response.text and "My typed caption" in response.text
    assert db.scalars(select(GeneratedAsset)).all() == [] and planned.status is PostStatus.PLANNED


def test_single_image_takes_one(client, db, planned):
    planned.type = PostType.SINGLE
    db.commit()
    assert "exactly 1 image" in save(client, db, planned, two()).text
    save(client, db, planned, [("a.jpg", picture(format="JPEG"))])
    assert planned.status is PostStatus.PREPARED


@pytest.mark.parametrize(("caption", "message"), [("x" * 2201, "limit is 2200"), ("#a " * 31, "more than 30")])
def test_caption_limits(client, db, planned, caption, message):
    assert message in save(client, db, planned, two(), instagram=caption).text


def test_a_reel_does_not_take_finished_images(client, db, planned):
    planned.type = PostType.REEL
    db.commit()
    response = save(client, db, planned, two())
    assert response.status_code == 422 and "A Reel is a video" in response.text
    assert "finished images" not in client.get(f"/posts/{planned.id}").text


def test_changing_the_time_keeps_the_images(client, db, planned):
    save(client, db, planned, two())
    form = {
        "business_id": str(planned.business_id), "topic": planned.topic, "type": "carousel",
        "day": "2099-02-01", "clock": "10:00", "notes": "",
    }  # fmt: skip
    client.post(f"/posts/{planned.id}/edit", data=form)
    db.expire_all()
    assert planned.status is PostStatus.PREPARED and len(assets(db, AssetKind.SLIDE)) == 2
    client.post(f"/posts/{planned.id}/edit", data=form | {"topic": "Other"})
    db.expire_all()
    assert planned.status is PostStatus.PLANNED and assets(db, AssetKind.SLIDE) == []


def test_photos_are_cleaned_and_converted(media_folder):
    exif = Image.Exif()
    exif[0x0112] = 6  # "turn right": saved sideways by the phone
    exif[0x010E] = "secret place"
    [url] = images.store([("photo.jpg", picture(2700, 2160, format="JPEG", exif=exif))])
    saved = Image.open(media_folder / url.removeprefix("/media/"))
    assert saved.size == (1440, 1800) and saved.format == "JPEG"
    assert not saved.getexif()

    [url] = images.store([("logo.png", picture(mode="RGBA", color=(0, 0, 0, 0)))])
    assert Image.open(media_folder / url.removeprefix("/media/")).getpixel((5, 5)) == (255, 255, 255)


def test_huge_images_are_refused(monkeypatch):
    monkeypatch.setattr(images, "MAX_PIXELS", 1000)
    with pytest.raises(images.ImageError, match="too large"):
        images.store([("bomb.png", picture())])
    monkeypatch.setattr(images, "MAX_UPLOAD_MB", 0)
    with pytest.raises(images.ImageError, match="larger than"):
        images.store([("big.png", picture())])


def test_only_uploaded_images_are_served(anonymous, media_folder):
    media_folder.mkdir()
    (media_folder / "secret.txt").write_text("no")
    for name in ("secret.txt", "..%2F.env", "%2e%2e/.env", "a" * 32 + ".jpg"):
        assert anonymous.get(f"/media/{name}").status_code in (401, 404)


def test_new_pages_need_login(anonymous, planned):
    for action in ("content", "ask", "take-back"):
        assert anonymous.post(f"/posts/{planned.id}/{action}").status_code == 401


def test_link_warning_is_only_for_the_laptop(client, db, planned, monkeypatch):
    monkeypatch.setattr(settings, "public_url", "https://social.example.com")
    save(client, db, planned, two())
    client.post(f"/posts/{planned.id}/ask")
    page = client.get(f"/posts/{planned.id}").text
    assert "https://social.example.com/approve/" in page and "only on this laptop" not in page
