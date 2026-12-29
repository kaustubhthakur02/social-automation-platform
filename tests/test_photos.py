"""Google Drive is replaced by a fake that answers like the real API. No test goes online."""

import base64
import hashlib
import io
import json

import pytest
import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from PIL import Image
from sqlalchemy import select
from test_content import assets, picture
from test_post_pages import form  # noqa: F401
from test_slides import BLUE, color_at_top, make, written  # noqa: F401

from app import drive as drive_module
from app.config import settings
from app.drive import FOLDER, Drive, DriveError, folder_id, save_key
from app.images import path_of
from app.models import AssetKind, Business, MediaAsset, PostStatus

CLIENT, TOPIC = "client-folder-1", "topic-folder-1"


class FakeGoogle:
    def __init__(self):
        self.files = {}  # id: (parent, name, type, data)
        self.downloads = []
        self.error = None  # (status code, text) for every call
        self.during_download = lambda: None
        self.page_size = 1000

    def add(self, id, parent, name, data=b"", type="image/png"):
        self.files[id] = (parent, name, type, data)

    def get(self, url, params, timeout):
        answer = requests.Response()
        answer.status_code = 200
        id = url.removeprefix(drive_module.API).strip("/")
        if self.error:
            answer.status_code, text = self.error
            answer._content = text.encode()
        elif not id:
            parent = params["q"].split("'")[1]
            found = [self.describe(id) for id, file in self.files.items() if file[0] == parent]
            start = int(params.get("pageToken", 0))
            page = {"files": found[start : start + self.page_size]}
            if start + self.page_size < len(found):
                page["nextPageToken"] = str(start + self.page_size)
            answer._content = json.dumps(page).encode()
        elif id not in self.files:
            answer.status_code, answer._content = 404, b"{}"
        elif params.get("alt") == "media":
            self.downloads.append(self.files[id][1])
            self.during_download()
            answer._content = self.files[id][3]
        else:
            answer._content = json.dumps(self.describe(id)).encode()
        return answer

    def describe(self, id):
        _, name, type, data = self.files[id]
        info = {"id": id, "name": name, "mimeType": type}
        return info if type == FOLDER else info | {"size": str(len(data)), "md5Checksum": hashlib.md5(data).hexdigest()}


@pytest.fixture
def google(monkeypatch):
    fake = FakeGoogle()
    fake.add(CLIENT, "root", "Test Dental", type=FOLDER)
    fake.add(TOPIC, CLIENT, "Teeth  Whitening", type=FOLDER)
    fake.add("photo-10", TOPIC, "IMG_10.png", picture(900, 900, "lime"))
    fake.add("photo-2", TOPIC, "IMG_2.png", picture(900, 900, "red"))
    monkeypatch.setattr(drive_module, "connect", lambda: fake)
    return fake


@pytest.fixture
def ready(db, written):  # noqa: F811
    """A written post whose photos are in Drive."""
    written.business.drive_folder_id = CLIENT
    written.business.brand_profile.colours = BLUE
    written.drive_folder = "teeth whitening"
    db.commit()
    return written


def get_photos(client, db, post):
    response = client.post(f"/posts/{post.id}/photos")
    db.expire_all()
    return response


def names(db):
    return [photo.name for photo in db.scalars(select(MediaAsset).order_by(MediaAsset.position))]


def colours(db, media_folder):
    return [color_at_top(media_folder, url) for url in assets(db, AssetKind.SLIDE)]


def test_photos_become_the_slides(client, db, ready, google, media_folder):
    assert "Get photos from Drive" in client.get(f"/posts/{ready.id}").text
    assert get_photos(client, db, ready).status_code == 303
    assert names(db) == ["IMG_2.png", "IMG_10.png"] and ready.status is PostStatus.PLANNED
    assert "Remove this photo" in client.get(f"/posts/{ready.id}").text  # already chosen for the slides

    assert make(client, db, ready).status_code == 303
    assert colours(db, media_folder) == [0, 1, 0]
    make(client, db, ready, no_photo=[1, 2, 3])
    make(client, db, ready)
    assert colours(db, media_folder) == [2, 2, 2]  # removed on purpose, so they don't come back


def choose(client, db, post, **extra):
    data = {"headline": ["One", "Two", "Three"], "body": ["a", "b", "c"]} | extra
    response = client.post(f"/posts/{post.id}/slides", data=data)
    db.expire_all()
    return response


def test_choose_a_drive_photo_for_one_slide_or_all(client, db, ready, google, media_folder):
    get_photos(client, db, ready)
    make(client, db, ready)
    red, green = (photo.file_url for photo in ready.photos)
    assert choose(client, db, ready, drive_photo=["", "", green]).status_code == 303
    assert colours(db, media_folder) == [0, 1, 1]
    choose(client, db, ready, drive_photo=["", red, ""], drive_all="1")
    assert colours(db, media_folder) == [0, 0, 0]
    response = choose(client, db, ready, drive_photo=["/media/" + "0" * 32 + ".jpg", "", ""])
    assert response.status_code == 422 and "Choose them again" in response.text


def test_only_changed_photos_are_downloaded_again(client, db, ready, google):
    get_photos(client, db, ready)
    make(client, db, ready)
    slides = assets(db, AssetKind.SLIDE)
    google.downloads.clear()
    get_photos(client, db, ready)
    assert google.downloads == []

    google.add("photo-2", TOPIC, "IMG_2.png", picture(900, 900, "blue"))
    del google.files["photo-10"]
    get_photos(client, db, ready)
    assert google.downloads == ["IMG_2.png"] and names(db) == ["IMG_2.png"]
    assert assets(db, AssetKind.SLIDE) == slides  # until they are made again

    path_of(ready.photos[0].file_url).unlink()
    get_photos(client, db, ready)
    assert google.downloads == ["IMG_2.png"] * 2


def test_bad_files_are_named_and_the_others_are_used(client, db, ready, google):
    google.add("small", TOPIC, "a.png", picture(100, 100))
    google.add("broken", TOPIC, "b.jpg", b"no", "image/jpeg")
    google.add("video", TOPIC, "c.mp4", b"x", "video/mp4")
    google.add("large", TOPIC, "d.png", b"x" * (15 * 1024 * 1024 + 1))
    page = get_photos(client, db, ready)
    assert page.status_code == 200 and names(db) == ["IMG_2.png", "IMG_10.png"]
    for text in ("a.png is too small", "b.jpg can&#39;t be read", "c.mp4: not a photo", "d.png is larger"):
        assert text in page.text
    assert "d.png" not in google.downloads


def test_iphone_photo_is_upright(client, db, ready, google):
    file, exif = io.BytesIO(), Image.Exif()
    exif[0x0112] = 6  # "turn this photo to the right"
    Image.new("RGB", (1200, 800), "red").save(file, "HEIF", exif=exif.tobytes())
    google.files.pop("photo-10")
    google.add("photo-2", TOPIC, "IMG_2.HEIC", file.getvalue(), "image/heif")
    assert get_photos(client, db, ready).status_code == 303
    photo = Image.open(path_of(ready.photos[0].file_url))
    assert (photo.format, photo.size) == ("JPEG", (800, 1200)) and not photo.getexif()


def test_long_lists_come_in_pages_and_are_limited(client, db, ready, google):
    google.page_size = 7
    for n in range(20, 45):
        google.add(f"photo-{n}", TOPIC, f"IMG_{n}.png", picture(600, 600))
    page = get_photos(client, db, ready).text
    assert "first 20 of 27" in page and len(names(db)) == 20


@pytest.mark.parametrize(
    ("folder", "message"),
    [("Braces", "It has: Teeth  Whitening."), ("Empty", "no photos we can use"), ("Twice", "2 Drive folders"), (None, "no photo folder")],
)
def test_folder_mistakes_are_explained(client, db, ready, google, folder, message):
    if folder != "Braces":
        for n in range(1 + (folder == "Twice")):
            google.add(f"extra-folder-{n}", CLIENT, folder or "x", type=FOLDER)
    ready.drive_folder = folder
    db.commit()
    page = get_photos(client, db, ready)
    assert page.status_code == 422 and message in page.text and names(db) == []


@pytest.mark.parametrize(
    ("error", "message"),
    [
        ((404, "{}"), "folder shared with"),
        ((403, '{"error": {"errors": [{"reason": "accessNotConfigured"}]}}'), "API is off"),
        ((500, ""), "error (500)"),
    ],
)
def test_google_errors_are_explained(client, db, ready, google, error, message):
    get_photos(client, db, ready)
    google.error = error
    page = get_photos(client, db, ready)
    assert page.status_code == 422 and message in page.text and len(names(db)) == 2  # the old ones stay


def test_photos_never_reach_another_client(client, db, ready, google, form):  # noqa: F811
    """Also when the post moves to another client while its photos are downloading."""
    other = Business(name="Glow", industry="dental", timezone="Asia/Kolkata", approval_mode="web")
    db.add(other)
    db.commit()
    move = form | {"business_id": str(other.id)}
    google.during_download = lambda: client.post(f"/posts/{ready.id}/edit", data=move)
    page = get_photos(client, db, ready)
    assert page.status_code == 422 and "changed meanwhile" in page.text and names(db) == []


def test_changing_the_folder_removes_its_photos(client, db, ready, google, form):  # noqa: F811
    get_photos(client, db, ready)
    same = form | {"drive_folder": "teeth whitening"}
    client.post(f"/posts/{ready.id}/edit", data=same | {"clock": "19:00"})
    assert len(names(db)) == 2
    client.post(f"/posts/{ready.id}/edit", data=same | {"drive_folder": "Braces"})
    assert names(db) == []


def test_not_while_the_client_is_looking(client, db, ready, google):
    ready.status = PostStatus.AWAITING_APPROVAL
    db.commit()
    assert get_photos(client, db, ready).status_code == 422 and google.downloads == []


def test_client_folder_page(client, db, ready, google):
    ready.business.drive_folder_id = None
    db.commit()
    url, link = f"/clients/{ready.business_id}/folder", f"https://drive.google.com/drive/u/0/folders/{CLIENT}?usp=sharing"
    assert "Set the photo folder" in client.get("/clients").text
    assert "Set it" in client.get(f"/posts/{ready.id}").text
    assert client.post(url, data={"link": link}).status_code == 303
    db.expire_all()
    assert ready.business.drive_folder_id == CLIENT
    page = client.get(url).text
    assert "Connected: Test Dental" in page and "Teeth  Whitening" in page

    get_photos(client, db, ready)
    for wrong, message in (("hello there", "isn&#39;t a Drive folder"), ("not-shared-folder", "shared"), ("photo-10-x", "shared")):
        page = client.post(url, data={"link": wrong})
        assert page.status_code == 422 and message in page.text and wrong in page.text
    google.add("a-file-not-folder", CLIENT, "x.png")
    assert "not a folder" in client.post(url, data={"link": "a-file-not-folder"}).text

    db.add(Business(name="Glow", industry="dental", timezone="Asia/Kolkata", approval_mode="web", drive_folder_id="glow-folder-1"))
    db.commit()
    assert "already the folder of Glow" in client.post(url, data={"link": "glow-folder-1"}).text
    assert len(names(db)) == 2
    client.post(url, data={"link": ""})
    db.expire_all()
    assert ready.business.drive_folder_id is None and names(db) == []


def test_folder_id():
    for link in (f"https://drive.google.com/drive/folders/{CLIENT}", f"https://drive.google.com/open?id={CLIENT}&x=1", CLIENT):
        assert folder_id(link) == CLIENT
    assert folder_id("https://example.com") is None and folder_id("x' or '1'='1") is None


def test_key(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(settings, "google_key", "")
    with pytest.raises(DriveError, match="isn't connected"):
        Drive()
    monkeypatch.setattr(settings, "google_key", "bm8=")
    with pytest.raises(DriveError, match="damaged"):
        Drive()

    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("OTHER=1\n")
    file = tmp_path / "key.json"
    file.write_text('{"client_email": "x"}')
    with pytest.raises(SystemExit, match="isn't a service account key"):
        save_key(file)
    secret = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    info = {
        "type": "service_account",
        "client_email": "robot@example.iam.gserviceaccount.com",
        "private_key": secret.decode(),
        "token_uri": "https://oauth2.googleapis.com/token",
    }
    file.write_text(json.dumps(info))
    save_key(file)
    assert "robot@example" in capsys.readouterr().out
    first, saved = (tmp_path / ".env").read_text().splitlines()
    assert first == "OTHER=1"
    value = saved.removeprefix("GOOGLE_KEY=")
    assert json.loads(base64.b64decode(value)) == info
    monkeypatch.setattr(settings, "google_key", value)
    assert Drive().session.credentials.service_account_email == info["client_email"]


def test_pages_need_login(anonymous, post):
    assert anonymous.get(f"/clients/{post.business_id}/folder").status_code == 401
    assert anonymous.post(f"/clients/{post.business_id}/folder").status_code == 401
    assert anonymous.post(f"/posts/{post.id}/photos").status_code == 401
