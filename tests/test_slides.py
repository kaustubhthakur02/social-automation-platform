import io

import pytest
from PIL import Image
from sqlalchemy import select
from test_content import assets, picture, save

from app import images, slides
from app.models import AssetKind, GeneratedAsset, PostStatus, PostType
from app.slides import (
    DEFAULT_COLOURS,
    Look,
    SlideError,
    clean,
    contrast,
    draw_slide,
    palette,
    rgb,
)

BLUE = {"primary": "#0000FF", "dark": "#000033", "text": "#FFFFFF", "accent": "#FFCC00"}
LOOK = Look("Test Dental", BLUE)


@pytest.fixture
def written(db, post):
    """The AI has written it: 3 slide texts and the captions."""
    post.status = PostStatus.PLANNED
    texts = [(AssetKind.SLIDE_TEXT, n, f"Point {n}\nBrush twice a day.") for n in (1, 2, 3)]
    texts += [(AssetKind.INSTAGRAM_CAPTION, 1, "Insta #A"), (AssetKind.FACEBOOK_CAPTION, 1, "Face #A")]
    db.add_all(GeneratedAsset(post=post, kind=kind, position=n, text=text) for kind, n, text in texts)
    db.commit()
    return post


def make(client, db, post, photos=(), single=None, headlines=("One", "Two", "Three"), no_photo=()):
    """Sends what a browser sends: one photo_N part per slide, empty if nothing was chosen."""
    fields = [("headline", None, h.encode()) for h in headlines] + [("body", None, b"Text") for _ in headlines]
    fields += [("no_photo", None, str(n).encode()) for n in no_photo]
    fields += [("photos", name, data) for name, data in photos or [("", b"")]]
    fields += [(f"photo_{n}", *(single or {}).get(n, ("", b""))) for n in range(1, len(headlines) + 1)]
    body = b""
    for name, filename, data in fields:
        file = "" if filename is None else f'; filename="{filename}"\r\nContent-Type: application/octet-stream'
        body += f'--XX\r\nContent-Disposition: form-data; name="{name}"{file}\r\n\r\n'.encode() + data + b"\r\n"
    headers = {"Content-Type": "multipart/form-data; boundary=XX"}
    response = client.post(f"/posts/{post.id}/slides", content=body + b"--XX--\r\n", headers=headers)
    db.expire_all()
    return response


def color_at_top(media_folder, url) -> int:
    pixel = Image.open(media_folder / url.rsplit("/")[-1]).getpixel((540, 400))
    return max(range(3), key=pixel.__getitem__)


RED, GREEN = ("b1.png", picture(900, 1600, "red")), ("b2.png", picture(1600, 900, "lime"))


def test_make_slides_and_ask(client, db, written, media_folder):
    written.business.brand_profile.colours = BLUE
    db.commit()
    assert "Make slides" in client.get(f"/posts/{written.id}").text
    assert make(client, db, written, [GREEN, RED]).status_code == 303
    urls = assets(db, AssetKind.SLIDE)
    assert [color_at_top(media_folder, url) for url in urls] == [0, 1, 0]  # name order, then again from the first
    assert Image.open(media_folder / urls[0].rsplit("/")[-1]).size == (1080, 1350)
    assert assets(db, AssetKind.SLIDE_TEXT) == ["One\nText", "Two\nText", "Three\nText"]
    assert assets(db, AssetKind.INSTAGRAM_CAPTION) == ["Insta #A"] and written.status is PostStatus.PREPARED

    client.post(f"/posts/{written.id}/ask")
    db.expire_all()
    page = client.get(f"/approve/{written.approvals[0].token}").text
    assert all(url in page for url in urls)
    assert not any(url in page for url in assets(db, AssetKind.PHOTO))
    assert make(client, db, written).status_code == 422  # not while the client is looking


def test_change_one_photo_or_none(client, db, written, media_folder):
    written.business.brand_profile.colours = BLUE
    db.commit()
    make(client, db, written, [RED])
    make(client, db, written, single={2: GREEN}, no_photo=[3])
    found = [color_at_top(media_folder, url) for url in assets(db, AssetKind.SLIDE)]
    assert found == [0, 1, 2] and len(assets(db, AssetKind.PHOTO)) == 2


def test_captions_keep_the_slides_and_photos(client, db, written):
    make(client, db, written, [RED])
    before = assets(db, AssetKind.SLIDE), assets(db, AssetKind.PHOTO)
    save(client, db, written, instagram="New")
    assert (assets(db, AssetKind.SLIDE), assets(db, AssetKind.PHOTO)) == before
    assert written.status is PostStatus.PREPARED
    assert all(a.drawn for a in written.assets if a.kind == AssetKind.SLIDE)


def test_remake_after_a_no(client, db, written):
    make(client, db, written, [RED])
    client.post(f"/posts/{written.id}/ask")
    db.expire_all()
    client.post(f"/approve/{written.approvals[0].token}", data={"decision": "disapproved", "comment": "Shorter"})
    old = assets(db, AssetKind.SLIDE)

    assert make(client, db, written, headlines=("Short", "Two", "Three"), no_photo=[1, 2, 3]).status_code == 303
    assert assets(db, AssetKind.SLIDE) == old and assets(db, AssetKind.SLIDE_TEXT)[0] == "One\nText"
    assert assets(db, AssetKind.SLIDE_TEXT, 2)[0] == "Short\nText" and len(assets(db, AssetKind.SLIDE, 2)) == 3
    assert assets(db, AssetKind.INSTAGRAM_CAPTION, 2) == ["Insta #A"]
    assert "Remove this photo" not in client.get(f"/posts/{written.id}").text  # the old photos don't come back
    assert client.post(f"/posts/{written.id}/ask").status_code == 303


def test_old_slides_are_not_used_with_new_text(client, db, written):
    """Drawn slides of the refused version must not be copied next to a text they don't show."""
    make(client, db, written, [RED])
    client.post(f"/posts/{written.id}/ask")
    db.expire_all()
    client.post(f"/approve/{written.approvals[0].token}", data={"decision": "disapproved", "comment": "Other text"})
    db.add(GeneratedAsset(post_id=written.id, version=2, kind=AssetKind.SLIDE_TEXT, text="New\ntext"))
    db.commit()
    save(client, db, written, instagram="New")
    assert assets(db, AssetKind.SLIDE, 2) == [] and written.status is PostStatus.PLANNED


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"photos": [("a.png", picture(500, 900))]}, "too small"),
        ({"photos": [("a.png", b"no")]}, "can&#39;t be read"),
        ({"photos": [(f"{n}.png", b"x") for n in range(4)]}, "at most 3 photos"),
        ({"headlines": ("My words", " ", "c")}, "Slide 2: it needs a headline"),
        ({"headlines": ("My words", "Smile 🙂", "c")}, "can&#39;t draw 🙂"),
        ({"headlines": ("My words", "long " * 60, "c")}, "too long"),
        ({"headlines": ("My words", "b")}, "Reload it"),
    ],
)
def test_mistakes_are_explained_and_typing_is_kept(client, db, written, options, message):
    response = make(client, db, written, **{"headlines": ("My words", "b", "c")} | options)
    assert response.status_code == 422
    assert message in response.text and "My words" in response.text
    assert assets(db, AssetKind.SLIDE) == [] and assets(db, AssetKind.SLIDE_TEXT)[0].startswith("Point 1")


def test_single_image(client, db, written):
    written.type = PostType.SINGLE
    for asset in db.scalars(select(GeneratedAsset).where(GeneratedAsset.position > 1)):
        db.delete(asset)
    db.commit()
    assert make(client, db, written, [RED], headlines=("One",)).status_code == 303
    assert len(assets(db, AssetKind.SLIDE)) == 1 and written.status is PostStatus.PREPARED


def test_text_of_any_length_fits():
    longest = draw_slide("Extraordinarily complicated " * 3, "Comfortable treatment " * 12, LOOK, None, 5, 5)
    assert longest.size == slides.SIZE


def test_unreadable_colours_are_replaced():
    assert palette(BLUE)["text"] == (255, 255, 255)
    for dark, text in (("#FFFFFF", "#FFFFEE"), ("#111111", "#222222")):
        colours = palette({"dark": dark, "text": text})
        assert contrast(colours["text"], colours["dark"]) > slides.READABLE
    assert contrast(rgb(DEFAULT_COLOURS["text"]), rgb(DEFAULT_COLOURS["dark"])) > slides.READABLE


def test_clean():
    assert clean(" Check\u2011up\n for ₹500 – “now” ") == "Check-up for ₹500 – “now”"


def test_hindi_needs_the_library(monkeypatch):
    monkeypatch.setattr(slides.features, "check", lambda name: False)
    with pytest.raises(SlideError, match="fribidi"):
        clean("नमस्ते")


def test_contact_is_only_on_the_last_slide():
    def label(number):
        return draw_slide("Hi", "", Look("A", BLUE, contact="9000000000"), None, number, 3).getpixel((985, 1250))

    assert label(3) == (255, 204, 0) and label(2) != label(3)


def test_logo_and_colours_page(client, db, business, media_folder):
    url = f"/clients/{business.id}/look"
    assert business.name in client.get("/clients").text and "Sample slide" in client.get(url).text
    form = {"primary": "#112233", "dark": "#000000", "text": "#ffffff", "accent": "#ff0000"}
    logo = picture(1200, 600, (0, 0, 255, 0), mode="RGBA")
    assert client.post(url, data=form, files={"logo": ("logo.png", logo)}).status_code == 422  # nothing in it

    file = io.BytesIO()
    image = Image.new("RGBA", (1200, 600), (0, 0, 0, 0))
    image.paste((255, 255, 255, 255), (100, 100, 700, 500))
    image.save(file, "PNG")
    assert client.post(url, data=form, files={"logo": ("logo.png", file.getvalue())}).status_code == 303
    db.expire_all()
    profile = business.brand_profile
    assert profile.colours == form and Image.open(images.path_of(profile.logo)).mode == "RGBA"
    assert client.get(profile.logo).headers["content-type"] == "image/png"
    sample = Image.open(io.BytesIO(client.get(f"/clients/{business.id}/sample.jpg").content))
    assert sample.size == (1080, 1350)

    assert client.post(url, data=form | {"accent": "red"}).status_code == 422
    client.post(url, data=form | {"remove_logo": "1"})
    db.expire_all()
    assert profile.logo is None


def test_an_old_logo_name_is_ignored(client, db, business):
    business.brand_profile.logo = "logo.png"
    db.commit()
    assert client.get(f"/clients/{business.id}/sample.jpg").status_code == 200


def test_pages_need_login(anonymous, written):
    for path in ("/clients", f"/clients/{written.business_id}/look", f"/clients/{written.business_id}/sample.jpg"):
        assert anonymous.get(path).status_code == 401
    assert anonymous.post(f"/clients/{written.business_id}/look").status_code == 401
    assert anonymous.post(f"/posts/{written.id}/slides").status_code == 401
