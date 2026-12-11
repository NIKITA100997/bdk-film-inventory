"""Link defect replacement tasks and temporarily hold downstream quantities."""

from alembic import op
import sqlalchemy as sa

revision = "b7e4a96f301d"
down_revision = "e82c6ca18fb9"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "defect_replacements",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("report_id", sa.Integer, sa.ForeignKey("production_task_line_reports.id"), nullable=False),
        sa.Column("order_line_id", sa.Integer, sa.ForeignKey("production_order_lines.id"), nullable=False),
        sa.Column("quantity", sa.Integer, nullable=False),
        sa.Column("final_line_id", sa.Integer, sa.ForeignKey("production_task_lines.id"), nullable=False, unique=True),
        sa.UniqueConstraint("report_id", "order_line_id"),
    )
    op.create_table(
        "defect_replacement_steps",
        sa.Column("line_id", sa.Integer, sa.ForeignKey("production_task_lines.id"), primary_key=True),
        sa.Column("replacement_id", sa.Integer, sa.ForeignKey("defect_replacements.id", ondelete="CASCADE"), nullable=False),
        sa.Column("previous_line_id", sa.Integer, sa.ForeignKey("production_task_lines.id")),
    )
    op.create_index("ix_defect_replacement_steps_replacement_id", "defect_replacement_steps", ["replacement_id"])
    op.create_table(
        "defect_replacement_holds",
        sa.Column("replacement_id", sa.Integer, sa.ForeignKey("defect_replacements.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("line_id", sa.Integer, sa.ForeignKey("production_task_lines.id"), primary_key=True),
        sa.Column("quantity", sa.Integer, nullable=False),
    )
    op.create_index("ix_defect_replacement_holds_line_id", "defect_replacement_holds", ["line_id"])


def downgrade():
    op.drop_table("defect_replacement_holds")
    op.drop_table("defect_replacement_steps")
    op.drop_table("defect_replacements")
