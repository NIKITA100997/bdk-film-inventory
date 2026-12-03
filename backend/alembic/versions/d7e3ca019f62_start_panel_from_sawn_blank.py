"""Remember when a new panel task starts from an already sawn blank."""

import sqlalchemy as sa
from alembic import op

revision = "d7e3ca019f62"
down_revision = "c1f9a8d2e3b4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "production_task_lines",
        sa.Column("starts_part_after_blank", sa.Boolean(), server_default=sa.false(), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("production_task_lines", "starts_part_after_blank")
