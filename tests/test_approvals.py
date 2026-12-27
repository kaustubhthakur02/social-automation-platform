import logging
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.exc import IntegrityError

from app.approvals import ApprovalError, HideTokens, approval_link, request_approval
from app.models import AssetKind, Decision, GeneratedAsset, PostStatus


def add_version(db, post, version, caption="Smile more"):
    """What the prepare job will do: save a complete version and mark the post prepared."""
    db.add_all(
        [
            GeneratedAsset(post=post, version=version, kind=AssetKind.SLIDE, position=n, file_url=f"https://x.test/v{version}-{n}.jpg")
            for n in (2, 1)
        ]
        + [
            GeneratedAsset(post=post, version=version, kind=AssetKind.INSTAGRAM_CAPTION, text=caption),
            GeneratedAsset(post=post, version=version, kind=AssetKind.FACEBOOK_CAPTION, text=caption),
        ]
    )
    post.status = PostStatus.PREPARED
    db.commit()
    db.expire_all()


@pytest.fixture
def approval(db, post):
    add_version(db, post, 1)
    return request_approval(db, post.id)


def url(approval):
    return f"/approve/{approval.token}"


def test_page_shows_the_preview_without_login(anonymous, approval, db):
    response = anonymous.get(url(approval))
    page = response.text
    assert response.status_code == 200
    assert "Teeth whitening" in page and "Test Dental" in page
    assert "Saturday, 10 January 2099 at 6:30 PM" in page
    assert page.index("v1-1.jpg") < page.index("v1-2.jpg")
    assert page.count("Smile more") == 1  # same caption on both platforms is shown once
    assert response.headers["referrer-policy"] == "no-referrer"
    db.expire_all()
    assert approval.decision is None  # opening the link decides nothing


def test_different_captions_are_both_shown(anonymous, approval, db):
    facebook = next(a for a in approval.post.assets if a.kind == AssetKind.FACEBOOK_CAPTION)
    facebook.text = "Hello Facebook"
    db.commit()
    page = anonymous.get(url(approval)).text
    assert "Instagram caption" in page and "Hello Facebook" in page


def test_approve(anonymous, approval, db):
    response = anonymous.post(url(approval), data={"decision": "approved", "comment": " Fewer emojis next time "})
    assert response.status_code == 303 and response.headers["location"] == url(approval)
    db.expire_all()
    assert approval.decision is Decision.APPROVED
    assert approval.reason == "Fewer emojis next time"
    assert approval.decided_at and approval.decided_by
    assert approval.post.status is PostStatus.APPROVED
    page = anonymous.get(url(approval)).text
    assert "Approved. Thank you!" in page and "<button" not in page


def test_disapprove(anonymous, approval, db):
    anonymous.post(
        url(approval),
        data={"decision": "disapproved", "quick": ["Text too long", "made up"], "comment": "Slide 2"},
    )
    db.expire_all()
    assert approval.decision is Decision.DISAPPROVED
    assert approval.reason == "Text too long\nSlide 2"
    assert approval.post.status is PostStatus.DISAPPROVED


@pytest.mark.parametrize("data", [{"comment": "  "}, {"comment": "x" * 2001}])
def test_disapprove_needs_a_usable_reason(anonymous, approval, db, data):
    assert anonymous.post(url(approval), data={"decision": "disapproved"} | data).status_code == 422
    db.expire_all()
    assert approval.decision is None


def test_answer_cannot_be_changed(anonymous, approval, db):
    anonymous.post(url(approval), data={"decision": "disapproved", "comment": "No"})
    assert anonymous.post(url(approval), data={"decision": "approved"}).status_code == 409
    db.expire_all()
    assert approval.decision is Decision.DISAPPROVED
    assert approval.post.status is PostStatus.DISAPPROVED


@pytest.mark.parametrize(
    "change",
    [{"status": PostStatus.SKIPPED}, {"scheduled_at": datetime.now(UTC) - timedelta(minutes=1)}],
)
def test_too_late_to_approve(anonymous, approval, db, change):
    for field, value in change.items():
        setattr(approval.post, field, value)
    db.commit()
    assert "no longer waiting" in anonymous.get(url(approval)).text
    assert anonymous.post(url(approval), data={"decision": "approved"}).status_code == 409


def test_unknown_link(anonymous):
    assert anonymous.get("/approve/wrong").status_code == 404
    assert anonymous.post("/approve/wrong", data={"decision": "approved"}).status_code == 404


def test_html_in_content_is_escaped(anonymous, db, post):
    add_version(db, post, 1, caption="<script>alert(1)</script>")
    page = anonymous.get(url(request_approval(db, post.id))).text
    assert "<script>" not in page and "&lt;script&gt;" in page


def test_two_remakes_then_the_post_is_skipped(anonymous, db, post):
    links = []
    for version in (1, 2, 3):
        add_version(db, post, version)
        approval = request_approval(db, post.id)
        assert approval.round == version
        assert f"v{version}-1.jpg" in anonymous.get(url(approval)).text
        links.append(url(approval))
        anonymous.post(url(approval), data={"decision": "disapproved", "comment": "No"})
        db.expire_all()
    assert post.status is PostStatus.SKIPPED
    assert "will not be published" in anonymous.get(links[-1]).text
    add_version(db, post, 4)
    with pytest.raises(ApprovalError, match="Already asked"):
        request_approval(db, post.id)


def test_cannot_ask_without_something_to_show(db, post):
    post.status = PostStatus.PREPARED
    db.commit()
    with pytest.raises(ApprovalError, match="needs a slide"):
        request_approval(db, post.id)


def test_cannot_ask_twice(db, approval):
    with pytest.raises(ApprovalError, match="must be prepared"):
        request_approval(db, approval.post_id)


def test_token_stays_out_of_the_access_log(approval):
    path = url(approval)
    record = logging.LogRecord("uvicorn.access", 20, "", 0, "%s %s %s %s %d", ("ip", "GET", path, "1.1", 200), None)
    assert HideTokens().filter(record)
    assert approval.token not in record.getMessage()
    assert approval_link(approval).endswith(path)


@pytest.mark.parametrize(
    "values",
    [
        {"kind": AssetKind.SLIDE},
        {"kind": AssetKind.SLIDE, "file_url": "javascript:alert(1)"},
        {"kind": AssetKind.INSTAGRAM_CAPTION, "file_url": "https://x.test/a.jpg"},
        {"kind": AssetKind.REEL, "file_url": "https://x.test/a.mp4", "version": 0},
    ],
)
def test_bad_asset_is_rejected(db, post, values):
    db.add(GeneratedAsset(post=post, **values))
    with pytest.raises(IntegrityError):
        db.commit()
