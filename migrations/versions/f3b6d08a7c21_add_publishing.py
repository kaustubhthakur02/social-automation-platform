"""add social accounts and publications

Revision ID: f3b6d08a7c21
Revises: e7a2c94b5d18
Create Date: 2026-12-29 21:00:00

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'f3b6d08a7c21'
down_revision: str | Sequence[str] | None = 'e7a2c94b5d18'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def one_of(name: str, *values: str) -> sa.Enum:
    return sa.Enum(*values, name=name, native_enum=False, create_constraint=True, length=30)


def timestamps() -> list[sa.Column]:
    return [
        sa.Column(name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False)
        for name in ("created_at", "updated_at")
    ]


def upgrade() -> None:
    op.create_table(
        "social_accounts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("business_id", sa.Integer(), nullable=False),
        sa.Column("platform", one_of("platform", "instagram", "facebook"), nullable=False),
        sa.Column("provider", one_of("provider", "meta", "buffer"), nullable=False),
        sa.Column("external_id", sa.String(100), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        *timestamps(),
        sa.ForeignKeyConstraint(
            ["business_id"], ["businesses.id"], name=op.f("fk_social_accounts_business_id_businesses"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_social_accounts")),
        sa.UniqueConstraint("business_id", "platform", name=op.f("uq_social_accounts_business_id")),
        sa.UniqueConstraint("platform", "external_id", name=op.f("uq_social_accounts_platform")),
    )
    op.create_table(
        "publications",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("post_id", sa.Integer(), nullable=False),
        sa.Column("platform", one_of("platform", "instagram", "facebook"), nullable=False),
        sa.Column(
            "status",
            one_of("status", "pending", "sending", "processing", "published", "failed", "unsure"),
            nullable=False,
        ),
        sa.Column("provider", one_of("provider", "meta", "buffer"), nullable=True),
        sa.Column("account_name", sa.String(200), nullable=True),
        sa.Column("external_id", sa.String(200), nullable=True),
        sa.Column("link", sa.String(1000), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("tries", sa.Integer(), server_default="0", nullable=False),
        sa.Column("try_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        *timestamps(),
        sa.CheckConstraint("status != 'pending' OR try_at IS NOT NULL", name=op.f("ck_publications_pending_has_time")),
        sa.CheckConstraint("starts_with(link, 'https://')", name=op.f("ck_publications_link_is_https")),
        sa.ForeignKeyConstraint(
            ["post_id"], ["posts.id"], name=op.f("fk_publications_post_id_posts"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_publications")),
        sa.UniqueConstraint("post_id", "platform", name=op.f("uq_publications_post_id")),
    )
    op.create_index(op.f("ix_publications_status"), "publications", ["status"])


def downgrade() -> None:
    op.drop_table("publications")
    op.drop_table("social_accounts")
