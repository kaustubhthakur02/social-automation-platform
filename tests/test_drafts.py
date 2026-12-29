from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select, text

from app import writer
from app.ai import AiError, Answer, Usage
from app.checker import PostText, Slide
from app.models import (
    AssetKind,
    GeneratedAsset,
    Post,
    PostStatus,
    PostType,
    RunStep,
    UsageRecord,
)

CAPTION = "word " * 60
GOOD = PostText(
    slides=[Slide(headline=f"Point {n}", body="Brush twice a day.") for n in range(1, 6)],
    instagram_caption=CAPTION,
    facebook_caption=CAPTION,
    hashtags=["#A", "#B", "#C", "#D", "#E"],
).model_dump_json()
BAD = GOOD.replace("Point 2", "Painless treatment")
COST = Decimal("0.006")  # 1000 tokens in, 1000 out


@pytest.fixture
def ai(monkeypatch):
    """A fake AI: gives these answers in order, and keeps the requests it got."""

    class FakeAi:
        def __init__(self):
            self.answers, self.requests = [], []
            self.during = None  # called while "thinking"

        def __call__(self, instructions, request, shape, model=None):
            self.requests.append(request)
            self.instructions = instructions
            if self.during:
                self.during()
            answer = self.answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return Answer(answer, Usage("gpt-6.1-terra", 1000, 0, 0, 1000))

    fake = FakeAi()
    monkeypatch.setattr(writer, "ask", fake)
    return fake


@pytest.fixture
def planned(db, post):
    post.status, post.notes = PostStatus.PLANNED, "Festive offer"
    db.commit()
    return post


def write(client, db, post):
    response = client.post(f"/posts/{post.id}/write")
    db.expire_all()
    return response


def texts(db, kind=AssetKind.SLIDE_TEXT):
    query = select(GeneratedAsset.text).where(GeneratedAsset.kind == kind).order_by(GeneratedAsset.position)
    return list(db.scalars(query))


def test_write(client, db, ai, planned):
    ai.answers = [GOOD]
    assert write(client, db, planned).headers["location"] == f"/posts/{planned.id}"
    assert planned.status is PostStatus.PLANNED and planned.error is None
    assert texts(db)[0] == "Point 1\nBrush twice a day." and len(texts(db)) == 5
    assert texts(db, AssetKind.INSTAGRAM_CAPTION) == [f"{CAPTION.strip()}\n\n#A #B #C #D #E"]
    assert "Teeth whitening" in ai.requests[0] and "Festive offer" in ai.requests[0]
    assert "Test Dental" in ai.instructions and "Never promise a result" in ai.instructions

    usage = db.scalars(select(UsageRecord)).one()
    assert (usage.business_id, usage.post_id, usage.cost_usd) == (planned.business_id, planned.id, COST)
    steps = db.scalars(select(RunStep).order_by(RunStep.id)).all()
    assert [s.step for s in steps] == ["build_prompt", "write_text", "check"]
    assert len({s.run_id for s in steps}) == 1 and sum(s.cost_usd for s in steps) == COST

    page = client.get(f"/posts/{planned.id}").text
    assert "Point 5" in page and "#A #B" in page and "$0.0060" in page and "Write again" in page


def test_approver_number_is_not_sent(client, db, ai, planned):
    planned.business.brand_profile.approver_number = "919999999999"
    db.commit()
    ai.answers = [GOOD]
    write(client, db, planned)
    assert "919999999999" not in ai.instructions + ai.requests[0]


def test_retry_gets_the_exact_problem(client, db, ai, planned):
    ai.answers = [BAD, "not json", GOOD]
    write(client, db, planned)
    assert "failed these checks" not in ai.requests[0]
    assert "banned phrase 'painless'" in ai.requests[1] and "Painless treatment" in ai.requests[1]
    assert "not in the required format" in ai.requests[2]
    assert planned.status is PostStatus.PLANNED and texts(db)[1].startswith("Point 2")
    assert len(db.scalars(select(UsageRecord)).all()) == 3


def test_gives_up_after_two_retries(client, db, ai, planned):
    ai.answers = [BAD] * 4
    write(client, db, planned)
    assert len(ai.requests) == 3
    assert planned.status is PostStatus.PREPARE_FAILED and "painless" in planned.error
    assert texts(db) == []
    assert "painless" in client.get(f"/posts/{planned.id}").text


def test_ai_failure_can_be_tried_again(client, db, ai, planned):
    ai.answers = [AiError("OpenAI rejected the API key."), GOOD]
    write(client, db, planned)
    assert (planned.status, planned.error) == (PostStatus.PREPARE_FAILED, "OpenAI rejected the API key.")
    assert db.scalars(select(RunStep.error).where(RunStep.step == "write_text")).one() == planned.error
    write(client, db, planned)
    assert (planned.status, planned.error) == (PostStatus.PLANNED, None)


def test_unexpected_error_does_not_leave_the_post_stuck(client, db, ai, planned):
    ai.answers = [ValueError("secret details")]
    write(client, db, planned)
    assert planned.status is PostStatus.PREPARE_FAILED and "secret" not in planned.error


def test_failed_rewrite_keeps_the_old_text(client, db, ai, planned):
    ai.answers = [GOOD, AiError("Down")]
    write(client, db, planned)
    write(client, db, planned)
    assert len(texts(db)) == 5


def test_rewrite_replaces_the_text(client, db, ai, planned):
    ai.answers = [GOOD, GOOD.replace("Point 1", "New point")]
    write(client, db, planned)
    write(client, db, planned)
    assert len(texts(db)) == 5 and texts(db)[0].startswith("New point")


def test_post_is_locked_while_writing(client, db, ai, planned):
    seen = []
    ai.answers = [GOOD]
    ai.during = lambda: seen.append(
        (client.post(f"/posts/{planned.id}/write").status_code, client.get(f"/posts/{planned.id}/edit").status_code)
    )
    write(client, db, planned)
    assert seen == [(409, 409)] and len(ai.requests) == 1


def test_stuck_post_can_be_started_again(client, db, ai, planned):
    planned.status, planned.updated_at = PostStatus.PREPARING, datetime.now(UTC) - timedelta(minutes=16)
    db.commit()
    ai.answers = [GOOD]
    assert write(client, db, planned).status_code == 303
    assert planned.status is PostStatus.PLANNED


@pytest.mark.parametrize("status", [PostStatus.AWAITING_APPROVAL, PostStatus.APPROVED, PostStatus.PUBLISHED])
def test_later_posts_cannot_be_rewritten(client, db, ai, planned, status):
    planned.status = status
    db.commit()
    assert write(client, db, planned).status_code == 409
    assert ai.requests == [] and planned.status is status
    assert "Write with AI" not in client.get(f"/posts/{planned.id}").text


def test_reel(client, db, ai, planned):
    planned.type = PostType.REEL
    db.commit()
    long = GOOD.replace("Brush twice a day.", "Brush " + "very " * 14 + "well.", 1)  # fine on a slide, too long for a scene
    ai.answers = [long, GOOD]
    write(client, db, planned)
    assert "Slide 1 body has 16 words; the limit is 14" in ai.requests[1] and "short Reel" in ai.instructions
    assert planned.status is PostStatus.PLANNED and len(texts(db)) == 5


def test_single_image(client, db, ai, planned):
    planned.type = PostType.SINGLE
    db.commit()
    one = PostText.model_validate_json(GOOD)
    one.slides = one.slides[:1]
    ai.answers = [GOOD, one.model_dump_json()]  # five slides are wrong for this type
    write(client, db, planned)
    assert "it must be exactly 1" in ai.requests[1] and "single-image post" in ai.instructions
    assert planned.status is PostStatus.PLANNED and texts(db) == ["Point 1\nBrush twice a day."]
    page = client.get(f"/posts/{planned.id}").text
    assert "Single image" in page and "Make the image" in page


def test_monthly_limit(client, db, ai, planned):
    planned.business.monthly_ai_limit_usd = Decimal("0.01")
    record = {"provider": "openai", "model": "m", "input_tokens": 1, "cached_tokens": 0, "cache_write_tokens": 0}
    old = UsageRecord(
        business_id=planned.business_id, output_tokens=1, cost_usd=5, created_at=datetime(2020, 1, 1, tzinfo=UTC), **record
    )
    db.add(old)
    db.commit()
    ai.answers = [GOOD]
    assert write(client, db, planned).status_code == 303  # last month's cost doesn't count

    db.add(UsageRecord(business_id=planned.business_id, output_tokens=1, cost_usd=Decimal("0.01"), **record))
    db.commit()
    response = write(client, db, planned)
    assert response.status_code == 409 and "AI limit" in response.text
    assert planned.status is PostStatus.PLANNED and len(ai.requests) == 1


def test_industry_without_a_pack(client, db, ai, planned):
    planned.business.industry = "salon"
    db.commit()
    write(client, db, planned)
    assert planned.status is PostStatus.PREPARE_FAILED and "no industry pack for 'salon'" in planned.error


@pytest.mark.parametrize(("change", "left"), [({"clock": "10:00"}, 5), ({"topic": "Braces"}, 0), ({"notes": ""}, 0)])
def test_editing_the_content_clears_the_text(client, db, ai, planned, change, left):
    ai.answers = [GOOD]
    write(client, db, planned)
    form = {
        "business_id": str(planned.business_id), "topic": planned.topic, "type": "carousel",
        "day": "2099-01-10", "clock": "18:30", "notes": planned.notes,
    }  # fmt: skip
    assert client.post(f"/posts/{planned.id}/edit", data=form | change).status_code == 303
    assert len(texts(db)) == left


def test_cost_is_kept_when_the_post_is_deleted(client, db, ai, planned):
    ai.answers = [GOOD]
    write(client, db, planned)
    db.execute(text("delete from posts"))
    assert db.scalar(select(UsageRecord.post_id)) is None
    assert db.scalar(text("select count(*) from usage_records")) == 1
    assert db.scalars(select(Post)).all() == [] and db.scalars(select(RunStep)).all() == []


def test_login_and_missing_post(anonymous, client, post):
    assert client.get("/posts/999999").status_code == 404
    client.cookies.clear()
    assert client.get(f"/posts/{post.id}").status_code == 401
    assert client.post(f"/posts/{post.id}/write").status_code == 401


def test_missing_post_cannot_be_written(client):
    assert client.post("/posts/999999/write").status_code == 404


def test_writing_again_removes_only_drawn_slides(client, db, ai, planned):
    for position, drawn in ((1, True), (2, False)):
        url = f"/media/{str(position) * 32}.jpg"
        db.add(GeneratedAsset(post=planned, kind=AssetKind.SLIDE, position=position, file_url=url, drawn=drawn))
    db.add(GeneratedAsset(post=planned, kind=AssetKind.PHOTO, file_url=f"/media/{'3' * 32}.jpg"))
    db.commit()
    ai.answers = [GOOD]
    write(client, db, planned)
    kinds = [(a.kind, a.drawn) for a in planned.assets if a.file_url]
    assert sorted(kinds) == [(AssetKind.PHOTO, False), (AssetKind.SLIDE, False)]
