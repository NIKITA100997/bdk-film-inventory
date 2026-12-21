"""Independent sheet inventory for MDF at Severny."""

from alembic import op
import sqlalchemy as sa

from app.models.mdf_north import MdfMove, MdfPosition

revision: str = "a04e631c7d92"
down_revision: str = "f4bd07c19e36"


def upgrade() -> None:
    MdfPosition.__table__.create(op.get_bind())
    op.add_column("purchase_requests", sa.Column("mdf_position_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "fk_purchase_requests_mdf_position", "purchase_requests", "mdf_north_positions", ["mdf_position_id"], ["id"]
    )
    MdfMove.__table__.create(op.get_bind())


def downgrade() -> None:
    MdfMove.__table__.drop(op.get_bind())
    op.drop_constraint("fk_purchase_requests_mdf_position", "purchase_requests", type_="foreignkey")
    op.drop_column("purchase_requests", "mdf_position_id")
    MdfPosition.__table__.drop(op.get_bind())
