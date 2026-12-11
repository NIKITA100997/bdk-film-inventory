"""Связь производственных отчётов с движениями.

Revision ID: c6f0923ae17b
Revises: 4aa39fc0e81d
"""
from alembic import op
import sqlalchemy as sa

revision = "c6f0923ae17b"
down_revision = "4aa39fc0e81d"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("part_unit_events", sa.Column("source_part_unit_id", sa.Integer()))
    op.create_foreign_key("fk_part_event_source_unit", "part_unit_events", "part_units", ["source_part_unit_id"], ["id"], ondelete="SET NULL")
    op.create_index("ix_part_unit_events_source_part_unit_id", "part_unit_events", ["source_part_unit_id"])
    op.add_column("part_unit_events", sa.Column("from_area", sa.String(128)))
    op.add_column("part_unit_events", sa.Column("to_area", sa.String(128)))
    op.add_column("fg_moves", sa.Column("transfer_key", sa.String(36)))
    op.create_index("ix_fg_moves_transfer_key", "fg_moves", ["transfer_key"])
    op.create_table(
        "production_report_movements",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("report_id", sa.Integer(), sa.ForeignKey("production_task_line_reports.id", ondelete="CASCADE"), nullable=False),
        sa.Column("part_event_id", sa.Integer(), sa.ForeignKey("part_unit_events.id", ondelete="CASCADE")),
        sa.Column("film_event_id", sa.Integer(), sa.ForeignKey("material_events.event_id", ondelete="CASCADE")),
        sa.Column("material_move_id", sa.Integer(), sa.ForeignKey("material_moves.id", ondelete="CASCADE")),
        sa.CheckConstraint(
            "(CASE WHEN part_event_id IS NULL THEN 0 ELSE 1 END + "
            "CASE WHEN film_event_id IS NULL THEN 0 ELSE 1 END + "
            "CASE WHEN material_move_id IS NULL THEN 0 ELSE 1 END) = 1",
            name="ck_report_movement_target",
        ),
        sa.UniqueConstraint("report_id", "part_event_id", name="uq_report_part_event"),
        sa.UniqueConstraint("report_id", "film_event_id", name="uq_report_film_event"),
        sa.UniqueConstraint("report_id", "material_move_id", name="uq_report_material_move"),
    )
    op.create_index("ix_production_report_movements_report_id", "production_report_movements", ["report_id"])
    op.create_index("ix_production_report_movements_part_event_id", "production_report_movements", ["part_event_id"])


def downgrade():
    op.drop_table("production_report_movements")
    op.drop_index("ix_fg_moves_transfer_key", table_name="fg_moves")
    op.drop_column("fg_moves", "transfer_key")
    op.drop_column("part_unit_events", "to_area")
    op.drop_column("part_unit_events", "from_area")
    op.drop_index("ix_part_unit_events_source_part_unit_id", table_name="part_unit_events")
    op.drop_constraint("fk_part_event_source_unit", "part_unit_events", type_="foreignkey")
    op.drop_column("part_unit_events", "source_part_unit_id")
