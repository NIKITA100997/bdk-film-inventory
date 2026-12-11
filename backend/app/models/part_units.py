import enum
from datetime import date, datetime

from sqlalchemy import Date, DateTime, Enum, ForeignKey, Numeric, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from app.db.base import Base
from app.models.dictionaries import Part, PartStage


class PartUnitStatus(str, enum.Enum):
    NA_KHRANENII = "На_хранении"
    VYDAN_UCHASTKU = "Выдан_участку"
    SPISAN = "Списан"
    # Раздел про переработку брака — резерв, НЕ потеря: партия физически
    # остаётся на месте (обычно окутка), но больше не годится для этой
    # детали. Действие "Переработать в деталь" забирает такой резерв по
    # FIFO и минтит новую партию ДРУГОЙ детали (см. recycle_part_units_fifo,
    # services/part_units.py). Не участвует ни в consume_part_units_fifo/
    # consume_defect_fifo (готовые/брак), ни в обычных выдаче/списании.
    V_PERERABOTKU = "В_переработку"


class PartUnit(Base):
    """Физическая партия деталей (лот в штуках, не поштучно-серийный учёт —
    зеркалит MaterialUnit, backend/app/models/units.py, но количество
    вместо метров и текущий этап обработки вместо ширины/длины).

    status и stage_id — две независимые оси: status — где партия физически
    находится прямо сейчас (на хранении/выдана участку/списана), stage_id —
    до какого этапа обработки она уже дошла (свой список этапов у каждой
    детали, см. PartStage). Партия может быть списана что на первом этапе
    («П/ф»), что на любом следующем — списание не привязано к конкретному
    этапу."""

    __tablename__ = "part_units"

    id: Mapped[int] = mapped_column(primary_key=True)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("part_units.id"), nullable=True)

    part_id: Mapped[int] = mapped_column(ForeignKey("parts.id"), index=True)
    part: Mapped[Part] = relationship()

    quantity_pieces: Mapped[float] = mapped_column(Numeric(12, 2))

    stage_id: Mapped[int] = mapped_column(ForeignKey("part_stages.id"))
    stage: Mapped[PartStage] = relationship()

    status: Mapped[PartUnitStatus] = mapped_column(Enum(PartUnitStatus, name="part_unit_status"))
    area: Mapped[str | None] = mapped_column(ForeignKey("areas.code"), nullable=True)

    # Свободный текст на первую версию (раздел про физический учёт деталей,
    # пилот: окутка царговых) — без отдельных стеллажей/полок для п/ф, как
    # уже есть у плёнки (Rack/StorageMap) — добавить адресное хранение
    # отдельным шагом, если появится реальная потребность.
    location_code: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # Раздел про производственные задания — для какой строки задания
    # нарезана партия (тег для прослеживаемости, как у MaterialUnit); NULL —
    # безадресный запас, нарезанный заранее.
    production_task_line_id: Mapped[int | None] = mapped_column(
        ForeignKey("production_task_lines.id", ondelete="SET NULL"), nullable=True, index=True
    )

    note: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # Раздел про совместимость с плёнкой (пометка "ламис"/"с кромкой"/
    # "аляска" и т.п.) — только видимая пометка на партии, см.
    # PartFilmRestriction; не участвует в подборе по FIFO.
    film_restriction: Mapped[str | None] = mapped_column(
        ForeignKey("part_film_restrictions.code"), nullable=True
    )

    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))

    # Раздел про учёт п/ф по FIFO — отдельно от created_at (момент записи
    # в систему, часто позже реального изготовления, см. mint_part_unit
    # "регистрация задним числом"): дата, по которой партии расходуются
    # от самой старой. _split_or_reuse копирует её в дочернюю партию при
    # дроблении — иначе FIFO-порядок ломался бы на первом же частичном
    # расходе (дочерняя партия получила бы "сегодня").
    manufactured_at: Mapped[date] = mapped_column(Date, server_default=func.current_date())
    # Себестоимость штуки, ₽ (08.10, services/lot_cost.py): копится с
    # отчётов, которые делали и переводили эту партию по этапам; куски
    # наследуют от родителя. Пусто — не считалась.
    unit_cost_rub: Mapped[float | None] = mapped_column(Numeric(14, 4), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    parent: Mapped["PartUnit | None"] = relationship(remote_side=[id])


class PartReservation(Base):
    """Резерв п/ф на задание цеха — количество, не конкретные партии (как
    резерв на заказ в 1С): партии расходуются по FIFO на участке, а резерв
    лишь закрепляет штуки остатка за заданием в расчёте потребности, чтобы
    их не считали свободными другие задания. Действует не больше остатка
    задания по детали и снимается сам по мере отчётов; резерв закрытого
    задания не учитывается (services/pf_demand.py)."""

    __tablename__ = "part_reservations"
    __table_args__ = (UniqueConstraint("task_id", "part_id", name="uq_part_reservations_task_part"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("production_tasks.id", ondelete="CASCADE"), index=True)
    part_id: Mapped[int] = mapped_column(ForeignKey("parts.id"), index=True)
    quantity_pieces: Mapped[float] = mapped_column(Numeric(12, 2))
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class PartEventType(str, enum.Enum):
    PROIZVODSTVO = "Производство"
    RAZMESHCHENIE = "Размещение"
    VYDACHA_UCHASTKU = "Выдача_участку"
    PEREKHOD_ETAPA = "Переход_этапа"
    SPISANIE = "Списание"
    ZAVERSHENIE = "Завершение"
    # Раздел про ревизию путей плёнки/п/ф — зеркалит MaterialEvent:
    # VOZVRAT — партию физически вернули на склад, не использовав (или
    # использовав частично), не через списание; KORREKTIROVKA —
    # формальная правка quantity_pieces (POST /part-units/{id}/adjust)
    # вместо правки истории напрямую в БД.
    VOZVRAT = "Возврат"
    KORREKTIROVKA = "Корректировка"
    # Раздел про переработку брака — V_PERERABOTKU: брак зарезервирован
    # под переработку вместо необратимого списания (событие на партии-
    # источнике, quantity_delta отрицательный, статус партии становится
    # V_PERERABOTKU). PERERABOTKA — сам факт переработки резерва в новую
    # деталь: на партии-источнике (списание из резерва, статус → SPISAN,
    # related_part_unit_id указывает на новую партию) И на новой партии
    # целевой детали (quantity_delta положительный, рождается сразу на
    # этапе "Окутка").
    V_PERERABOTKU = "В_переработку"
    PERERABOTKA = "Переработка"
    # Брак окутки: плёнку сняли, деталь осталась на окутке с пометкой
    # «Ламис» — переклеить можно только декором этой коллекции.
    SNYATIE_PLENKI = "Снятие_плёнки"


class PartUnitEvent(Base):
    """Журнал движений партии (зеркалит MaterialEvent,
    backend/app/models/events.py) — единая точка записи из сервисного слоя
    (services/part_units.py::record_part_event), не из роутеров напрямую."""

    __tablename__ = "part_unit_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    part_unit_id: Mapped[int] = mapped_column(ForeignKey("part_units.id"), index=True)

    event_type: Mapped[PartEventType] = mapped_column(Enum(PartEventType, name="part_event_type"))
    quantity_delta: Mapped[float] = mapped_column(Numeric(12, 2))

    from_stage_id: Mapped[int | None] = mapped_column(ForeignKey("part_stages.id"), nullable=True)
    to_stage_id: Mapped[int | None] = mapped_column(ForeignKey("part_stages.id"), nullable=True)

    # Раздел про адресное хранение п/ф — ячейка стеллажа п/ф до/после
    # события "Размещение" (зеркалит MaterialEvent.from_cell/to_cell).
    from_cell: Mapped[str | None] = mapped_column(String(64), nullable=True)
    to_cell: Mapped[str | None] = mapped_column(String(64), nullable=True)

    area: Mapped[str | None] = mapped_column(ForeignKey("areas.code"), nullable=True)
    production_task_line_id: Mapped[int | None] = mapped_column(
        ForeignKey("production_task_lines.id", ondelete="SET NULL"), nullable=True
    )

    write_off_reason: Mapped[str | None] = mapped_column(ForeignKey("write_off_reasons.code"), nullable=True)
    write_off_note: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # Раздел про переработку брака — на событии PERERABOTKA партии-
    # источника указывает на партию, в которую она переработалась (одна
    # новая партия может родиться из НЕСКОЛЬКИХ источников — обратная
    # ссылка с новой партии на источники хранится только текстом в note,
    # отдельного поля под "много ссылок" не заводим).
    related_part_unit_id: Mapped[int | None] = mapped_column(
        ForeignKey("part_units.id", ondelete="SET NULL"), nullable=True
    )

    source_part_unit_id: Mapped[int | None] = mapped_column(ForeignKey("part_units.id", ondelete="SET NULL"), index=True)
    moved_pieces: Mapped[float | None] = mapped_column(Numeric(12, 2))
    from_area: Mapped[str | None] = mapped_column(String(128))
    to_area: Mapped[str | None] = mapped_column(String(128))

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Сумма события, ₽ (08.10): количество × себестоимость штуки партии.
    amount_rub: Mapped[float | None] = mapped_column(Numeric(14, 2), nullable=True)
