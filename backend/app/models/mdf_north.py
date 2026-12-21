from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, Date, DateTime, ForeignKey, Numeric, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class MdfPosition(Base):
    __tablename__ = "mdf_north_positions"
    __table_args__ = (
        UniqueConstraint("item_id", "thickness_mm", "width_mm", "length_mm"),
        CheckConstraint("thickness_mm > 0 AND width_mm > 0 AND length_mm > 0"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("items.id"), index=True)
    thickness_mm: Mapped[Decimal] = mapped_column(Numeric(8, 2))
    width_mm: Mapped[int]
    length_mm: Mapped[int]


class MdfMove(Base):
    __tablename__ = "mdf_north_moves"
    __table_args__ = (CheckConstraint("quantity <> 0"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    document: Mapped[str] = mapped_column(String(36), index=True)
    position_id: Mapped[int] = mapped_column(ForeignKey("mdf_north_positions.id"), index=True)
    request_id: Mapped[int | None] = mapped_column(ForeignKey("purchase_requests.id"), index=True)
    reversal_of: Mapped[int | None] = mapped_column(ForeignKey("mdf_north_moves.id"), unique=True)
    kind: Mapped[str] = mapped_column(String(16))
    quantity: Mapped[int]
    day: Mapped[date] = mapped_column(Date, index=True)
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    note: Mapped[str | None] = mapped_column(String(255))
