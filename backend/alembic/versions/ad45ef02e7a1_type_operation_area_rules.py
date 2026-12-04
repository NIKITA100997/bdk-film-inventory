"""Add conditional work areas to operation templates."""
import sqlalchemy as sa
from alembic import op

revision = "ad45ef02e7a1"
down_revision = "d7e3ca019f62"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("item_type_operations", sa.Column("area_rules", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("item_type_operations", "area_rules")
