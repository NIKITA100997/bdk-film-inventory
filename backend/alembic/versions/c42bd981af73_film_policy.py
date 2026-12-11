"""Configure film accounting and freeze the policy of existing task lines."""
from alembic import op
import sqlalchemy as sa

revision = "c42bd981af73"
down_revision = "b7e4a96f301d"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("areas", sa.Column("film_report_mode", sa.String(24)))
    op.add_column("areas", sa.Column("film_stage_mode", sa.String(24), nullable=False, server_default="tech_stage"))
    op.add_column("areas", sa.Column("film_stock_source", sa.String(24), nullable=False, server_default="area"))
    op.add_column("part_stages", sa.Column("film_report_mode", sa.String(24)))
    op.add_column("part_stages", sa.Column("film_stock_source", sa.String(24)))
    op.add_column("production_task_lines", sa.Column("film_policy_snapshot", sa.JSON()))
    op.execute("""
        UPDATE areas SET film_stage_mode = 'separate_cut', film_stock_source = 'area_and_home'
        WHERE code = 'fabrika'
    """)
    op.execute("""
        UPDATE production_task_lines AS line
        SET film_policy_snapshot = json_build_object(
            'mode', CASE WHEN line.part_stage_id IS NOT NULL THEN area.film_stage_mode
                         WHEN area.requires_roll_on_report THEN 'selected_unit' ELSE 'fifo' END,
            'stock_source', CASE WHEN line.part_stage_id IS NULL THEN area.film_stock_source ELSE 'area' END,
            'warehouse_id', CASE WHEN line.part_stage_id IS NULL AND area.film_stock_source = 'area_and_home'
                                 THEN site.warehouse_id END,
            'cut_on_site', area.film_cut_on_site
        )
        FROM production_tasks AS task
        JOIN areas AS area ON area.code = task.area
        LEFT JOIN sites AS site ON site.id = area.site_id
        WHERE line.task_id = task.id
    """)


def downgrade():
    op.drop_column("production_task_lines", "film_policy_snapshot")
    op.drop_column("part_stages", "film_stock_source")
    op.drop_column("part_stages", "film_report_mode")
    op.drop_column("areas", "film_stock_source")
    op.drop_column("areas", "film_stage_mode")
    op.drop_column("areas", "film_report_mode")
