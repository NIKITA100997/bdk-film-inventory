"""Связи отчётов с первичными складскими движениями."""
from sqlalchemy import CheckConstraint, ForeignKey, JSON, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ProductionReportMovement(Base):
    __tablename__ = "production_report_movements"
    __table_args__ = (
        CheckConstraint(
            "(CASE WHEN part_event_id IS NULL THEN 0 ELSE 1 END + "
            "CASE WHEN film_event_id IS NULL THEN 0 ELSE 1 END + "
            "CASE WHEN material_move_id IS NULL THEN 0 ELSE 1 END) = 1",
            name="ck_report_movement_target",
        ),
        UniqueConstraint("report_id", "part_event_id", name="uq_report_part_event"),
        UniqueConstraint("report_id", "film_event_id", name="uq_report_film_event"),
        UniqueConstraint("report_id", "material_move_id", name="uq_report_material_move"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    report_id: Mapped[int] = mapped_column(ForeignKey("production_task_line_reports.id", ondelete="CASCADE"), index=True)
    part_event_id: Mapped[int | None] = mapped_column(ForeignKey("part_unit_events.id", ondelete="CASCADE"), index=True)
    film_event_id: Mapped[int | None] = mapped_column(ForeignKey("material_events.event_id", ondelete="CASCADE"))
    material_move_id: Mapped[int | None] = mapped_column(ForeignKey("material_moves.id", ondelete="CASCADE"))



class ProductionReportContext(Base):
    """Реквизиты операции на момент проведения отчёта."""

    __tablename__ = "production_report_contexts"

    report_id: Mapped[int] = mapped_column(ForeignKey("production_task_line_reports.id", ondelete="CASCADE"), primary_key=True)
    task_id: Mapped[int]
    task_line_id: Mapped[int]
    operation_id: Mapped[int | None]
    area: Mapped[str] = mapped_column(String(128))
    order_id: Mapped[int | None]
    order_line_id: Mapped[int | None]
    order_line_ids: Mapped[list[int]] = mapped_column(JSON)
