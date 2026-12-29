"""The jobs are called directly, without Celery or Redis. The AI and Google Drive are fakes."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text
from test_content import assets, picture
from test_drafts import BAD, GOOD, ai, planned  # noqa: F401
from test_photos import CLIENT, TOPIC, google  # noqa: F401
from test_slides import written  # noqa: F401

from app import jobs
from app.ai import AiError
from app.config import settings
from app.drive import FOLDER
from app.images import path_of
from app.jobs import (
    finalize_approved,
    posts_to_prepare,
    prepare_from,
    prepare_post,
    sync_photos,
)
from app.models import (
    Approval,
    AssetKind,
    Decision,
    GeneratedAsset,
    MediaAsset,
    Post,
    PostStatus,
    PostType,
)
from app.worker import app as celery_app

NOW = datetime(2026, 12, 31, 3, 0, tzinfo=UTC)  # Thursday, 8:30 in India


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """Tests choose what time it is in jobs.py."""

    class Clock(datetime):
        value = NOW

        @classmethod
        def now(cls, tz=None):
            return cls.value

    monkeypatch.setattr(jobs, "datetime", Clock)
    return Clock


@pytest.fixture
def due(db, planned):  # noqa: F811
    planned.urgent = True
    db.commit()
    return planned


def prepare(db, post):
    prepare_post(db, post.id)
    db.expire_all()


def test_made_on_the_thursday_before(db, planned, clock):  # noqa: F811
    monday, sunday = datetime(2027, 1, 3, 18, 30, tzinfo=UTC), datetime(2027, 1, 10, 18, 29, tzinfo=UTC)
    for when in (monday, sunday):  # midnight on Monday and one minute before the next one, in India
        planned.scheduled_at = when
        db.commit()
        assert prepare_from(planned).isoformat() == "2026-12-31T06:00:00+05:30"
        assert posts_to_prepare(db) == [planned.id]
    planned.scheduled_at = sunday + timedelta(minutes=1)
    db.commit()
    assert posts_to_prepare(db) == []
    planned.urgent = True
    db.commit()
    assert posts_to_prepare(db) == [planned.id]

    planned.urgent, planned.scheduled_at = False, monday
    db.commit()
    clock.value = datetime(2026, 12, 31, 0, 29, tzinfo=UTC)  # 5:59 in India
    assert posts_to_prepare(db) == []
    clock.value = datetime(2027, 1, 2, tzinfo=UTC)  # Thursday was missed
    assert posts_to_prepare(db) == [planned.id]
    clock.value = monday
    assert posts_to_prepare(db) == []


def test_only_new_posts_that_can_be_made(db, due):
    for status in set(PostStatus) - {PostStatus.PLANNED, PostStatus.SYNCED}:
        due.status = status
        db.commit()
        assert posts_to_prepare(db) == []
    due.status = PostStatus.PLANNED
    for kind in PostType:
        due.type = kind
        db.commit()
        assert posts_to_prepare(db) == [due.id]
    db.add(Approval(post=due, decision=Decision.DISAPPROVED, decided_at=NOW))
    db.commit()
    assert posts_to_prepare(db) == []


def test_from_plan_to_slides(db, due, ai, google):  # noqa: F811
    due.business.drive_folder_id, due.drive_folder = CLIENT, "teeth whitening"
    db.commit()
    ai.answers = [GOOD]
    prepare(db, due)
    assert due.status is PostStatus.PREPARED and due.error is None
    assert len(assets(db, AssetKind.SLIDE)) == 5 and len(assets(db, AssetKind.PHOTO)) == 5
    prepare(db, due)  # queued twice: nothing is paid twice
    assert len(ai.requests) == 1


def test_no_photo_folder_uses_the_brand_colour(db, due, ai):  # noqa: F811
    due.type = PostType.CAROUSEL
    db.commit()
    ai.answers = [GOOD]
    prepare(db, due)
    assert due.status is PostStatus.PREPARED and assets(db, AssetKind.PHOTO) == []


def test_waits_for_photos_without_paying(db, due, ai, google):  # noqa: F811
    due.business.drive_folder_id, due.drive_folder = CLIENT, "Braces"
    db.commit()
    prepare(db, due)
    assert due.status is PostStatus.PLANNED and "no Drive folder called" in due.error and ai.requests == []
    assert posts_to_prepare(db) == [due.id]

    google.add("braces-folder", CLIENT, "Braces", type=FOLDER)
    google.add("one", "braces-folder", "1.png", picture(900, 900, "red"))
    ai.answers = [GOOD]
    prepare(db, due)
    assert due.status is PostStatus.PREPARED and due.error is None


def test_drive_down_uses_photos_copied_earlier(db, due, ai, google, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "google_key", "x")
    due.business.drive_folder_id, due.drive_folder = CLIENT, "teeth whitening"
    db.commit()
    sync_photos(db)
    google.error = (500, "")
    ai.answers = [GOOD]
    prepare(db, due)
    assert due.status is PostStatus.PREPARED and len(assets(db, AssetKind.PHOTO)) == 5


@pytest.mark.parametrize("answers", [[AiError("No credit")], [BAD, BAD, BAD]])
def test_a_failure_waits_for_a_person(db, due, ai, answers):  # noqa: F811
    ai.answers = answers
    prepare(db, due)
    assert due.status is PostStatus.PREPARE_FAILED and due.error
    assert posts_to_prepare(db) == [] and assets(db, AssetKind.SLIDE) == []


def test_ai_limit_is_explained(db, due, ai):  # noqa: F811
    due.business.monthly_ai_limit_usd = 0
    db.commit()
    prepare(db, due)
    assert due.status is PostStatus.PLANNED and "AI limit" in due.error and ai.requests == []


def test_keeps_text_and_captions_written_by_a_person(db, written, ai):  # noqa: F811
    written.urgent = True
    db.commit()
    prepare(db, written)
    assert written.status is PostStatus.PREPARED and ai.requests == []
    assert assets(db, AssetKind.INSTAGRAM_CAPTION) == ["Insta #A"]


def test_keeps_captions_without_slide_text(db, due, ai):  # noqa: F811
    db.add(GeneratedAsset(post=due, kind=AssetKind.INSTAGRAM_CAPTION, text="Mine"))
    db.commit()
    prepare(db, due)
    assert due.status is PostStatus.PLANNED and "keep the captions" in due.error and ai.requests == []


def test_continues_after_a_restart(db, due, ai):  # noqa: F811
    due.status = PostStatus.PREPARING
    db.commit()
    db.execute(text("update posts set updated_at = '2020-01-01'"))
    db.commit()
    db.expire_all()
    assert posts_to_prepare(db) == [due.id]
    ai.answers = [GOOD]
    prepare(db, due)
    assert due.status is PostStatus.PREPARED


def test_unexpected_error_is_shown(db, due, monkeypatch):
    monkeypatch.setattr(jobs, "write_draft", lambda db, id: 1 / 0)
    prepare(db, due)
    assert due.status is PostStatus.PLANNED and "worker's log" in due.error


def test_sync_copies_photos_and_goes_on_after_a_problem(db, planned, google, monkeypatch):  # noqa: F811
    planned.business.drive_folder_id, planned.drive_folder = CLIENT, "Not there yet"
    good = Post(
        business=planned.business, topic="B", type=PostType.CAROUSEL, drive_folder="Teeth whitening",
        scheduled_at=planned.scheduled_at,
    )
    db.add(good)
    db.commit()
    sync_photos(db)
    assert not google.downloads  # no Google key
    monkeypatch.setattr(settings, "google_key", "x")
    sync_photos(db)
    sync_photos(db)
    assert set(db.scalars(select(MediaAsset.post_id))) == {good.id}
    assert len(google.downloads) == 2 and planned.error is None
    google.add("new", TOPIC, "IMG_3.png", picture(900, 900, "blue"))
    sync_photos(db)
    assert google.downloads[2:] == ["IMG_3.png"]


def approve(db, post):
    prepare(db, post)
    db.add(Approval(post=post, decision=Decision.APPROVED, decided_at=NOW))
    post.status = PostStatus.APPROVED
    db.commit()


def test_approved_becomes_ready(client, db, due, ai):  # noqa: F811
    ai.answers = [GOOD]
    approve(db, due)
    finalize_approved(db)
    db.expire_all()
    assert due.status is PostStatus.READY
    assert "schedule it in Buffer" in client.get(f"/posts/{due.id}").text


def test_not_ready_without_its_images_or_approval(db, due, ai):  # noqa: F811
    ai.answers = [GOOD]
    approve(db, due)
    path_of(assets(db, AssetKind.SLIDE)[0]).unlink()
    finalize_approved(db)
    db.expire_all()
    assert due.status is PostStatus.APPROVED and "image or video is missing" in due.error
    due.approvals[0].decision = Decision.DISAPPROVED
    db.commit()
    finalize_approved(db)
    db.expire_all()
    assert due.status is PostStatus.APPROVED and "no approval" in due.error


def test_post_page_says_when(client, db, planned):  # noqa: F811
    page = client.get(f"/posts/{planned.id}").text
    assert "Made automatically on Thursday 1 January" in page  # posted on Saturday 10 January 2099
    planned.urgent = True
    db.commit()
    assert "within the hour" in client.get(f"/posts/{planned.id}").text


def test_every_planned_job_exists():
    assert {job["task"] for job in celery_app.conf.beat_schedule.values()} <= set(celery_app.tasks)
