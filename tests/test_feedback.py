"""After the client's answer: reading the comment, lessons, remakes, reminders. The AI and Drive are fakes."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select, text
from test_content import assets, picture
from test_drafts import GOOD, ai  # noqa: F401
from test_photos import CLIENT, TOPIC, google  # noqa: F401

from app import feedback, jobs
from app.ai import AiError, Answer, Usage
from app.approvals import request_approval
from app.checker import LIMITS, PostText, split_caption, tighten
from app.jobs import (
    posts_to_prepare,
    posts_to_remake,
    prepare_post,
    read_answers,
    remake_post,
    skip_unanswered,
)
from app.lessons import add_lesson, lessons_of, memory_of
from app.models import (
    Approval,
    AssetKind,
    Business,
    Decision,
    FeedbackRule,
    LessonCategory,
    Measure,
    Post,
    PostStatus,
    PostType,
    UsageRecord,
)

ALL = [1, 2, 3, 4, 5]


def reading(slides=(), captions=False, photos=(), for_person="", lessons=()):
    return json.dumps(
        {
            "change_slides": list(slides), "change_captions": captions, "change_photos": list(photos),
            "for_person": for_person, "lessons": list(lessons),
        }
    )


def lesson(rule="Use fewer emojis", category="text", measure="none", max_words=0, replaces=()):
    return {"category": category, "rule": rule, "measure": measure, "max_words": max_words, "replaces": list(replaces)}


SHORTER = lesson("Keep slide text short", measure="slide_text", max_words=10)


def version(body="Brush twice.", headline="New", caption="fresh " * 60):
    new = PostText.model_validate_json(GOOD)
    for slide in new.slides:
        slide.headline, slide.body = f"{headline} {slide.headline}", body
    new.instagram_caption = new.facebook_caption = caption
    return new.model_dump_json()


@pytest.fixture
def reader(monkeypatch):
    """A fake AI that reads comments: gives these answers in order."""

    class Reader:
        def __init__(self):
            self.answers, self.requests = [], []

        def __call__(self, instructions, request, shape, model=None):
            self.requests.append(request)
            answer = self.answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return Answer(answer, Usage("gpt-6.1-terra", 1000, 0, 0, 1000))

    fake = Reader()
    monkeypatch.setattr(feedback, "ask", fake)
    return fake


@pytest.fixture
def asked(db, post, ai):  # noqa: F811
    """Version 1 is made and the client has the link."""
    return ask_client(db, make_first(db, post, ai))


def make_first(db, post, ai, answer=GOOD):  # noqa: F811
    post.status, post.urgent = PostStatus.PLANNED, True
    db.commit()
    ai.answers.append(answer)
    prepare_post(db, post.id)
    db.expire_all()
    return post


def ask_client(db, post):
    assert post.status is PostStatus.PREPARED
    request_approval(db, post.id)
    db.expire_all()
    return post


def answer(db, post, comment, decision="disapproved", client=None):
    token = post.approvals[-1].token
    assert client.post(f"/approve/{token}", data={"decision": decision, "comment": comment}).status_code == 303
    db.expire_all()


def follow(db):
    """What the worker does every 10 minutes."""
    skip_unanswered(db)
    read_answers(db)
    for post_id in posts_to_remake(db):
        remake_post(db, post_id)
    db.expire_all()


def test_too_long_is_shorter_now_and_next_time(client, db, asked, ai, reader):  # noqa: F811
    answer(db, asked, "Text too long", client=client)
    reader.answers = [reading(ALL, lessons=[SHORTER])]
    long, short = version("one two three four five six seven eight nine ten eleven"), version("Short text now.")
    ai.answers = [long, short]  # the first remake breaks the new limit, so the checker sends it back
    follow(db)

    assert "Text too long" in ai.requests[1] and "Point 1" in ai.requests[1] and "Change only: slide 1" in ai.requests[1]
    assert "the limit is 10" in ai.requests[2] and "at most 10 words" in ai.instructions
    assert asked.status is PostStatus.PREPARED and asked.error is None
    assert assets(db, AssetKind.SLIDE_TEXT, 2)[0] == "New Point 1\nShort text now."
    assert assets(db, AssetKind.INSTAGRAM_CAPTION, 2) == assets(db, AssetKind.INSTAGRAM_CAPTION, 1)  # not complained about
    assert len(assets(db, AssetKind.SLIDE, 2)) == 5
    assert set(assets(db, AssetKind.SLIDE, 2)).isdisjoint(assets(db, AssetKind.SLIDE, 1))
    assert assets(db, AssetKind.SLIDE_TEXT, 1)[0] == "Point 1\nBrush twice a day."  # what they saw is kept

    page = client.get(f"/posts/{asked.id}").text
    assert "Slide text: at most 10 words" in page and "this is version 2" in page
    assert "Version 2 is ready" in client.get("/posts").text

    other = Post(business=asked.business, topic="Braces", type=PostType.CAROUSEL, scheduled_at=asked.scheduled_at)
    db.add(other)
    db.commit()
    ai.requests.clear()
    ai.answers = [long]
    make_first(db, other, ai, short)  # nobody said anything about this post
    assert "What the client said" not in ai.requests[0] and "the limit is 10" in ai.requests[1]
    assert other.status is PostStatus.PREPARED and "at most 10 words" in ai.instructions


def test_nothing_is_paid_or_made_twice(client, db, asked, ai, reader):  # noqa: F811
    answer(db, asked, "Shorter please", client=client)
    reader.answers = [reading(ALL)]
    ai.answers = [version()]
    follow(db)
    follow(db)
    assert len(reader.requests) == 1 and len(ai.requests) == 2 and asked.status is PostStatus.PREPARED
    assert db.scalar(select(UsageRecord.cost_usd).order_by(UsageRecord.id)) == Decimal("0.006")
    assert len(db.scalars(select(UsageRecord)).all()) == 3
    assert posts_to_prepare(db) == []


@pytest.mark.parametrize("cut_off", ["before", "writing", "after the text"])
def test_a_restart_loses_nothing(client, db, asked, ai, reader, monkeypatch, cut_off):  # noqa: F811
    answer(db, asked, "Shorter please", client=client)
    reader.answers = [reading(ALL)]
    read_answers(db)
    ai.answers = [version()]
    if cut_off == "writing":
        asked.status = PostStatus.PREPARING
        db.commit()
        assert posts_to_remake(db) == []  # may still be running
        db.execute(text("update posts set updated_at = '2020-01-01'"))
        db.commit()
    if cut_off == "after the text":
        with monkeypatch.context() as patch:
            patch.setattr(jobs, "make_slides", lambda *args: 1 / 0)
            remake_post(db, asked.id)
        db.expire_all()
        assert asked.status is PostStatus.PLANNED and "worker's log" in asked.error
    db.expire_all()
    follow(db)
    assert asked.status is PostStatus.PREPARED and asked.error is None
    assert len(ai.requests) == 2 and len(assets(db, AssetKind.SLIDE, 2)) == 5


def test_only_the_wrong_slide_changes(client, db, asked, ai, reader):  # noqa: F811
    answer(db, asked, "Slide 2 is unclear", client=client)
    reader.answers = [reading([2, 9])]
    ai.answers = [version()]
    follow(db)
    headlines = [slide.split("\n")[0] for slide in assets(db, AssetKind.SLIDE_TEXT, 2)]
    assert headlines == ["Point 1", "New Point 2", "Point 3", "Point 4", "Point 5"]


def test_only_the_captions_change(client, db, asked, ai, reader):  # noqa: F811
    answer(db, asked, "Friendlier caption", client=client)
    reader.answers = [reading(captions=True)]
    ai.answers = [version()]
    follow(db)
    assert assets(db, AssetKind.SLIDE_TEXT, 2) == assets(db, AssetKind.SLIDE_TEXT, 1)
    assert assets(db, AssetKind.INSTAGRAM_CAPTION, 2)[0].startswith("fresh") and asked.status is PostStatus.PREPARED


def test_new_photo_comes_from_drive_without_ai(client, db, post, ai, reader, google):  # noqa: F811
    post.business.drive_folder_id, post.drive_folder = CLIENT, "teeth whitening"
    make_first(db, post, ai)
    ask_client(db, post)
    old = assets(db, AssetKind.PHOTO)
    answer(db, post, "Change the photo on slide 2", client=client)
    reader.answers = [reading(photos=[2])]
    follow(db)  # both photos are used already
    assert post.status is PostStatus.DISAPPROVED and "another photo for slide 2" in post.error
    assert "another photo for slide 2" in client.get("/posts").text

    google.add("new", TOPIC, "IMG_9.png", picture(900, 900, "blue"))
    follow(db)
    new = assets(db, AssetKind.PHOTO, 2)
    assert post.status is PostStatus.PREPARED and post.error is None and len(ai.requests) == len(reader.requests) == 1
    assert new[1] not in old and [new[0], *new[2:]] == [old[0], *old[2:]]


def test_what_only_a_person_can_do(client, db, asked, ai, reader):  # noqa: F811
    answer(db, asked, "I don't like the red", client=client)
    reader.answers = [reading(for_person="Change the colours", lessons=[lesson("Never use red", "design")])]
    follow(db)
    follow(db)
    assert asked.status is PostStatus.DISAPPROVED and asked.error == "Change the colours"
    assert len(reader.requests) == 1 and len(ai.requests) == 1
    assert "Never use red" in client.get(f"/clients/{asked.business_id}/lessons").text
    assert memory_of(db, asked.business_id, "carousel").lessons == []  # the AI writes only text


@pytest.mark.parametrize("broken", ["not json", reading()])
def test_a_useless_answer_waits_for_a_person(client, db, asked, reader, broken):
    answer(db, asked, "Hmm", client=client)
    reader.answers = [broken]
    follow(db)
    follow(db)
    assert asked.status is PostStatus.DISAPPROVED and "couldn't tell" in asked.error and len(reader.requests) == 1


def test_uploaded_images_are_not_remade(client, db, asked, ai, reader):  # noqa: F811
    db.execute(text("delete from generated_assets where kind = 'slide_text'"))
    db.commit()
    db.expire_all()
    answer(db, asked, "Too long", client=client)
    reader.answers = [reading(ALL)]
    follow(db)
    assert "finished images" in asked.error and len(ai.requests) == 1


def test_ai_down_or_over_the_limit_tries_again(client, db, asked, ai, reader):  # noqa: F811
    answer(db, asked, "Shorter", client=client)
    assert "made automatically within a few minutes" in client.get(f"/posts/{asked.id}").text
    reader.answers = [AiError("Could not reach OpenAI")]
    follow(db)
    assert asked.error == "Could not reach OpenAI" and asked.approvals[0].changes is None
    asked.business.monthly_ai_limit_usd = 0
    db.commit()
    follow(db)
    assert "AI limit" in asked.error
    asked.business.monthly_ai_limit_usd = None
    db.commit()
    reader.answers, ai.answers = [reading(ALL)], [version()]
    follow(db)
    assert asked.status is PostStatus.PREPARED and asked.error is None


def test_unexpected_error_is_not_paid_again(client, db, asked, reader, monkeypatch):
    answer(db, asked, "Shorter", client=client)
    reader.answers = [reading(ALL, lessons=[SHORTER])]
    monkeypatch.setattr(feedback, "save_lessons", lambda *args: 1 / 0)
    follow(db)
    follow(db)
    assert len(reader.requests) == 1 and asked.status is PostStatus.DISAPPROVED and "by hand" in asked.error


def test_failed_remake_waits_for_a_person(client, db, asked, ai, reader):  # noqa: F811
    answer(db, asked, "Shorter", client=client)
    reader.answers, ai.answers = [reading(ALL)], [AiError("No credit")]
    follow(db)
    follow(db)
    assert asked.status is PostStatus.PREPARE_FAILED and len(ai.requests) == 2
    ai.answers = [version()]
    assert client.post(f"/posts/{asked.id}/write").status_code == 303  # still knows what the client said
    assert "Shorter" in ai.requests[-1]
    db.expire_all()
    follow(db)
    assert asked.status is PostStatus.PREPARED


def test_third_version_knows_both_comments_then_it_ends(client, db, asked, ai, reader):  # noqa: F811
    for comment in ("Shorter please", "No jokes"):
        answer(db, asked, comment, client=client)
        reader.answers.append(reading(ALL))
        ai.answers.append(version(headline=comment.split()[0]))
        follow(db)
        ask_client(db, asked)
    assert "What the client said about it: No jokes" in ai.requests[-1] and "- Shorter please" in ai.requests[-1]
    answer(db, asked, "Still no. Never write jokes", client=client)
    reader.answers = [reading(ALL, lessons=[lesson("Never write jokes")])]
    follow(db)
    assert asked.status is PostStatus.SKIPPED and "said no 3 times" in asked.error and len(ai.requests) == 3
    assert memory_of(db, asked.business_id, "carousel").lessons == ["Never write jokes"]  # still learned from


def test_a_person_can_do_it_first(client, db, asked, ai, reader):  # noqa: F811
    answer(db, asked, "Other caption", client=client)
    client.post(f"/posts/{asked.id}/content", data={"instagram": "Mine", "facebook": ""})
    reader.answers = [reading(captions=True)]
    follow(db)
    assert assets(db, AssetKind.INSTAGRAM_CAPTION, 2) == ["Mine"] and len(ai.requests) == 1


def edit(client, post, **change):
    form = {
        "business_id": str(post.business_id), "topic": post.topic, "type": "carousel", "day": "2099-01-10",
        "clock": "18:30", "notes": post.notes,
    }  # fmt: skip
    return client.post(f"/posts/{post.id}/edit", data=form | change)


def test_new_topic_after_a_no_starts_over(client, db, asked, ai, reader):  # noqa: F811
    answer(db, asked, "Slide 2: wrong", client=client)
    assert edit(client, asked, topic="Braces").status_code == 303
    db.expire_all()
    assert "Point 1" not in client.get(f"/posts/{asked.id}").text
    reader.answers, ai.answers = [reading([2])], [version()]
    follow(db)
    assert "did not approve" not in ai.requests[-1] and "Slide 2: wrong" in ai.requests[-1]
    assert all(slide.startswith("New") for slide in assets(db, AssetKind.SLIDE_TEXT, 2))
    assert asked.status is PostStatus.PREPARED


def test_new_time_after_a_no_keeps_going(client, db, asked, ai, reader):  # noqa: F811
    answer(db, asked, "Slide 2: wrong", client=client)
    assert edit(client, asked, clock="10:00").status_code == 303
    db.expire_all()
    reader.answers, ai.answers = [reading([2])], [version()]
    follow(db)
    assert assets(db, AssetKind.SLIDE_TEXT, 2)[0].startswith("Point 1") and asked.status is PostStatus.PREPARED


def test_an_answered_post_cannot_move_to_another_client(client, db, asked):
    other = Business(name="Other", industry="dental", timezone="Asia/Kolkata", approval_mode="web")
    db.add(other)
    db.commit()
    answer(db, asked, "No", client=client)
    response = edit(client, asked, business_id=str(other.id))
    assert response.status_code == 422 and "already answered" in response.text


def test_comment_with_an_approval_teaches_too(client, db, asked, reader):
    answer(db, asked, "Good, but fewer emojis next time", "approved", client)
    reader.answers = [reading([1], True, [1], lessons=[lesson()])]
    follow(db)
    assert asked.status is PostStatus.APPROVED
    assert asked.approvals[0].changes == {"slides": [], "captions": False, "photos": [], "for_person": ""}
    memory = memory_of(db, asked.business_id, "carousel")
    assert memory.lessons == ["Use fewer emojis"] and len(memory.examples) == 1
    assert "Slide 1: Point 1 | Brush twice a day." in memory.examples[0] and "#A" not in memory.examples[0]


def test_answers_without_a_comment_cost_nothing(client, db, asked, reader):
    answer(db, asked, "", "approved", client)
    follow(db)
    assert reader.requests == []


def test_new_lesson_replaces_only_this_clients_old_one(client, db, asked, reader):
    other = Business(name="Other", industry="dental", timezone="Asia/Kolkata", approval_mode="web")
    db.add(other)
    db.flush()
    for business_id in (asked.business_id, other.id):
        add_lesson(db, business_id, LessonCategory.TEXT, "Use many emojis")
        add_lesson(db, business_id, LessonCategory.TEXT, "", Measure.SLIDE_TEXT, 20)
    db.commit()
    ids = list(db.scalars(select(FeedbackRule.id).where(FeedbackRule.measure.is_(None))))
    answer(db, asked, "Fewer emojis, shorter", "approved", client)
    reader.answers = [reading(lessons=[lesson(replaces=ids), SHORTER])]
    follow(db)
    assert [item.text for item in lessons_of(db, asked.business_id)] == ["Slide text: at most 10 words", "Use fewer emojis"]
    assert memory_of(db, asked.business_id, "single").word_limits == {"slide_text": 10}
    assert memory_of(db, other.id, "carousel").lessons == ["Use many emojis"]
    assert memory_of(db, other.id, "carousel").examples == []


def test_old_examples_that_are_too_long_are_left_out(client, db, asked):
    answer(db, asked, "", "approved", client)
    assert len(memory_of(db, asked.business_id, "carousel").examples) == 1
    assert memory_of(db, asked.business_id, "single").examples == []
    add_lesson(db, asked.business_id, LessonCategory.TEXT, "", Measure.INSTAGRAM_CAPTION, 30)
    assert memory_of(db, asked.business_id, "carousel").examples == []


def test_word_limits_can_only_tighten():
    normal = LIMITS["carousel"]
    limits = tighten(normal, {"slide_text": 1, "slide_headline": 50, "instagram_caption": 60, "facebook_caption": 999})
    assert (limits.body_words, limits.headline_words) == (8, normal.headline_words)
    assert limits.instagram_words == (30, 60) and limits.facebook_words == normal.facebook_words


def test_split_caption():
    assert split_caption("Hi\n\nThere\n\n#A #B") == ("Hi\n\nThere", ["#A", "#B"])
    assert split_caption("Hi\n\nThere") == ("Hi\n\nThere", [])
    assert split_caption("") == ("", [])


def test_lessons_page(client, db, business):
    url = f"/clients/{business.id}/lessons"
    assert "None yet" in client.get(url).text
    assert client.post(url, data={"text": " Say <gentle> "}).status_code == 303
    assert "Say &lt;gentle&gt;" in client.get(url).text
    assert client.post(url, data={"text": " "}).status_code == 422
    assert client.post(url, data={"text": "x" * 301}).status_code == 422
    add_lesson(db, business.id, LessonCategory.TEXT, "", Measure.SLIDE_TEXT, 15)
    db.commit()
    limit, own = lessons_of(db, business.id)
    assert client.post(f"{url}/{limit.id}", data={"max_words": "12"}).status_code == 303
    for bad in ("0", "7", "25", "x", "²"):
        assert client.post(f"{url}/{limit.id}", data={"max_words": bad}).status_code == 422
    assert client.post(f"{url}/{own.id}", data={"text": "Be kind"}).status_code == 303
    db.expire_all()
    assert (limit.text, limit.max_words, own.text) == ("Slide text: at most 12 words", 12, "Be kind")
    assert client.post(f"{url}/{own.id}", data={"text": "Be kind", "delete": "1"}).status_code == 303
    db.expire_all()
    assert lessons_of(db, business.id) == [limit]
    other = Business(name="Other", industry="dental", timezone="Asia/Kolkata", approval_mode="web")
    db.add(other)
    db.commit()
    assert client.post(f"/clients/{other.id}/lessons/{limit.id}", data={"delete": "1"}).status_code == 404
    client.cookies.clear()
    assert client.get(url).status_code == 401


def test_reminder_after_24_hours_only_once(client, db, asked):
    asked.business.brand_profile.approver_number = "919999999999"
    db.commit()
    page = client.get(f"/posts/{asked.id}").text
    assert "https://wa.me/919999999999?text=Your%20post" in page and "Send a reminder" not in page
    asked.approvals[0].created_at = datetime.now(UTC) - timedelta(hours=25)
    db.commit()
    assert "Send a reminder" in client.get("/posts").text and "Send a reminder" in client.get(f"/posts/{asked.id}").text
    link = client.post(f"/posts/{asked.id}/remind").headers["location"]
    assert link.startswith("https://wa.me/919999999999?text=Reminder") and asked.approvals[0].token in link
    db.expire_all()
    assert asked.approvals[0].reminded_at
    assert "Send a reminder" not in client.get("/posts").text + client.get(f"/posts/{asked.id}").text


def test_reminder_is_sooner_for_an_urgent_post(client, db, asked):
    now = datetime.now(UTC)
    asked.scheduled_at, asked.approvals[0].created_at = now + timedelta(hours=2), now - timedelta(hours=3)
    db.commit()
    assert "Send a reminder" in client.get("/posts").text


def test_no_answer_is_skipped_and_can_be_used_again(client, db, asked):
    token = asked.approvals[0].token
    follow(db)
    assert asked.status is PostStatus.AWAITING_APPROVAL
    asked.scheduled_at = datetime.now(UTC) - timedelta(minutes=1)
    db.commit()
    follow(db)
    assert asked.status is PostStatus.SKIPPED and "Skipped. The client didn" in client.get("/posts").text
    assert client.post(f"/approve/{token}", data={"decision": "approved"}).status_code == 409
    assert client.post(f"/posts/{asked.id}/remind").status_code == 409
    assert "Use this post again" in client.get(f"/posts/{asked.id}").text
    client.post(f"/posts/{asked.id}/take-back")
    db.expire_all()
    assert (asked.status, asked.error, asked.approvals) == (PostStatus.PREPARED, None, [])


def test_too_late_to_remake(client, db, asked, reader):
    answer(db, asked, "Shorter", client=client)
    reader.answers = [reading(ALL)]
    asked.scheduled_at = datetime.now(UTC) - timedelta(minutes=1)
    db.commit()
    follow(db)
    assert asked.status is PostStatus.DISAPPROVED and "posting time has passed" in client.get("/posts").text


def test_all_answers_have_a_known_shape(db, asked):
    assert asked.approvals[0].decision is None and not feedback.unread(db)
    db.add(Approval(post=asked, round=2, decision=Decision.DISAPPROVED, decided_at=datetime.now(UTC), reason="x"))
    db.commit()
    assert len(feedback.unread(db)) == 1
