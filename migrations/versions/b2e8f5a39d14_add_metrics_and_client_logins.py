"""add metrics and client logins

Revision ID: b2e8f5a39d14
Revises: a9d4c1f7e362
Create Date: 2026-12-29 23:00:00

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'b2e8f5a39d14'
down_revision: str | Sequence[str] | None = 'a9d4c1f7e362'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("businesses", sa.Column("login_name", sa.String(100), nullable=True))
    op.add_column("businesses", sa.Column("login_hash", sa.String(300), nullable=True))
    op.create_unique_constraint(op.f("uq_businesses_login_name"), "businesses", ["login_name"])
    op.add_column("publications", sa.Column("track_error", sa.Text(), nullable=True))
    op.create_table(
        "metrics",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("post_id", sa.Integer(), nullable=False),
        sa.Column(
            "platform",
            sa.Enum("instagram", "facebook", name="platform", native_enum=False, create_constraint=True, length=30),
            nullable=False,
        ),
        sa.Column("typed", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        *(sa.Column(name, sa.Integer(), nullable=True) for name in ("reach", "views", "likes", "comments", "shares", "saves")),
        *(
            sa.Column(name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False)
            for name in ("created_at", "updated_at")
        ),
        sa.CheckConstraint(
            "least(reach, views, likes, comments, shares, saves) >= 0",
            name=op.f("ck_metrics_numbers_not_negative"),
        ),
        sa.ForeignKeyConstraint(["post_id"], ["posts.id"], name=op.f("fk_metrics_post_id_posts"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_metrics")),
        sa.UniqueConstraint("post_id", "platform", "typed", "day", name=op.f("uq_metrics_post_id")),
    )


def downgrade() -> None:
    op.drop_table("metrics")
    op.drop_column("publications", "track_error")
    op.drop_constraint(op.f("uq_businesses_login_name"), "businesses")
    op.drop_column("businesses", "login_hash")
    op.drop_column("businesses", "login_name")
