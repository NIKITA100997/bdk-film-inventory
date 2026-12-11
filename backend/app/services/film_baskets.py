"""Корзинный учёт плёнки на участке (09.12.2026).

Корзина = участок + плёнка (материал/цвет/толщина) + группа ширины штрипса.
Единица спроса — корзина, а не строка задания: плёнка, выданная на участок
(в любую строку или вообще без строки), общая для всех заданий этой корзины.

Правило владельца (09.12.2026):

* выдано = выдачи − возвраты: возврат на склад снова открывает довыдачу;
* расход по отчётам мастера спрос НЕ возвращает — он уже покрыт выданным;
* новое задание подхватывает уже выданное в корзину.

Спрос корзины — план открытых строк (план + брак) × длина детали.
Предложение — сумма по единицам корзины за текущую выдачу (с момента последней
выдачи единицы на этот участок):

    выдано (Y)  = выдано при выдаче − возвращено на склад;
    расход (X)  = отчёты мастера с момента выдачи;
    на участке  = длина единицы − расход (0, если единицы на участке нет);
    доступно    = Y − расход вне спроса корзины.

«Расход вне спроса» — отчёты по закрытым строкам и архивным заданиям (такой
расход уже ушёл на чужую потребность) плюс та часть выданного, которая ушла с
участка без отчёта: раскрой на участке, списание, возврат с неотчитанной
разницей. Такая плёнка спрос открытых строк не покрывает.

Считаем от физического состояния единицы и журнала событий, а не от суммы
``quantity_delta_m``: у части старых событий выдачи дельта нулевая, а у
части возвратов не заполнены длины.

Пилот — окутка царговых (BASKET_AREAS): на остальных участках расчёт
остаётся построчным, цифры не меняются.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.dictionaries import MaterialSku
from app.models.events import EventType, MaterialEvent
from app.models.production import ProductionTask, ProductionTaskLine, ProductionTaskLineReport
from app.models.units import MaterialUnit, UnitStatus

BASKET_AREAS: frozenset[str] = frozenset({"okutka_tsargovykh"})

# Единица физически на участке: выдана участку или принята хабом и ждёт
# довыдачи (площадка у участка). Списанные единицы на участке не числятся.
AT_AREA_STATUSES = (UnitStatus.VYDAN_UCHASTKU, UnitStatus.NA_KHRANENII)


def basket_accounting_enabled(area: str | None) -> bool:
    """Корзинный учёт включается по участку (решение владельца 09.12.2026):
    пилот — окутка царговых, остальные участки считаются как раньше."""
    return bool(area) and area in BASKET_AREAS


def _unit_at_area(unit: MaterialUnit, area: str) -> bool:
    return unit.area == area and unit.status in AT_AREA_STATUSES


@dataclass
class BasketLine:
    """Открытая строка задания в корзине."""

    line_id: int
    need_m: float  # (план + брак) × длина детали
    issued_m: float  # доступно по единицам этой строки
    deficit_m: float = 0.0
    shortfall_m: float = 0.0  # доля нехватки корзины, отнесённая на строку


@dataclass
class BasketUnit:
    """Единица, входившая в корзину (сейчас на участке или уже нет)."""

    unit_id: int
    width_mm: float
    issued_m: float  # выдано в корзину = выдачи − возвраты
    consumed_m: float  # расход по отчётам за текущую выдачу
    on_area_m: float  # физический остаток сейчас (0 — единицы на участке нет)
    bound_line_id: int | None  # строка задания, к которой привязана единица
    gross_issued_m: float = 0.0  # сколько выдали на участок за текущую выдачу
    returned_m: float = 0.0  # сколько вернули на склад после этой выдачи


@dataclass
class Basket:
    spec: tuple[int | None, int | None, int | None]
    width_key: float
    need_m: float = 0.0  # спрос открытых строк
    issued_m: float = 0.0  # Y — выдано в корзину (выдачи − возвраты)
    consumed_m: float = 0.0  # X — израсходовано по отчётам
    consumed_outside_m: float = 0.0  # расход вне спроса корзины
    deficit_m: float = 0.0  # непокрытый расход по открытым строкам
    on_area_m: float = 0.0  # физически лежит на участке
    lines: list[BasketLine] = field(default_factory=list)
    units: list[BasketUnit] = field(default_factory=list)

    @property
    def available_m(self) -> float:
        """Сколько из выданного можно пустить под спрос открытых строк."""
        return max(0.0, round(self.issued_m - self.consumed_outside_m, 2))

    @property
    def to_issue_m(self) -> float:
        """Ещё выдать в корзину."""
        return max(0.0, round(self.need_m - self.available_m, 2))


@dataclass
class UnitCycle:
    """Выдача и возвраты единицы за текущую выдачу (с момента последней)."""

    gross_m: float = 0.0  # сколько выдали на участок
    returned_m: float = 0.0  # сколько вернули на склад
    has_return: bool = False
    returned_known: bool = True  # False — возврат без метража: считаем, что вернулся весь остаток


def _last_issue_by_unit(db: Session, unit_ids: set[int]) -> dict[int, tuple[datetime | None, str | None]]:
    """Последняя выдача каждой единицы: (когда, какому участку)."""
    if not unit_ids:
        return {}
    rows = (
        db.query(
            MaterialEvent.unit_id,
            func.max(MaterialEvent.timestamp).label("issued_at"),
        )
        .filter(
            MaterialEvent.unit_id.in_(unit_ids),
            MaterialEvent.event_type == EventType.VYDACHA_UCHASTKU,
        )
        .group_by(MaterialEvent.unit_id)
        .all()
    )
    out: dict[int, tuple[datetime | None, str | None]] = {}
    for unit_id, issued_at in rows:
        area = (
            db.query(MaterialEvent.area)
            .filter(
                MaterialEvent.unit_id == unit_id,
                MaterialEvent.event_type == EventType.VYDACHA_UCHASTKU,
                MaterialEvent.timestamp == issued_at,
            )
            .order_by(MaterialEvent.event_id.desc())
            .first()
        )
        out[unit_id] = (issued_at, area[0] if area else None)
    return out


def _cycle_issue_and_returns(
    db: Session, unit_ids: set[int], last_issue: dict[int, tuple[datetime | None, str | None]]
) -> dict[int, UnitCycle]:
    """Выдача и возвраты текущей выдачи каждой единицы.

    Выдано при выдаче берём из дельты события выдачи, а если она нулевая
    (старые и тестовые события) — из длины, с которой единица уходила с
    участка при возврате (``from_length``). Возврат без метража считаем
    возвратом всего остатка: точнее не восстановить."""
    if not unit_ids:
        return {}
    events = (
        db.query(MaterialEvent)
        .filter(
            MaterialEvent.unit_id.in_(unit_ids),
            MaterialEvent.event_type.in_([EventType.VYDACHA_UCHASTKU, EventType.VOZVRAT]),
        )
        .order_by(MaterialEvent.timestamp, MaterialEvent.event_id)
        .all()
    )
    out: dict[int, UnitCycle] = {}
    for event in events:
        issued_at, _area = last_issue.get(event.unit_id, (None, None))
        if issued_at is not None and event.timestamp < issued_at:
            continue
        cycle = out.setdefault(event.unit_id, UnitCycle())
        if event.event_type == EventType.VYDACHA_UCHASTKU:
            amount = abs(float(event.quantity_delta_m or 0))
            if amount > 0:
                cycle.gross_m = amount
            continue
        cycle.has_return = True
        if event.from_length is not None and cycle.gross_m <= 0:
            cycle.gross_m = float(event.from_length)
        back = event.to_length if event.to_length is not None else event.from_length
        if back is None:
            cycle.returned_known = False
        else:
            cycle.returned_m += float(back)
    return out


def _reports_since_issue(
    db: Session, unit_ids: set[int], since: dict[int, datetime | None]
) -> tuple[dict[int, float], dict[int, dict[int, float]], list[tuple]]:
    """Расход по отчётам мастера с момента последней выдачи единицы.

    Возвращает: всего по единице, по единице в разрезе строк и сырые строки
    (отчёт, длина детали) — последние нужны журналу корзины."""
    from app.services.production import report_film_m

    if not unit_ids:
        return {}, {}, []
    rows = (
        db.query(ProductionTaskLineReport, ProductionTaskLine.length_m)
        .join(ProductionTaskLine, ProductionTaskLine.id == ProductionTaskLineReport.task_line_id)
        .filter(ProductionTaskLineReport.material_unit_id.in_(unit_ids))
        .order_by(ProductionTaskLineReport.reported_at.desc(), ProductionTaskLineReport.id.desc())
        .all()
    )
    by_unit: dict[int, float] = {}
    by_unit_line: dict[int, dict[int, float]] = {}
    kept: list[tuple] = []
    for report, length_m in rows:
        issued_at = since.get(report.material_unit_id)
        if issued_at is not None and report.reported_at is not None and report.reported_at < issued_at:
            continue
        meters = report_film_m(
            float(report.good_pieces or 0),
            float(report.defect_pieces or 0),
            float(length_m or 0),
            None if report.film_used_m is None else float(report.film_used_m),
        )
        by_unit[report.material_unit_id] = by_unit.get(report.material_unit_id, 0.0) + meters
        per_line = by_unit_line.setdefault(report.material_unit_id, {})
        per_line[report.task_line_id] = per_line.get(report.task_line_id, 0.0) + meters
        kept.append((report, length_m))
    return by_unit, by_unit_line, kept


def _unit_candidates(db: Session, area: str, pool_units: dict[int, tuple]) -> set[int]:
    """Единицы, которые сейчас на участке или выдавались сюда в последний раз."""
    issued_here = {
        row[0]
        for row in db.query(MaterialEvent.unit_id)
        .filter(
            MaterialEvent.event_type == EventType.VYDACHA_UCHASTKU,
            MaterialEvent.area == area,
        )
        .distinct()
        .all()
    }
    at_area_now = {
        row[0]
        for row in db.query(MaterialUnit.id)
        .filter(MaterialUnit.area == area, MaterialUnit.status.in_(AT_AREA_STATUSES))
        .all()
    }
    return set(pool_units) | issued_here | at_area_now


def area_baskets(db: Session, area: str, pool: dict | None = None) -> list[Basket]:
    """Корзины участка: спрос, выдано, израсходовано, остаток на участке и
    «ещё выдать» — плюс распределение нехватки корзины по её строкам."""
    from app.api.production import (
        _area_roll_pool,
        _line_deficit_aggregates,
        _line_effective_strip_width,
        _strip_over_mm,
        strip_width_fits,
    )
    from app.services.areas import cuts_film_on_site
    from app.services.production import GroupShortfallLine, distribute_group_shortfall
    from app.services.width_analogs import equivalent_widths

    if pool is None:
        pool = _area_roll_pool(db, area)
    active_lines = list(pool["active_lines"])
    open_lines = [line for line in active_lines if not line.is_closed]
    demand_line_ids = {line.id for line in open_lines}
    any_width = cuts_film_on_site(db, area)
    over_mm = _strip_over_mm(db)

    equiv_cache: dict[float, list[float]] = {}

    def equiv(width: float) -> list[float]:
        if width not in equiv_cache:
            equiv_cache[width] = equivalent_widths(db, width)
        return equiv_cache[width]

    def line_width_key(line: ProductionTaskLine) -> float:
        width = _line_effective_strip_width(line)
        if any_width or width is None:
            return 0.0
        return min(equiv(float(width)))

    line_key_by_id = {line.id: line_width_key(line) for line in active_lines}
    open_by_spec: dict[tuple, list[ProductionTaskLine]] = {}
    for line in open_lines:
        open_by_spec.setdefault(
            (line.material_id, line.color_id, line.thickness_id), []
        ).append(line)

    pool_units = {unit.id: (unit, src, remaining) for unit, src, _active, remaining in pool["units"]}
    unit_ids = _unit_candidates(db, area, pool_units)
    last_issue = _last_issue_by_unit(db, unit_ids)
    since = {unit_id: info[0] for unit_id, info in last_issue.items()}
    consumed, consumed_by_line, _rows = _reports_since_issue(db, unit_ids, since)
    cycles = _cycle_issue_and_returns(db, unit_ids, last_issue)
    units = db.query(MaterialUnit).filter(MaterialUnit.id.in_(unit_ids)).all()
    sku_ids = {unit.material_sku_id for unit in units}
    skus = (
        {sku.id: sku for sku in db.query(MaterialSku).filter(MaterialSku.id.in_(sku_ids)).all()}
        if sku_ids
        else {}
    )

    baskets: dict[tuple, Basket] = {}

    def basket_of(spec: tuple, width_key: float) -> Basket:
        key = (spec, width_key)
        if key not in baskets:
            baskets[key] = Basket(spec=spec, width_key=width_key)
        return baskets[key]

    def unit_width_key(unit: MaterialUnit, spec: tuple) -> float:
        if unit.production_task_line_id in demand_line_ids:
            return line_key_by_id[unit.production_task_line_id]
        if any_width:
            return 0.0
        best: float | None = None
        for line in open_by_spec.get(spec, []):
            width = _line_effective_strip_width(line)
            if width is None:
                continue
            width = float(width)
            if strip_width_fits(float(unit.width_mm), width, set(equiv(width)), over_mm):
                if best is None or width > best:
                    best = width
        if best is None:
            return min(equiv(float(unit.width_mm)))
        return min(equiv(best))

    supply_by_line: dict[int, float] = {}
    for unit in units:
        at_area = _unit_at_area(unit, area)
        issued_at, issued_area = last_issue.get(unit.id, (None, None))
        if not at_area and issued_area != area:
            continue  # единица ушла на другой участок — к этой корзине не относится
        if at_area and issued_area not in (None, area):
            continue
        sku = skus.get(unit.material_sku_id)
        spec = (sku.material_id, sku.color_id, sku.thickness_id) if sku else (None, None, None)
        width_key = unit_width_key(unit, spec)
        basket = basket_of(spec, width_key)
        length = float(unit.length_m)
        unit_consumed = consumed.get(unit.id, 0.0)
        cycle = cycles.get(unit.id) or UnitCycle()

        if cycle.gross_m > 0:
            gross = cycle.gross_m
        elif at_area:
            gross = length
        else:
            gross = length + unit_consumed  # реконструкция выдачи: длина + расход с момента выдачи

        if not at_area and cycle.has_return:
            returned = cycle.returned_m if cycle.returned_known else gross
        else:
            returned = 0.0
        issued_m = max(0.0, gross - returned)  # правило владельца: выдано = выдачи − возвраты

        if at_area:
            on_area = max(0.0, length - unit_consumed)
            # раскрой на участке уменьшил длину единицы: неотчитанная часть спрос не покрывает
            unaccounted = max(0.0, gross - length - unit_consumed)
        else:
            on_area = 0.0
            # единицы на участке нет: что не покрыто отчётами, то спрос открытых строк не закрывает
            unaccounted = max(0.0, issued_m - unit_consumed)

        outside = unaccounted + sum(
            meters
            for line_id, meters in consumed_by_line.get(unit.id, {}).items()
            if line_id not in demand_line_ids
        )
        supply = max(0.0, issued_m - outside)

        basket.issued_m = round(basket.issued_m + issued_m, 2)
        basket.consumed_m = round(basket.consumed_m + unit_consumed, 2)
        basket.consumed_outside_m = round(basket.consumed_outside_m + outside, 2)
        basket.on_area_m = round(basket.on_area_m + on_area, 2)
        basket.units.append(
            BasketUnit(
                unit_id=unit.id,
                width_mm=float(unit.width_mm),
                issued_m=round(issued_m, 2),
                consumed_m=round(unit_consumed, 2),
                on_area_m=round(on_area, 2),
                bound_line_id=unit.production_task_line_id,
                gross_issued_m=round(gross, 2),
                returned_m=round(returned, 2),
            )
        )
        if unit.production_task_line_id in demand_line_ids:
            key_line = unit.production_task_line_id
        else:
            key_line = -unit.id
        supply_by_line[key_line] = round(supply_by_line.get(key_line, 0.0) + supply, 2)

    reports = pool["reports"]
    deficit_pieces = _line_deficit_aggregates(db, list(demand_line_ids))
    group_by_basket: dict[tuple, list[GroupShortfallLine]] = {}
    for line in open_lines:
        _good, defect = reports.get(line.id, (0.0, 0.0))
        spec = (line.material_id, line.color_id, line.thickness_id)
        basket = basket_of(spec, line_key_by_id[line.id])
        need = round((float(line.quantity_pieces) + defect) * float(line.length_m), 2)
        issued = supply_by_line.get(line.id, 0.0)
        basket.need_m = round(basket.need_m + need, 2)
        deficit_m = round(deficit_pieces.get(line.id, 0.0) * float(line.length_m), 2)
        basket.deficit_m = round(basket.deficit_m + deficit_m, 2)
        basket.lines.append(BasketLine(line_id=line.id, need_m=need, issued_m=issued, deficit_m=deficit_m))
        group_by_basket.setdefault((spec, basket.width_key), []).append(
            GroupShortfallLine(
                line_id=line.id,
                width_key=basket.width_key,
                needed_length_m=need,
                issued_length_m=issued,
                is_closed=False,
            )
        )

    for (spec, width_key), basket in list(baskets.items()):
        for unit in basket.units:
            pseudo_id = -unit.unit_id
            if pseudo_id in supply_by_line:
                group_by_basket.setdefault((spec, width_key), []).append(
                    GroupShortfallLine(
                        line_id=pseudo_id,
                        width_key=width_key,
                        needed_length_m=0.0,
                        issued_length_m=supply_by_line[pseudo_id],
                        is_closed=True,
                    )
                )

    for (spec, width_key), group in group_by_basket.items():
        allocated = distribute_group_shortfall(group)
        basket = baskets.get((spec, width_key))
        if basket is None:
            continue
        for line in basket.lines:
            line.shortfall_m = round(float(allocated.get(line.line_id, 0.0)), 2)

    return sorted(
        baskets.values(),
        key=lambda b: (-b.to_issue_m, -b.need_m, b.spec, b.width_key),
    )


def area_basket_lines(db: Session, area: str, pool: dict | None = None) -> dict[int, tuple[float, float]]:
    """По строкам участка: (выдано, ещё выдать) — из корзин."""
    result: dict[int, tuple[float, float]] = {}
    for basket in area_baskets(db, area, pool=pool):
        for line in basket.lines:
            result[line.line_id] = (line.issued_m, line.shortfall_m)
    return result


def basket_shortfalls(db: Session, area: str) -> dict[int, float]:
    """Нехватка по строкам участка, посчитанная корзинами."""
    result: dict[int, float] = {}
    for basket in area_baskets(db, area):
        for line in basket.lines:
            result[line.line_id] = line.shortfall_m
    return result


def basket_journal(db: Session, basket: Basket, limit: int = 200) -> list[dict]:
    """Журнал корзины за текущую выдачу: выдача, возврат, расход."""
    from app.services.production import report_film_m

    unit_ids = {unit.unit_id for unit in basket.units}
    if not unit_ids:
        return []
    last_issue = _last_issue_by_unit(db, unit_ids)
    since = {unit_id: info[0] for unit_id, info in last_issue.items()}
    _by_unit, _by_line, report_rows = _reports_since_issue(db, unit_ids, since)
    unit_state = {unit.unit_id: unit for unit in basket.units}

    line_ids = {report.task_line_id for report, _len in report_rows}
    line_ids |= {unit.bound_line_id for unit in basket.units if unit.bound_line_id}
    lines = (
        {
            line.id: line
            for line in db.query(ProductionTaskLine).filter(ProductionTaskLine.id.in_(line_ids)).all()
        }
        if line_ids
        else {}
    )
    tasks = (
        {
            task.id: task
            for task in db.query(ProductionTask).filter(
                ProductionTask.id.in_({line.task_id for line in lines.values()})
            ).all()
        }
        if lines
        else {}
    )

    def line_label(line_id: int | None) -> tuple[int | None, str | None, str | None]:
        line = lines.get(line_id) if line_id else None
        if line is None:
            return None, None, None
        task = tasks.get(line.task_id)
        return line.task_id, (task.name if task else None), line.part_name

    entries: list[dict] = []
    events = (
        db.query(MaterialEvent)
        .filter(
            MaterialEvent.unit_id.in_(unit_ids),
            MaterialEvent.event_type.in_([EventType.VYDACHA_UCHASTKU, EventType.VOZVRAT]),
        )
        .order_by(MaterialEvent.timestamp, MaterialEvent.event_id)
        .all()
    )
    for event in events:
        issued_at = since.get(event.unit_id)
        if issued_at is not None and event.timestamp < issued_at:
            continue
        state = unit_state.get(event.unit_id)
        task_id, task_name, part_name = line_label(event.production_task_line_id)
        if event.event_type == EventType.VYDACHA_UCHASTKU:
            amount = abs(float(event.quantity_delta_m or 0))
            if amount <= 0 and state is not None:
                amount = state.gross_issued_m
            entries.append(
                {
                    "kind": "issue",
                    "at": event.timestamp,
                    "m": round(amount, 2),
                    "unit_id": event.unit_id,
                    "width_mm": float(event.width_mm or 0),
                    "task_id": task_id,
                    "task_name": task_name,
                    "part_name": part_name,
                    "user_id": event.user_id,
                }
            )
        else:
            back = event.to_length if event.to_length is not None else event.from_length
            if back is None and state is not None:
                back = state.returned_m  # возврат без метража — показываем то, что ушло с участка
            entries.append(
                {
                    "kind": "return",
                    "at": event.timestamp,
                    "m": round(float(back or 0), 2),
                    "unit_id": event.unit_id,
                    "width_mm": float(event.width_mm or 0),
                    "task_id": task_id,
                    "task_name": task_name,
                    "part_name": part_name,
                    "user_id": event.user_id,
                }
            )

    for report, length_m in report_rows:
        task_id, task_name, part_name = line_label(report.task_line_id)
        entries.append(
            {
                "kind": "consume",
                "at": report.reported_at,
                "m": round(
                    report_film_m(
                        float(report.good_pieces or 0),
                        float(report.defect_pieces or 0),
                        float(length_m or 0),
                        None if report.film_used_m is None else float(report.film_used_m),
                    ),
                    2,
                ),
                "unit_id": report.material_unit_id,
                "width_mm": next(
                    (unit.width_mm for unit in basket.units if unit.unit_id == report.material_unit_id),
                    0.0,
                ),
                "task_id": task_id,
                "task_name": task_name,
                "part_name": part_name,
                "user_id": report.reported_by,
                "note": report.note,
            }
        )

    entries.sort(key=lambda e: e["at"] or datetime.min, reverse=True)
    return entries[:limit]
