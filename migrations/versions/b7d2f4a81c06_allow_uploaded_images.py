"""allow uploaded images

Revision ID: b7d2f4a81c06
Revises: a1c5e7d90b32
Create Date: 2026-12-28 20:30:00

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'b7d2f4a81c06'
down_revision: str | Sequence[str] | None = 'a1c5e7d90b32'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD, NEW = op.f("ck_generated_assets_file_url_is_https"), op.f("ck_generated_assets_file_url_is_public")


def upgrade() -> None:
    """Written by hand: autogenerate doesn't notice CHECK changes."""
    op.drop_constraint(OLD, "generated_assets", type_="check")
    op.create_check_constraint(
        NEW, "generated_assets", "starts_with(file_url, 'https://') OR starts_with(file_url, '/media/')"
    )


def downgrade() -> None:
    """Stops with an error if uploaded images exist: remove those first."""
    op.drop_constraint(NEW, "generated_assets", type_="check")
    op.create_check_constraint(OLD, "generated_assets", "starts_with(file_url, 'https://')")
