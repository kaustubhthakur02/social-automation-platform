"""One real video is made here, a short one. The other tests use a fake maker."""

import json
import subprocess
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from PIL import Image
from sqlalchemy import select
from test_content import picture
from test_drafts import GOOD, ai  # noqa: F401
from test_publishing import FB, IG, connect, internet, run  # noqa: F401

from app import content, reels
from app.images import path_of, store_photo
from app.jobs import finalize_approved, prepare_post, remake_post
from app.models import (
    Approval,
    AssetKind,
    Decision,
    GeneratedAsset,
    Post,
    PostStatus,
    PostType,
    Provider,
    PublicationStatus,
)
from app.reels import ReelError, Scene, draw_scene, make_reel, reading_time
from app.slides import Look

TEXTS = [("Bleeding gums?", "It is worth checking."), ("Brush softly", "Twice a day."), ("Come and see us", "Book your visit.")]


def probe(path) -> dict:
    command = ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)]
    return json.loads(subprocess.run(command, check=True, capture_output=True).stdout)


def frame_at(path, seconds, folder) -> Image.Image:
    target = folder / "frame.png"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(seconds), "-i", str(path), "-frames:v", "1", str(target)], check=True)
    return Image.open(target).convert("RGB")


def tone(folder, seconds=2) -> bytes:
    path = folder / "tone.mp3"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=d={seconds}", str(path)], check=True)
    return path.read_bytes()


def assets(db, kind) -> list[GeneratedAsset]:
    return list(db.scalars(select(GeneratedAsset).where(GeneratedAsset.kind == kind).order_by(GeneratedAsset.version)))


@pytest.fixture
def maker(monkeypatch):
    """Writes a small file at once, and keeps what it was asked to make."""
    calls = []

    def fake(texts, look, photos, music, target):
        calls.append({"texts": texts, "photos": photos, "music": music})
        target.write_bytes(b"video")

    monkeypatch.setattr(content, "make_reel", fake)
    return calls


@pytest.fixture
def reel(db, post) -> Post:
    post.type, post.status = PostType.REEL, PostStatus.PLANNED
    post.scheduled_at, post.urgent = datetime.now(UTC) + timedelta(days=2), True
    db.commit()
    return post


def made(db, reel, ai):  # noqa: F811
    ai.answers = [GOOD]
    prepare_post(db, reel.id)
    db.expire_all()
    return assets(db, AssetKind.REEL)


def approve(db, reel, decision=Decision.APPROVED, **details):
    db.add(Approval(post=reel, round=len(reel.approvals) + 1, decision=decision, decided_at=datetime.now(UTC), **details))
    reel.status = PostStatus.APPROVED if decision == Decision.APPROVED else PostStatus.DISAPPROVED
    db.commit()
    db.expire_all()


def test_a_real_video(monkeypatch, tmp_path, media_folder):
    monkeypatch.setattr(reels, "SCENE_SECONDS", (1.2, 1.2))
    red, blue = (path_of(store_photo("a.png", picture(700, 700, color))) for color in ("red", "blue"))
    music = tmp_path / "music.m4a"
    reels.convert_music("tone.mp3", tone(tmp_path), music)  # shorter than the video, so it repeats
    target = tmp_path / "reel.mp4"
    make_reel(TEXTS, Look("Test Dental", contact="12345"), [red, blue, None], music, target)

    found = probe(target)
    video, audio = found["streams"]
    assert (video["codec_name"], video["width"], video["height"], video["pix_fmt"]) == ("h264", 1080, 1920, "yuv420p")
    assert (audio["codec_name"], audio["sample_rate"], audio["channels"]) == ("aac", "48000", 2)
    assert float(found["format"]["duration"]) == pytest.approx(3.6, abs=0.1) and int(audio["bit_rate"]) > 20_000
    data = target.read_bytes()
    assert data.index(b"moov") < data.index(b"mdat") and b"elst" not in data  # what Instagram asks for

    first, second = frame_at(target, 0, tmp_path), frame_at(target, 1.8, tmp_path)
    middle = (540, 700)  # between the logo and the text
    assert first.getpixel(middle)[0] > 150 > first.getpixel(middle)[2]
    assert second.getpixel(middle)[2] > 150 > second.getpixel(middle)[0]
    text = first.crop((80, 1000, 920, 1420))
    assert max(low_high[1] for low_high in text.getextrema()[1:]) > 230  # the cover has white text on it


def test_scenes_take_20_to_40_seconds():
    assert reading_time("Hi", "") == 4
    assert reading_time("word " * 7, "word " * 14) == pytest.approx(7.5)
    assert reading_time("word " * 60, "") == 8


def test_text_stays_clear_of_instagrams_buttons():
    look = Look("Test", contact="12345")
    scene: Scene = draw_scene("word " * 7, "longer words here " * 5, look, None, last=True)
    assert scene.top > reels.LOGO_TOP + 180
    assert scene.top + scene.words.height == reels.TEXT_BOTTOM and reels.MARGIN + scene.words.width < 1080 - 120


def test_problems_leave_no_half_video(tmp_path, monkeypatch):
    target = tmp_path / "reel.mp4"
    with pytest.raises(ReelError, match="Scene 2: it needs a headline"):
        make_reel([TEXTS[0], ("", "x")], Look("Test"), [None, None], None, target)
    with pytest.raises(ReelError, match="FFmpeg: "):
        make_reel(TEXTS[:1], Look("Test"), [None], tmp_path / "missing.m4a", target)
    monkeypatch.setattr(reels, "ffmpeg", lambda *options: ["no-such-program"])
    with pytest.raises(ReelError, match="not installed"):
        make_reel(TEXTS[:1], Look("Test"), [None], None, target)
    assert not target.exists()


def test_from_plan_to_approve_page(client, db, reel, ai, maker):  # noqa: F811
    [video] = made(db, reel, ai)
    assert reel.status is PostStatus.PREPARED and reel.error is None
    assert video.drawn and len(maker[0]["texts"]) == 5 and assets(db, AssetKind.SLIDE) == []
    page = client.get(f"/posts/{reel.id}").text
    assert video.file_url in page and "Make the Reel again" in page and "Save captions<" in page
    response = client.get(video.file_url)
    assert response.headers["content-type"] == "video/mp4"
    assert client.get(video.file_url, headers={"Range": "bytes=0-1"}).status_code == 206  # iPhones need it
    client.post(f"/posts/{reel.id}/ask")
    db.expire_all()
    assert f'<video src="{video.file_url}' in client.get(f"/approve/{reel.approvals[0].token}").text


def test_change_the_reel_by_hand(client, db, reel, ai, maker):  # noqa: F811
    [first] = [video.file_url for video in made(db, reel, ai)]
    form = {"headline": [f"H{n}" for n in range(5)], "body": ["b"] * 5}
    client.post(f"/posts/{reel.id}/slides", data=form, files={"photo_2": ("a.png", picture())})
    db.expire_all()
    assert reel.status is PostStatus.PREPARED and [bool(p) for p in maker[-1]["photos"]] == [False, True, False, False, False]
    client.post(f"/posts/{reel.id}/content", data={"instagram": "New caption"})
    db.expire_all()
    [video] = assets(db, AssetKind.REEL)
    assert reel.status is PostStatus.PREPARED and video.file_url != first and len(maker) == 2  # the captions don't touch it


def test_remake_after_a_no(db, reel, ai, maker):  # noqa: F811
    [old] = made(db, reel, ai)
    changes = {"slides": [2], "captions": False, "photos": [], "for_person": ""}
    approve(db, reel, Decision.DISAPPROVED, reason="Shorter", changes=changes)
    ai.answers = [GOOD.replace("Point", "New")]
    remake_post(db, reel.id)
    db.expire_all()
    assert reel.status is PostStatus.PREPARED
    assert [headline for headline, _ in maker[-1]["texts"]] == ["Point 1", "New 2", "Point 3", "Point 4", "Point 5"]
    videos = {a.version: a.file_url for a in assets(db, AssetKind.REEL)}
    assert videos[1] == old.file_url != videos[2]


def test_a_missing_video_is_not_published(db, reel, ai, maker):  # noqa: F811
    [video] = made(db, reel, ai)
    path_of(video.file_url).unlink()
    approve(db, reel)
    finalize_approved(db)
    db.expire_all()
    assert reel.status is PostStatus.APPROVED and "video is missing" in reel.error


@pytest.fixture
def ready(db, reel, ai, maker, internet):  # noqa: F811
    """An approved Reel whose posting time was a minute ago, and a Facebook that knows Reels."""
    made(db, reel, ai)
    approve(db, reel)
    finalize_approved(db)
    db.expire_all()
    reel.scheduled_at = datetime.now(UTC) - timedelta(minutes=1)
    db.commit()
    internet.uploads, internet.phase = [], {"status": "in_progress"}
    others = internet.request

    def request(method, url, **options):
        if "rupload" in url:
            internet.uploads.append((url, options["headers"], options["content"]))
            answer = {"success": True}
        elif url.endswith("video_reels"):
            internet.requests.append(f"video_reels {options['data']}")
            if internet.fail.get("finish") and options["data"]["upload_phase"] == "finish":
                raise internet.fail["finish"]
            answer = {"video_id": "v1"} if options["data"]["upload_phase"] == "start" else {"success": True}
        elif url.endswith("/v1"):
            answer = {"status": {"video_status": "ready", "publishing_phase": internet.phase}, "permalink_url": "/reel/1/"}
        else:
            return others(method, url, **options)
        return httpx.Response(200, json=answer)

    return reel, request


def test_publish_through_our_own_app(client, db, ready, internet, monkeypatch):  # noqa: F811
    reel, request = ready
    monkeypatch.setattr(httpx, "request", request)
    connect(db, reel.business, Provider.META, IG, FB)
    done = run(db, reel)
    assert done[IG].status is PublicationStatus.PUBLISHED
    container = next(r for r in internet.requests if "'REELS'" in r)
    assert "https://social.test/media/" in container and ".mp4" in container and "CAROUSEL" not in container
    [(url, headers, video)] = internet.uploads
    assert url.endswith("/v1") and headers["Authorization"] == "OAuth page" and headers["file_size"] == "5" and video == b"video"
    assert done[FB].status is PublicationStatus.PROCESSING
    assert "Facebook is publishing it" in client.get(f"/posts/{reel.id}").text
    assert run(db, reel)[FB].status is PublicationStatus.PROCESSING  # not online yet
    internet.phase = {"status": "complete", "publish_status": "published"}
    done = run(db, reel)
    assert reel.status is PostStatus.PUBLISHED and done[FB].link == "https://www.facebook.com/reel/1/"
    assert sum("'finish'" in r for r in internet.requests) == 1


def test_facebook_could_not_process_it(db, ready, internet, monkeypatch):  # noqa: F811
    reel, request = ready
    monkeypatch.setattr(httpx, "request", request)
    connect(db, reel.business, Provider.META, FB)
    run(db, reel)
    internet.phase = {"status": "error", "error": {"message": "Bad video"}}
    assert run(db, reel)[FB].status is PublicationStatus.FAILED and "Bad video" in reel.error


def test_a_reel_that_may_be_online_is_not_repeated(db, ready, internet, monkeypatch):  # noqa: F811
    reel, request = ready
    monkeypatch.setattr(httpx, "request", request)
    connect(db, reel.business, Provider.META, FB)
    internet.fail["finish"] = httpx.ReadTimeout("slow")
    assert run(db, reel, times=3)[FB].status is PublicationStatus.UNSURE
    assert sum("'finish'" in r for r in internet.requests) == 1


def test_publish_through_buffer(db, ready, internet):  # noqa: F811
    reel, _ = ready
    connect(db, reel.business, Provider.BUFFER, IG, FB)
    run(db, reel)
    posts = dict(internet.published)
    assert posts["c-ig"]["metadata"] == {"instagram": {"type": "reel", "shouldShareToFeed": True}}
    assert posts["c-fb"]["metadata"] == {"facebook": {"type": "reel"}}
    assert posts["c-ig"]["assets"] == [{"video": {"id": "asset-5"}}]


def test_music(client, db, reel, ai, maker, tmp_path):  # noqa: F811
    url = f"/clients/{reel.business_id}/look"
    colours = {"primary": "#111111", "dark": "#000000", "text": "#FFFFFF", "accent": "#38BDF8"}
    response = client.post(url, data=colours, files={"music": ("a.mp3", b"not music")})
    assert response.status_code == 422 and "a.mp3 can&#39;t be read" in response.text
    assert client.post(url, data=colours, files={"music": ("a.mp3", tone(tmp_path))}).status_code == 303
    db.expire_all()
    music = reel.business.brand_profile.music
    assert music in client.get(url).text and client.get(music).headers["content-type"] == "audio/mp4"
    made(db, reel, ai)
    assert maker[0]["music"] == path_of(music)
    client.post(url, data=colours)  # saving again keeps it
    db.expire_all()
    assert reel.business.brand_profile.music == music
    client.post(url, data=colours | {"remove_music": "1"})
    db.expire_all()
    assert reel.business.brand_profile.music is None
