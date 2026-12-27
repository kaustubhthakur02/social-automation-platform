from datetime import UTC, datetime

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.models import (
    Approval,
    Decision,
    Post,
    PostStatus,
)

WHEN = datetime(2099, 1, 10, 13, 0, tzinfo=UTC)  # 6:30 PM in India


def test_post_is_saved(db, post):
    db.expire_all()
    assert post.status is PostStatus.AWAITING_APPROVAL
    assert post.scheduled_at == WHEN
    assert db.scalar(text("select status from posts")) == "awaiting_approval"


def test_bad_sheet_row_can_be_saved_with_its_error(db, business):
    db.add(Post(business=business, topic="", status=PostStatus.INPUT_ERROR, error="Date is missing"))
    db.commit()


def test_other_posts_need_a_type_and_time(db, business):
    db.add(Post(business=business, topic="X", status=PostStatus.SYNCED))
    with pytest.raises(IntegrityError, match="ck_posts_type_and_time_set"):
        db.commit()


def test_database_rejects_unknown_status(db, post):
    with pytest.raises(IntegrityError, match="ck_posts_status"):
        db.execute(text("update posts set status = 'banana'"))


def test_disapprove_then_approve_the_remake(db, post):
    first = Approval(post=post)
    db.add(first)
    db.commit()
    assert first.round == 1 and first.decision is None

    first.decision, first.reason, first.decided_at = Decision.DISAPPROVED, "Text too long", WHEN
    second = Approval(post=post, round=2)
    db.add(second)
    db.commit()
    second.decision, second.decided_at = Decision.APPROVED, WHEN
    db.commit()
    db.expire_all()

    assert [a.decision for a in post.approvals] == [Decision.DISAPPROVED, Decision.APPROVED]
    assert first.token != second.token and len(first.token) >= 43


@pytest.mark.parametrize(
    ("values", "constraint"),
    [
        ({"round": 4}, "ck_approvals_round_limit"),
        ({"round": 0}, "ck_approvals_round_limit"),
        ({"decision": Decision.APPROVED}, "ck_approvals_decided_at_matches_decision"),
        ({"decided_at": WHEN}, "ck_approvals_decided_at_matches_decision"),
    ],
)
def test_bad_approval_is_rejected(db, post, values, constraint):
    db.add(Approval(post=post, **values))
    with pytest.raises(IntegrityError, match=constraint):
        db.commit()


def test_one_approval_per_round(db, post):
    db.add_all([Approval(post=post), Approval(post=post)])
    with pytest.raises(IntegrityError, match="uq_approvals_post_id"):
        db.commit()


def test_deleting_a_business_deletes_its_posts_and_approvals(db, business, post):
    db.add(Approval(post=post))
    db.commit()
    db.delete(business)
    db.commit()
    assert db.scalar(text("select count(*) from posts")) == 0
    assert db.scalar(text("select count(*) from approvals")) == 0
