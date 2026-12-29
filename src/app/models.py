"""Database tables (Django's models.py). After a change, create a migration with Alembic."""

import secrets
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
    true,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class PostType(StrEnum):
    SINGLE = "single"  # one image
    CAROUSEL = "carousel"
    REEL = "reel"

    @property
    def label(self) -> str:
        return "Single image" if self is PostType.SINGLE else self.value.capitalize()


class PostStatus(StrEnum):
    """The life of a post (ARCHITECTURE.md, section 4). Jobs pick their work by status."""

    PLANNED = "planned"
    SYNCED = "synced"
    INPUT_ERROR = "input_error"
    PREPARING = "preparing"
    PREPARE_FAILED = "prepare_failed"
    PREPARED = "prepared"  # there is something to approve
    AWAITING_APPROVAL = "awaiting_approval"
    DISAPPROVED = "disapproved"
    APPROVED = "approved"
    READY = "ready"  # approved and checked; only these are published
    PUBLISHING = "publishing"
    PUBLISH_FAILED = "publish_failed"
    PUBLISHED = "published"
    TRACKED = "tracked"
    SKIPPED = "skipped"


class Decision(StrEnum):
    APPROVED = "approved"
    DISAPPROVED = "disapproved"


class AssetKind(StrEnum):
    SLIDE = "slide"
    REEL = "reel"
    INSTAGRAM_CAPTION = "instagram_caption"  # captions include their hashtags
    FACEBOOK_CAPTION = "facebook_caption"
    SLIDE_TEXT = "slide_text"  # what to draw on a slide: the headline, a line break, then the body
    PHOTO = "photo"  # the picture behind the slide with the same position, kept so it can be drawn again


class LessonCategory(StrEnum):
    TEXT = "text"  # the AI follows these
    PHOTO = "photo"  # the rest are notes for the person who picks the photos and colours
    DESIGN = "design"


class Measure(StrEnum):
    """Texts whose length a lesson can limit. The checker enforces it."""

    SLIDE_HEADLINE = "slide_headline"
    SLIDE_TEXT = "slide_text"
    INSTAGRAM_CAPTION = "instagram_caption"
    FACEBOOK_CAPTION = "facebook_caption"

    @property
    def label(self) -> str:
        return {"slide_headline": "Slide headline", "slide_text": "Slide text"}.get(
            self.value, self.value.replace("_", " ").capitalize()
        )


class Platform(StrEnum):
    INSTAGRAM = "instagram"
    FACEBOOK = "facebook"

    @property
    def label(self) -> str:
        return self.value.capitalize()


class Provider(StrEnum):
    """What we publish through."""

    META = "meta"  # our own Meta app
    BUFFER = "buffer"


class PublicationStatus(StrEnum):
    PENDING = "pending"  # goes out at try_at
    SENDING = "sending"  # saved before the call, so a crash can't lead to posting twice
    PROCESSING = "processing"  # Buffer has it, and is putting it online
    PUBLISHED = "published"
    FAILED = "failed"  # not online; a person decides
    UNSURE = "unsure"  # may be online: only a person may try again


class Quality(StrEnum):
    PREVIEW = "preview"
    FINAL = "final"


def choices(enum: type[StrEnum], name: str) -> Enum:
    """Text column limited to the enum's values (Django's choices, but the database checks it too).

    Alembic doesn't notice new values: write that migration's CHECK change by hand.
    """
    return Enum(
        enum,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=30,
        values_callable=lambda e: [member.value for member in e],
    )


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Business(TimestampMixin, Base):
    """One client."""

    __tablename__ = "businesses"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    industry: Mapped[str] = mapped_column(String(50))  # matches a folder in packs/
    timezone: Mapped[str] = mapped_column(String(64))
    sheet_id: Mapped[str | None] = mapped_column(String(200))
    drive_folder_id: Mapped[str | None] = mapped_column(String(200))
    approval_mode: Mapped[str] = mapped_column(String(20))  # where approvals happen: web or whatsapp
    monthly_ai_limit_usd: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    # The client's own login, which shows only this client. Set together on the client's Login page
    login_name: Mapped[str | None] = mapped_column(String(100), unique=True)  # lower case
    login_hash: Mapped[str | None] = mapped_column(String(300))

    brand_profile: Mapped["BrandProfile"] = relationship(
        back_populates="business", cascade="all, delete-orphan", passive_deletes=True
    )
    accounts: Mapped[list["SocialAccount"]] = relationship(
        back_populates="business", cascade="all, delete-orphan", passive_deletes=True, order_by="SocialAccount.platform.desc()"
    )


class SocialAccount(TimestampMixin, Base):
    """The Instagram or Facebook account where a client's posts are published. The keys are in .env, not here."""

    __tablename__ = "social_accounts"
    __table_args__ = (
        UniqueConstraint("business_id", "platform"),
        # An account belongs to one client, so a post can never appear on another client's page
        UniqueConstraint("platform", "external_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id", ondelete="CASCADE"))
    platform: Mapped[Platform] = mapped_column(choices(Platform, "platform"))
    provider: Mapped[Provider] = mapped_column(choices(Provider, "provider"))
    external_id: Mapped[str] = mapped_column(String(100))  # Buffer's channel id, or Meta's account or Page id
    name: Mapped[str] = mapped_column(String(200))

    business: Mapped[Business] = relationship(back_populates="accounts")


class BrandProfile(TimestampMixin, Base):
    """That client's identity. Exactly one per business."""

    __tablename__ = "brand_profiles"

    id: Mapped[int] = mapped_column(primary_key=True)
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id", ondelete="CASCADE"), unique=True)
    facts: Mapped[dict[str, Any]] = mapped_column(JSONB)
    services: Mapped[list[str]] = mapped_column(JSONB)
    tone: Mapped[str] = mapped_column(Text)
    language: Mapped[str] = mapped_column(String(50))
    closing_line: Mapped[str] = mapped_column(Text)
    hashtags: Mapped[list[str]] = mapped_column(JSONB)
    banned_claims: Mapped[list[str]] = mapped_column(JSONB)
    colours: Mapped[dict[str, str]] = mapped_column(JSONB)
    fonts: Mapped[dict[str, str]] = mapped_column(JSONB)
    logo: Mapped[str | None] = mapped_column(String(500))
    music: Mapped[str | None] = mapped_column(String(500))  # /media/... behind every Reel
    style_guide: Mapped[str] = mapped_column(Text)
    extra_instructions: Mapped[str] = mapped_column(Text)
    approver_number: Mapped[str | None] = mapped_column(String(15))
    posting_times: Mapped[list[str]] = mapped_column(JSONB)  # "HH:MM" in the business's timezone

    business: Mapped[Business] = relationship(back_populates="brand_profile")


class Post(TimestampMixin, Base):
    """One planned post, usually from one row of the business's Sheet."""

    __tablename__ = "posts"
    __table_args__ = (
        # A bad Sheet row is still saved, so its error can be shown. Any other post needs both values.
        CheckConstraint(
            "status IN ('planned', 'input_error', 'skipped') OR (type IS NOT NULL AND scheduled_at IS NOT NULL)",
            name="type_and_time_set",
        ),
        Index("ix_posts_status_scheduled_at", "status", "scheduled_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id", ondelete="CASCADE"), index=True)
    topic: Mapped[str] = mapped_column(String(300))
    type: Mapped[PostType | None] = mapped_column(choices(PostType, "type"))
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # always timezone-aware
    notes: Mapped[str] = mapped_column(Text, default="")
    drive_folder: Mapped[str | None] = mapped_column(String(300))
    urgent: Mapped[bool] = mapped_column(default=False)
    status: Mapped[PostStatus] = mapped_column(choices(PostStatus, "status"), default=PostStatus.PLANNED)
    error: Mapped[str | None] = mapped_column(Text)  # why it is input_error or ..._failed
    sheet_row: Mapped[int | None]

    business: Mapped[Business] = relationship()
    approvals: Mapped[list["Approval"]] = relationship(
        back_populates="post", cascade="all, delete-orphan", passive_deletes=True, order_by="Approval.round"
    )
    assets: Mapped[list["GeneratedAsset"]] = relationship(
        back_populates="post", cascade="all, delete-orphan", passive_deletes=True, order_by="GeneratedAsset.position"
    )
    photos: Mapped[list["MediaAsset"]] = relationship(
        cascade="all, delete-orphan", passive_deletes=True, order_by="MediaAsset.position"
    )
    publications: Mapped[list["Publication"]] = relationship(
        back_populates="post", cascade="all, delete-orphan", passive_deletes=True, order_by="Publication.platform.desc()"
    )


MAX_ROUNDS = 3  # the first version plus 2 remakes


class Approval(TimestampMixin, Base):
    """One round of asking for approval. Created when we ask; decision stays empty until they answer."""

    __tablename__ = "approvals"
    __table_args__ = (
        UniqueConstraint("post_id", "round"),
        CheckConstraint(f"round BETWEEN 1 AND {MAX_ROUNDS}", name="round_limit"),
        CheckConstraint("(decision IS NULL) = (decided_at IS NULL)", name="decided_at_matches_decision"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    post_id: Mapped[int] = mapped_column(ForeignKey("posts.id", ondelete="CASCADE"))
    round: Mapped[int] = mapped_column(default=1)  # shows the GeneratedAssets with this version
    # Random part of the approve page's link. Anyone who has it can decide, so never log it.
    token: Mapped[str] = mapped_column(String(64), unique=True, default=lambda: secrets.token_urlsafe(32))
    decision: Mapped[Decision | None] = mapped_column(choices(Decision, "decision"))
    reason: Mapped[str] = mapped_column(Text, default="")  # why not, or an optional comment when approved
    decided_by: Mapped[str | None] = mapped_column(String(200))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reminded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # What the comment asks for: {"slides": [2], "captions": false, "photos": [], "for_person": ""}.
    # Empty until feedback.py has read the comment
    changes: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    # The topic, type or notes were edited after this answer, so nothing of this version is reused
    start_over: Mapped[bool] = mapped_column(default=False, server_default=false())

    post: Mapped[Post] = relationship(back_populates="approvals")


class FeedbackRule(TimestampMixin, Base):
    """One lesson from a client's feedback, used in every new post of that client only.

    With a measure it is a word limit; the text then only says so in words.
    """

    __tablename__ = "feedback_rules"
    __table_args__ = (
        CheckConstraint("(measure IS NULL) = (max_words IS NULL)", name="limit_is_complete"),
        CheckConstraint("max_words > 0", name="limit_is_positive"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id", ondelete="CASCADE"), index=True)
    # The answer it came from; empty when a person typed it
    approval_id: Mapped[int | None] = mapped_column(ForeignKey("approvals.id", ondelete="SET NULL"))
    category: Mapped[LessonCategory] = mapped_column(choices(LessonCategory, "category"))
    text: Mapped[str] = mapped_column(Text)
    measure: Mapped[Measure | None] = mapped_column(choices(Measure, "measure"))
    max_words: Mapped[int | None]
    active: Mapped[bool] = mapped_column(default=True, server_default=true())  # off: replaced by a newer lesson

    approval: Mapped[Approval | None] = relationship()


class GeneratedAsset(TimestampMixin, Base):
    """Something the system made for a post: a slide, a Reel or a caption.

    Each version is a complete set. When a remake changes one slide, copy the other rows to the new
    version. Never edit a version after asking for approval: people approve exactly what they saw.
    """

    __tablename__ = "generated_assets"
    __table_args__ = (
        UniqueConstraint("post_id", "version", "quality", "kind", "position"),
        CheckConstraint("version >= 1 AND position >= 1", name="numbers_start_at_1"),
        CheckConstraint(
            "(kind IN ('slide', 'reel', 'photo') AND file_url IS NOT NULL AND text IS NULL)"
            " OR (kind NOT IN ('slide', 'reel', 'photo') AND text IS NOT NULL AND file_url IS NULL)",
            name="file_or_text",
        ),
        CheckConstraint("starts_with(file_url, 'https://') OR starts_with(file_url, '/media/')", name="file_url_is_public"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    post_id: Mapped[int] = mapped_column(ForeignKey("posts.id", ondelete="CASCADE"))
    version: Mapped[int] = mapped_column(default=1)
    quality: Mapped[Quality] = mapped_column(choices(Quality, "quality"), default=Quality.PREVIEW)
    kind: Mapped[AssetKind] = mapped_column(choices(AssetKind, "kind"))
    position: Mapped[int] = mapped_column(default=1)  # slide order
    file_url: Mapped[str | None] = mapped_column(String(1000))  # or /media/... on our own site: add PUBLIC_URL before giving it to Meta
    text: Mapped[str | None] = mapped_column(Text)
    # A slide or Reel we made from its slide_text and photos, not a finished image someone uploaded
    drawn: Mapped[bool] = mapped_column(default=False, server_default=false())

    post: Mapped[Post] = relationship(back_populates="assets")


class MediaAsset(TimestampMixin, Base):
    """The client's own photo, copied from the post's Drive folder. The slides are made from these."""

    __tablename__ = "media_assets"
    __table_args__ = (UniqueConstraint("post_id", "position"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    post_id: Mapped[int] = mapped_column(ForeignKey("posts.id", ondelete="CASCADE"))
    position: Mapped[int]  # file name order
    drive_file_id: Mapped[str] = mapped_column(String(200))
    name: Mapped[str] = mapped_column(String(300))
    md5: Mapped[str] = mapped_column(String(32))  # Drive's fingerprint: shows when the photo was replaced
    file_url: Mapped[str] = mapped_column(String(1000))


class Publication(TimestampMixin, Base):
    """One post on one platform. There can be only one row for each, so it can't be published twice."""

    __tablename__ = "publications"
    __table_args__ = (
        UniqueConstraint("post_id", "platform"),
        CheckConstraint("status != 'pending' OR try_at IS NOT NULL", name="pending_has_time"),
        CheckConstraint("starts_with(link, 'https://')", name="link_is_https"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    post_id: Mapped[int] = mapped_column(ForeignKey("posts.id", ondelete="CASCADE"))
    platform: Mapped[Platform] = mapped_column(choices(Platform, "platform"))
    status: Mapped[PublicationStatus] = mapped_column(choices(PublicationStatus, "status"), index=True)
    # Where it was sent, which stays true when the client's account is changed later
    provider: Mapped[Provider | None] = mapped_column(choices(Provider, "provider"))
    account_name: Mapped[str | None] = mapped_column(String(200))
    external_id: Mapped[str | None] = mapped_column(String(200))  # the platform's or Buffer's id of the post
    link: Mapped[str | None] = mapped_column(String(1000))
    error: Mapped[str | None] = mapped_column(Text)
    tries: Mapped[int] = mapped_column(default=0, server_default="0")
    try_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # when to publish, or to try again
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # when the last try began
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    track_error: Mapped[str | None] = mapped_column(Text)  # which of its numbers we can't get, and why

    post: Mapped[Post] = relationship(back_populates="publications")


class Metric(TimestampMixin, Base):
    """The numbers of one post on one platform, as they were on one day. They are totals since it was published.

    Empty means unknown, which is not 0. It belongs to the post, not to a Publication, because a post that
    was published by hand has none.
    """

    __tablename__ = "metrics"
    __table_args__ = (
        UniqueConstraint("post_id", "platform", "typed", "day"),
        CheckConstraint(
            "least(reach, views, likes, comments, shares, saves) >= 0", name="numbers_not_negative"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    post_id: Mapped[int] = mapped_column(ForeignKey("posts.id", ondelete="CASCADE"))
    platform: Mapped[Platform] = mapped_column(choices(Platform, "platform"))
    typed: Mapped[bool] = mapped_column(default=False, server_default=false())  # by a person, not fetched
    day: Mapped[date] = mapped_column(Date)  # on the client's calendar
    reach: Mapped[int | None]  # people who saw it
    views: Mapped[int | None]
    likes: Mapped[int | None]  # on Facebook, every kind of reaction
    comments: Mapped[int | None]
    shares: Mapped[int | None]
    saves: Mapped[int | None]


class UsageRecord(TimestampMixin, Base):
    """What one paid AI call used and cost. Kept when the post is deleted: the money was still spent."""

    __tablename__ = "usage_records"
    __table_args__ = (Index("ix_usage_records_business_id_created_at", "business_id", "created_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id", ondelete="CASCADE"))
    post_id: Mapped[int | None] = mapped_column(ForeignKey("posts.id", ondelete="SET NULL"), index=True)
    provider: Mapped[str] = mapped_column(String(50))
    model: Mapped[str] = mapped_column(String(100))
    input_tokens: Mapped[int]  # includes the cached and cache write tokens
    cached_tokens: Mapped[int]
    cache_write_tokens: Mapped[int]
    output_tokens: Mapped[int]
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6))


class RunStep(TimestampMixin, Base):
    """One step of one graph run (ARCHITECTURE.md, section 14.3). Shows which step made a bad post."""

    __tablename__ = "run_steps"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[str] = mapped_column(String(32), index=True)  # the same for every step of one run
    post_id: Mapped[int] = mapped_column(ForeignKey("posts.id", ondelete="CASCADE"), index=True)
    step: Mapped[str] = mapped_column(String(50))
    attempt: Mapped[int]
    input_summary: Mapped[str] = mapped_column(Text)
    output_summary: Mapped[str] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    duration_ms: Mapped[int]
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    prompt_version: Mapped[str] = mapped_column(String(20))
