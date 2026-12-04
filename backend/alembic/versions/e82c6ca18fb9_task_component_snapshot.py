"""Capture the component list of already-issued production orders."""

import sqlalchemy as sa
from alembic import op

revision = "e82c6ca18fb9"
down_revision = "ad45ef02e7a1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("production_task_lines", sa.Column("component_snapshot", sa.JSON(), nullable=True))
    op.execute("""
        WITH first_stages AS (
            SELECT DISTINCT ON (item_id) item_id, id
            FROM part_stages
            WHERE item_id IS NOT NULL
            ORDER BY item_id, sequence_order, id
        ), components AS (
            SELECT c.parent_item_id, json_agg(json_build_object(
                'component_item_id', c.component_item_id,
                'qty_per_unit', c.qty_per_unit,
                'alt_group', c.alt_group,
                'from_defect', c.from_defect,
                'stage_id', coalesce(c.stage_id, parent_stage.id),
                'print_name', CASE WHEN child_stage.id IS NULL AND kind.code IN ('pf', 'material')
                                   THEN child.name END
            ) ORDER BY c.sort_order, c.id) AS snapshot
            FROM item_components c
            JOIN items child ON child.id = c.component_item_id
            JOIN item_kinds kind ON kind.id = child.kind_id
            LEFT JOIN first_stages child_stage ON child_stage.item_id = child.id
            LEFT JOIN first_stages parent_stage ON parent_stage.item_id = c.parent_item_id
            GROUP BY c.parent_item_id
        )
        UPDATE production_task_lines line
        SET component_snapshot = coalesce((
            SELECT snapshot FROM components WHERE parent_item_id = stage.item_id
        ), '[]'::json)
        FROM part_stages stage, production_tasks task
        WHERE stage.id = line.part_stage_id AND stage.item_id IS NOT NULL
          AND task.id = line.task_id AND task.production_order_id IS NOT NULL
    """)


def downgrade() -> None:
    op.drop_column("production_task_lines", "component_snapshot")
