"""Ask for approval, and the page where the approver answers.

The link's random token is the only key, so the page needs no login. Opening the page never changes
anything (WhatsApp opens links itself to build previews); only the buttons do.
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import Annotated
from urllib.parse import quote
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.models import (
    MAX_ROUNDS,
    Approval,
    AssetKind,
    Decision,
    GeneratedAsset,
    Post,
    PostStatus,
    Quality,
)
from app.templating import templates

log = logging.getLogger("approvals")
router = APIRouter(include_in_schema=False)

QUICK_REASONS = ["Text too long", "Wrong information", "Change the photo", "Change the design", "Change the caption"]
MAX_COMMENT = 2000
UNANSWERED = {PostStatus.AWAITING_APPROVAL, PostStatus.SKIPPED}  # skipped at the posting time
REMIND_AFTER = timedelta(hours=24)
HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",  # don't tell the image host the secret link
    "X-Robots-Tag": "noindex",
    "X-Frame-Options": "DENY",
}


class HideTokens(logging.Filter):
    """Keep approve links out of the server's access log."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                "/approve/[hidden]" if isinstance(arg, str) and arg.startswith("/approve/") else arg
                for arg in record.args
            )
        return True


logging.getLogger("uvicorn.access").addFilter(HideTokens())


class ApprovalError(Exception):
    pass


def preview_of(post: Post, version: int) -> dict:
    """What the approver sees for one version."""

    def pick(kind: AssetKind) -> list[GeneratedAsset]:
        return [
            a for a in post.assets if a.version == version and a.quality == Quality.PREVIEW and a.kind == kind
        ]

    instagram = [a.text for a in pick(AssetKind.INSTAGRAM_CAPTION)]
    facebook = [a.text for a in pick(AssetKind.FACEBOOK_CAPTION)]
    if instagram == facebook:
        captions = [("Caption", text) for text in instagram]
    else:
        captions = [("Instagram caption", t) for t in instagram] + [("Facebook caption", t) for t in facebook]
    return {
        "slides": [a.file_url for a in pick(AssetKind.SLIDE)],
        "reels": [a.file_url for a in pick(AssetKind.REEL)],
        "captions": captions,
    }


def is_complete(preview: dict) -> bool:
    return bool((preview["slides"] or preview["reels"]) and preview["captions"])


def request_approval(db: Session, post_id: int) -> Approval:
    """Start the next round for a prepared post. Send approval_link() of the result to the approver."""
    post = db.scalar(select(Post).where(Post.id == post_id).with_for_update())
    if post is None:
        raise ApprovalError("Post not found")
    if post.status != PostStatus.PREPARED:
        raise ApprovalError(f"Post must be prepared, but it is {post.status}")
    if post.scheduled_at <= datetime.now(UTC):
        raise ApprovalError("The posting time has already passed")
    round_number = len(post.approvals) + 1
    if round_number > MAX_ROUNDS:
        raise ApprovalError(f"Already asked {MAX_ROUNDS} times")
    if not is_complete(preview_of(post, round_number)):
        raise ApprovalError(f"Version {round_number} needs a slide or Reel, and a caption")
    approval = Approval(post=post, round=round_number)
    db.add(approval)
    post.status = PostStatus.AWAITING_APPROVAL
    db.commit()
    return approval


def take_back(db: Session, post_id: int) -> None:
    """Stop asking, to fix a mistake or change the time. The old link stops working; ask again for a new one.

    Also brings back a post that was skipped because nobody answered in time.
    """
    # The same locks as decide(), so an answer and a take-back can't both happen
    approval = db.scalar(
        select(Approval)
        .join(Approval.post)
        .where(Approval.post_id == post_id, Approval.decision.is_(None), Post.status.in_(UNANSWERED))
        .with_for_update()
    )
    if approval is None:
        raise ApprovalError("This post isn't waiting for an answer any more")
    approval.post.status, approval.post.error = PostStatus.PREPARED, None
    db.delete(approval)
    db.commit()


def approval_link(approval: Approval) -> str:
    return f"{settings.public_url.rstrip('/')}/approve/{approval.token}"


def local_time(post: Post) -> datetime | None:
    """The posting time on the client's own clock."""
    return post.scheduled_at and post.scheduled_at.astimezone(ZoneInfo(post.business.timezone))


def whatsapp_link(approval: Approval, reminder: bool = False) -> str:
    """Opens WhatsApp with the message ready. A person presses send, so it needs no Meta approval."""
    post = approval.post
    when = f"{local_time(post):%A, %-d %B at %-I:%M %p}"
    if reminder:
        text = f'Reminder: your post "{post.topic}" is planned for {when}. It is published only if you approve it.'
    elif approval.round > 1:
        text = f'We changed your post "{post.topic}" as you asked. It is planned for {when}. Please check it again.'
    else:
        text = f'Your post "{post.topic}" is ready. It is planned for {when}. Please check it and approve it.'
    number = post.business.brand_profile.approver_number or ""  # without one, WhatsApp asks whom to send it to
    return f"https://wa.me/{number}?text={quote(f'{text} {approval_link(approval)}')}"


def reminder_due(approval: Approval) -> bool:
    """Once, after 24 hours without an answer, or halfway to the posting time if that is sooner."""
    if approval.reminded_at or not can_decide(approval):
        return False
    wait = min(REMIND_AFTER, (approval.post.scheduled_at - approval.created_at) / 2)
    return datetime.now(UTC) >= approval.created_at + wait


def can_decide(approval: Approval) -> bool:
    post = approval.post
    return (
        approval.decision is None
        and post.status == PostStatus.AWAITING_APPROVAL
        and post.scheduled_at > datetime.now(UTC)
    )


def show(request: Request, approval: Approval | None, status_code: int = 200, **extra):
    context = {"approval": approval, "quick_reasons": QUICK_REASONS, "max_comment": MAX_COMMENT, **extra}
    if approval:
        post = approval.post
        when = local_time(post)
        context |= {
            "post": post,
            "when": when and when.strftime("%A, %-d %B %Y at %-I:%M %p"),
            "can_decide": can_decide(approval),
            "mine": request.session.get("client") == post.business_id,  # they came from their own pages
            "last_round": approval.round == MAX_ROUNDS,
            **preview_of(post, approval.round),
        }
    return templates.TemplateResponse(request, "approve.html", context, status_code=status_code, headers=HEADERS)


Db = Annotated[Session, Depends(get_db)]


@router.get("/approve/{token}")
def approve_page(token: str, request: Request, db: Db):
    approval = db.scalar(select(Approval).where(Approval.token == token))
    return show(request, approval, 200 if approval else 404)


@router.post("/approve/{token}")
def decide(
    token: str,
    request: Request,
    db: Db,
    decision: Annotated[Decision, Form()],
    comment: Annotated[str, Form()] = "",
    quick: Annotated[list[str] | None, Form()] = None,
):
    # Lock both rows: a double tap, or a job skipping the post, has to wait for this answer
    approval = db.scalar(
        select(Approval).join(Approval.post).where(Approval.token == token).with_for_update()
    )
    if approval is None:
        return show(request, None, 404)
    if not can_decide(approval):
        return show(request, approval, 409)

    comment = comment.strip()
    if len(comment) > MAX_COMMENT:
        return show(request, approval, 422, error="That message is too long.", comment=comment[:MAX_COMMENT])
    if decision == Decision.DISAPPROVED:
        chosen = [reason for reason in QUICK_REASONS if reason in (quick or [])]
        if not chosen and not comment:
            return show(request, approval, 422, error="Please tell us what to change.")
        comment = "\n".join(filter(None, ["; ".join(chosen), comment]))

    # Read this first: a query between the changes below would save them half done
    post = approval.post
    approver = post.business.brand_profile.approver_number or "approve link"
    approval.decision = decision
    approval.reason = comment
    approval.decided_by = approver
    approval.decided_at = datetime.now(UTC)
    if decision == Decision.APPROVED:
        post.status = PostStatus.APPROVED
    elif approval.round == MAX_ROUNDS:
        post.status, post.error = PostStatus.SKIPPED, f"The client said no {MAX_ROUNDS} times."
        log.warning("Post %s skipped: disapproved %s times", post.id, MAX_ROUNDS)
    else:
        post.status = PostStatus.DISAPPROVED
    db.commit()
    # Relative link back to this page, so reloading doesn't send the form again
    return RedirectResponse(f"/approve/{token}", status_code=303, headers=HEADERS)
