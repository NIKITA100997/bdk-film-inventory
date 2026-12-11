"""Move film issue and return rules into area settings."""
from alembic import op
import sqlalchemy as sa

revision = "09aa27a74bb1"
down_revision = "df4c29be01a2"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("areas", sa.Column("film_basket_accounting", sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column("areas", sa.Column("film_issue_width_tolerance_mm", sa.Numeric(10, 2)))
    op.add_column("areas", sa.Column("film_return_requires_report", sa.Boolean()))
    op.execute("""
        UPDATE areas
        SET film_basket_accounting = true,
            film_issue_width_tolerance_mm = 10,
            film_return_requires_report = requires_roll_on_report
        WHERE code = 'okutka_tsargovykh'
    """)


def downgrade():
    op.drop_column("areas", "film_return_requires_report")
    op.drop_column("areas", "film_issue_width_tolerance_mm")
    op.drop_column("areas", "film_basket_accounting")
