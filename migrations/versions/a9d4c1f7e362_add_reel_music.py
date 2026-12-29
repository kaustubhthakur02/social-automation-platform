"""add reel music

Revision ID: a9d4c1f7e362
Revises: f3b6d08a7c21
Create Date: 2026-12-29 22:00:00

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'a9d4c1f7e362'
down_revision: str | Sequence[str] | None = 'f3b6d08a7c21'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("brand_profiles", sa.Column("music", sa.String(500), nullable=True))


def downgrade() -> None:
    op.drop_column("brand_profiles", "music")
