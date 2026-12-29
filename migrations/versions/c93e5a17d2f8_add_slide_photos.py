"""add slide photos

Revision ID: c93e5a17d2f8
Revises: b7d2f4a81c06
Create Date: 2026-12-29 07:00:00

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'c93e5a17d2f8'
down_revision: str | Sequence[str] | None = 'b7d2f4a81c06'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KIND, FILE_OR_TEXT = op.f("ck_generated_assets_kind"), op.f("ck_generated_assets_file_or_text")


def allow(kinds: str, files: str) -> None:
    """Written by hand: autogenerate doesn't notice CHECK changes."""
    op.drop_constraint(KIND, "generated_assets", type_="check")
    op.create_check_constraint(KIND, "generated_assets", f"kind IN ({kinds})")
    op.drop_constraint(FILE_OR_TEXT, "generated_assets", type_="check")
    op.create_check_constraint(
        FILE_OR_TEXT,
        "generated_assets",
        f"(kind IN ({files}) AND file_url IS NOT NULL AND text IS NULL)"
        f" OR (kind NOT IN ({files}) AND text IS NOT NULL AND file_url IS NULL)",
    )


def upgrade() -> None:
    allow(
        "'slide', 'reel', 'instagram_caption', 'facebook_caption', 'slide_text', 'photo'",
        "'slide', 'reel', 'photo'",
    )
    op.add_column("generated_assets", sa.Column("drawn", sa.Boolean(), server_default=sa.false(), nullable=False))


def downgrade() -> None:
    """Stops with an error if slide photos exist: remove those first."""
    op.drop_column("generated_assets", "drawn")
    allow("'slide', 'reel', 'instagram_caption', 'facebook_caption', 'slide_text'", "'slide', 'reel'")
