"""Move home warehouse film supply into the area profile."""
from alembic import op
import sqlalchemy as sa

revision = "4aa39fc0e81d"
down_revision = "09aa27a74bb1"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("areas", sa.Column("film_issue_from_home", sa.Boolean(), server_default=sa.false(), nullable=False))
    op.execute("""
        UPDATE areas a SET film_issue_from_home = true
        FROM sites s WHERE a.site_id = s.id AND s.name = 'Фабрика'
    """)


def downgrade():
    op.drop_column("areas", "film_issue_from_home")
