"""Фактическое количество при возврате ПФ.

Revision ID: d9a7f520cb83
Revises: c6f0923ae17b
"""
from alembic import op
import sqlalchemy as sa

revision = "d9a7f520cb83"
down_revision = "c6f0923ae17b"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("part_unit_events", sa.Column("moved_pieces", sa.Numeric(12, 2)))


def downgrade():
    op.drop_column("part_unit_events", "moved_pieces")
