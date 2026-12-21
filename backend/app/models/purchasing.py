"""Закупки (5.5/6.1 ТЗ) — заявка снабженцу/закупщику на недостающий
материал. Привязана к группе материал+цвет+толщина (той же, что и строка
недельной заявки на плёнку — производитель на этом этапе ещё не выбран).
Закрывается вручную либо автоматически при ближайшей приёмке этой же
группы материала (см. services/purchasing.py)."""

from datetime import date, datetime

from sqlalchemy import Date, DateTime, ForeignKey, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.db.base import Base


class Supplier(Base):
    """Поставщик (раздел про историю цен и сроков) — отдельная от
    Manufacturer сущность: производитель плёнки — кто её сделал, поставщик —
    у кого её закупает снабженец. Одна и та же плёнка может приходить от
    разных поставщиков по разной цене/срокам."""

    __tablename__ = "suppliers"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255), unique=True)
    contact: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(default=True)


class SupplierOrder(Base):
    """Заказ поставщику (раздел про экран снабженца) — группирует
    несколько заявок (в т.ч. с цеха, под разные задания, иногда разной
    номенклатуры) в один заказ одному поставщику. Без своего статуса и
    цены: статус вычисляется из заявок этого заказа (открыт, пока хоть
    одна из них open), цена по-прежнему на PurchaseRequest.price_per_m2 —
    объединение не меняет, как заявки закрываются приёмкой/по УПД."""

    __tablename__ = "supplier_orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    supplier_id: Mapped[int] = mapped_column(ForeignKey("suppliers.id"))
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PurchaseRequest(Base):
    __tablename__ = "purchase_requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    mdf_position_id: Mapped[int | None] = mapped_column(ForeignKey("mdf_north_positions.id"))
    # плёнка — материал+цвет+толщина и м²; любая другая позиция (14.10) —
    # item_id, quantity в её единице, price_per_unit; поля плёнки тогда пусты
    material_id: Mapped[int | None] = mapped_column(ForeignKey("materials.id"), nullable=True)
    color_id: Mapped[int | None] = mapped_column(ForeignKey("colors.id"), nullable=True)
    thickness_id: Mapped[int | None] = mapped_column(ForeignKey("thicknesses.id"), nullable=True)
    requested_area_m2: Mapped[float | None] = mapped_column(Numeric(12, 2), nullable=True)
    # корзина в «Остатках» (22.10): заказ метрами рулона заданной ширины; м² = м × ширина
    requested_length_m: Mapped[float | None] = mapped_column(Numeric(12, 2), nullable=True)
    width_mm: Mapped[float | None] = mapped_column(Numeric(10, 2), nullable=True)
    item_id: Mapped[int | None] = mapped_column(ForeignKey("items.id"), nullable=True, index=True)
    quantity: Mapped[float | None] = mapped_column(Numeric(14, 3), nullable=True)
    price_per_unit: Mapped[float | None] = mapped_column(Numeric(14, 4), nullable=True)
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="open")  # open / closed
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Заказ поставщику, в который объединена эта заявка (раздел про экран
    # снабженца) — nullable, большинство заявок сначала висят без заказа.
    order_id: Mapped[int | None] = mapped_column(ForeignKey("supplier_orders.id"), nullable=True)
    # История цен и сроков поставщика — все три необязательны: заявка может
    # быть создана раньше, чем согласована цена/выбран поставщик/названа
    # дата поставки. Фактический срок по-прежнему считается как
    # closed_at - created_at (не отдельным полем) — promised_delivery_date
    # это план поставщика, а не факт, сравнивается с closed_at при закрытии.
    supplier_id: Mapped[int | None] = mapped_column(ForeignKey("suppliers.id"), nullable=True)
    price_per_m2: Mapped[float | None] = mapped_column(Numeric(12, 2), nullable=True)
    promised_delivery_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    # Потребность, этап 2 (12.10): к какому дню нужна плёнка (первая операция заказа).
    need_by: Mapped[date | None] = mapped_column(Date, nullable=True)
    # "planner" — обычная заявка снабженца (создание вручную на этом
    # экране); "shop_floor" — создана кнопкой на "Выдаче участку" по
    # нехватке остатка под конкретную строку задания (раздел про замену
    # "Заказов покупателей" — нехватка теперь обнаруживается в моменте
    # выдачи, не на отдельном экране планирования).
    origin: Mapped[str] = mapped_column(String(32), default="planner")
    # Проставляется при приёмке, если получатель явно связал эту заявку с
    # конкретной поставкой по УПД (раздел про ускорение приёмки) — вместо
    # только группового auto_close_on_receipt (services/purchasing.py).
    linked_upd_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
