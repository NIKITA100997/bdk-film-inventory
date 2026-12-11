"""Freeze route revisions and sites for existing production tasks."""
from alembic import op
import sqlalchemy as sa

revision = "df4c29be01a2"
down_revision = "c42bd981af73"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("production_tasks", sa.Column("site_snapshot", sa.JSON()))
    op.add_column("production_task_lines", sa.Column("route_snapshot", sa.JSON()))
    op.execute("""
        WITH locations AS (
            SELECT t.id, physical.site_id AS physical_id, site.id AS site_id, site.name AS site_name,
                CASE WHEN COALESCE(t.lam_area, t.area) IN (
                    'fabrika','frezerovka_laminirovannykh_paneley','frezerovka_perimetra_shchitov','frezerovka_pod_zamok'
                ) THEN 2 ELSE 1 END AS fallback
            FROM production_tasks t
            LEFT JOIN areas physical ON physical.code = t.area
            LEFT JOIN areas destination ON destination.code = COALESCE(t.lam_area, t.area)
            LEFT JOIN sites site ON site.id = destination.site_id
        )
        UPDATE production_tasks t
        SET site_snapshot = json_build_object(
            'id', COALESCE(loc.site_id, loc.fallback),
            'name', COALESCE(loc.site_name, CASE WHEN loc.fallback = 2 THEN 'Фабрика' ELSE 'Северный' END),
            'physical_id', loc.physical_id
        )
        FROM locations loc WHERE loc.id = t.id
    """)
    op.execute("""
        WITH routes AS (
            SELECT s.item_id, json_agg(json_build_object(
                'id', s.id, 'item_id', s.item_id, 'part_id', s.part_id,
                'sequence_order', s.sequence_order, 'code', s.code, 'name', s.name,
                'area', s.area, 'role', s.role
            ) ORDER BY s.sequence_order, s.id) AS stages,
            min(s.id) FILTER (WHERE s.sequence_order = first_position.sequence_order) AS first_id
            FROM part_stages s
            JOIN (SELECT item_id, min(sequence_order) AS sequence_order FROM part_stages GROUP BY item_id)
                 AS first_position ON first_position.item_id = s.item_id
            GROUP BY s.item_id
        )
        UPDATE production_task_lines AS line
        SET route_snapshot = json_build_object(
                'stages', r.stages, 'shield_panel',
                COALESCE(ty.name IN ('Панель щитовая фрезерованная','Панель щитовая ламинированная'), FALSE)
            ),
            component_snapshot = CASE WHEN line.component_snapshot IS NULL OR line.component_snapshot::text = 'null'
                THEN COALESCE((
                    SELECT json_agg(json_build_object(
                        'component_item_id', c.component_item_id, 'qty_per_unit', c.qty_per_unit,
                        'alt_group', c.alt_group, 'from_defect', c.from_defect,
                        'stage_id', COALESCE(c.stage_id, r.first_id)
                    ) ORDER BY c.sort_order, c.id)
                    FROM item_components c WHERE c.parent_item_id = r.item_id
                ), '[]'::json)
                ELSE line.component_snapshot END
        FROM part_stages s JOIN routes r ON r.item_id=s.item_id
        JOIN items i ON i.id=s.item_id LEFT JOIN item_types ty ON ty.id=i.type_id
        WHERE line.part_stage_id = s.id
    """)


def downgrade():
    op.drop_column("production_task_lines", "route_snapshot")
    op.drop_column("production_tasks", "site_snapshot")
