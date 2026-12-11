"""Реквизиты отчёта в момент проведения.

Revision ID: f4bd07c19e36
Revises: d9a7f520cb83
"""
from alembic import op
import sqlalchemy as sa

revision = "f4bd07c19e36"
down_revision = "d9a7f520cb83"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "production_report_contexts",
        sa.Column("report_id", sa.Integer(), sa.ForeignKey("production_task_line_reports.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("task_id", sa.Integer(), nullable=False),
        sa.Column("task_line_id", sa.Integer(), nullable=False),
        sa.Column("operation_id", sa.Integer()),
        sa.Column("area", sa.String(128), nullable=False),
        sa.Column("order_id", sa.Integer()),
        sa.Column("order_line_id", sa.Integer()),
        sa.Column("order_line_ids", sa.JSON(), nullable=False),
    )


def downgrade():
    op.drop_table("production_report_contexts")
