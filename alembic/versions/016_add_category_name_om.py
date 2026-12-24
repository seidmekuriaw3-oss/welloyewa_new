"""Add Afaan Oromo category names."""

import sqlalchemy as sa

from alembic import op

revision = "016_add_category_name_om"
down_revision = "015_user_token_revocation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("categories", sa.Column("name_om", sa.String(length=100), nullable=True))


def downgrade() -> None:
    op.drop_column("categories", "name_om")
