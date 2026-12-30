"""Sales shipping slots on customer orders."""

import sqlalchemy as sa
from alembic import op

revision = "6ef5ab210c29"
down_revision = "a04e631c7d92"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("customer_orders", sa.Column("shipping_slots", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("customer_orders", "shipping_slots")
