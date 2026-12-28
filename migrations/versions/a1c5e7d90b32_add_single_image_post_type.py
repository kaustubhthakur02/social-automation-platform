"""add single image post type

Revision ID: a1c5e7d90b32
Revises: 76fbc6cc7379
Create Date: 2026-12-28 20:00:00

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'a1c5e7d90b32'
down_revision: str | Sequence[str] | None = '76fbc6cc7379'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def allow_types(types: str) -> None:
    """Written by hand: autogenerate doesn't notice new enum values."""
    op.drop_constraint(op.f("ck_posts_type"), "posts", type_="check")
    op.create_check_constraint(op.f("ck_posts_type"), "posts", f"type IN ({types})")


def upgrade() -> None:
    """Upgrade schema."""
    allow_types("'single', 'carousel', 'reel'")


def downgrade() -> None:
    """Downgrade schema. Stops with an error if single image posts exist: change or delete those first."""
    allow_types("'carousel', 'reel'")
