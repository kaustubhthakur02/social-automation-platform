"""add feedback rules

Revision ID: e7a2c94b5d18
Revises: d4b8f61e3a70
Create Date: 2026-12-29 18:00:00

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'e7a2c94b5d18'
down_revision: str | Sequence[str] | None = 'd4b8f61e3a70'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def one_of(name: str, *values: str) -> sa.Enum:
    return sa.Enum(*values, name=name, native_enum=False, create_constraint=True, length=30)


def upgrade() -> None:
    op.add_column("approvals", sa.Column("reminded_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("approvals", sa.Column("changes", postgresql.JSONB(none_as_null=True), nullable=True))
    op.add_column("approvals", sa.Column("start_over", sa.Boolean(), server_default=sa.false(), nullable=False))
    op.create_table(
        "feedback_rules",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("business_id", sa.Integer(), nullable=False),
        sa.Column("approval_id", sa.Integer(), nullable=True),
        sa.Column("category", one_of("category", "text", "photo", "design"), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column(
            "measure",
            one_of("measure", "slide_headline", "slide_text", "instagram_caption", "facebook_caption"),
            nullable=True,
        ),
        sa.Column("max_words", sa.Integer(), nullable=True),
        sa.Column("active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("(measure IS NULL) = (max_words IS NULL)", name=op.f("ck_feedback_rules_limit_is_complete")),
        sa.CheckConstraint("max_words > 0", name=op.f("ck_feedback_rules_limit_is_positive")),
        sa.ForeignKeyConstraint(
            ["approval_id"], ["approvals.id"], name=op.f("fk_feedback_rules_approval_id_approvals"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["business_id"], ["businesses.id"], name=op.f("fk_feedback_rules_business_id_businesses"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_feedback_rules")),
    )
    op.create_index(op.f("ix_feedback_rules_business_id"), "feedback_rules", ["business_id"])


def downgrade() -> None:
    op.drop_table("feedback_rules")
    op.drop_column("approvals", "start_over")
    op.drop_column("approvals", "changes")
    op.drop_column("approvals", "reminded_at")
