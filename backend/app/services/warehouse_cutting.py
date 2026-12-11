"""Атомарное проведение операций складского раскроя."""

from dataclasses import dataclass
from datetime import datetime, timezone

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.security import get_permission_codes
from app.models.abc import CalcSettings
from app.models.cutting_operations import CuttingOperation
from app.models.events import EventType
from app.models.production import ProductionTaskLine
from app.models.units import MaterialUnit, UnitStatus
from app.models.users import User
from app.schemas.units import CutRequest, CuttingRecipeRequest
from app.services.events import record_event
from app.services.splitting import cut_to_length, donor_remainder_write_off_m, split_by_length, split_lengthwise_multi
from app.services.warehouse_transfers import add_unit_to_transfer
from app.services.warehouses import area_home_warehouse_id, resolve_warehouse_id
from app.services.home_stock_guard import guard_home_stock
from app.services.unit_stock import get_storable_unit, validate_matches_task_line, validate_zone_rule


def _is_factory_warehouse_cut(db: Session, unit: MaterialUnit) -> bool:
    if unit.area is not None or not unit.location_code:
        return False
    warehouse_id = area_home_warehouse_id(db, "fabrika")
    return warehouse_id is not None and resolve_warehouse_id(db, unit.location_code) == warehouse_id


def _cutting_recipe_required_permissions(payload: CuttingRecipeRequest) -> set[str]:
    """Права под конкретно запрошенные шаги резки (раздел про единую форму
    резки) — не Depends(require_permission(...)) с его OR-семантикой
    (require_permission ниже в core/security.py — "любое из перечисленных"),
    здесь нужно AND: пользователь должен иметь ВСЕ права под факт
    запрошенных назначений, не любое одно. Подтверждено разбором реальных
    ролей в БД — есть роль только с units.cut+units.return, без
    split/issue, для персонала на площадке."""
    permission_for_kind = {
        "discard": "units.cut",
        "keep": "units.split",
        "issue": "units.issue",
        "transfer": "warehouse_transfers.manage",
    }
    required: set[str] = set()
    if payload.length_destination is not None:
        required.add(permission_for_kind[payload.length_destination.kind])
    for w in payload.width_cuts:
        required.add(permission_for_kind[w.destination.kind])
    return required


@dataclass(frozen=True)
class CuttingRecipeResult:
    donor_id: int
    length_result_id: int | None
    width_result_ids: list[tuple[int, bool]]


def run_cutting_recipe(db: Session, payload: CuttingRecipeRequest, user: User) -> CuttingRecipeResult:
    """Провести весь раскрой донора в транзакции вызывающего кода."""
    required = _validate_recipe(payload, user)
    with db.begin_nested():
        return _apply_recipe(db, payload, user, required)


def _validate_recipe(payload: CuttingRecipeRequest, user: User) -> set[str]:
    if payload.length_precut_m is None and not payload.width_cuts:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Нужен хотя бы один отрез")
    if payload.length_precut_m is not None and payload.length_destination is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Не указано назначение отреза по длине"
        )
    for w in payload.width_cuts:
        if w.destination.kind == "discard":
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Кусок по ширине нельзя сразу списать — просто не режьте эту ширину",
            )
    if payload.length_destination is not None and payload.length_destination.kind == "issue" and not payload.length_destination.area:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Не указан участок для отреза по длине")
    for w in payload.width_cuts:
        if w.destination.kind == "issue" and not w.destination.area:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Не указан участок для одного из кусков")
    if payload.length_destination is not None and payload.length_destination.kind == "transfer" and not payload.length_destination.to_warehouse_id:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Не указан склад назначения для отреза по длине")
    for w in payload.width_cuts:
        if w.destination.kind == "transfer" and not w.destination.to_warehouse_id:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Не указан склад назначения для одного из кусков")

    required = _cutting_recipe_required_permissions(payload)
    if not user.is_superuser and not required <= get_permission_codes(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Недостаточно прав для одного из запрошенных действий резки"
        )

    return required


def _apply_recipe(
    db: Session, payload: CuttingRecipeRequest, user: User, required: set[str]
) -> CuttingRecipeResult:
    donor = get_storable_unit(db, payload.donor_unit_id)
    if donor.status == UnitStatus.NA_KHRANENII:
        # резерв плёнки (15.10): чужой резерв на доноре не режем; свой — использован
        from app.services import film_reserve

        dests = [w.destination for w in payload.width_cuts] + ([payload.length_destination] if payload.length_destination else [])
        target_lines = {d.production_task_line_id for d in dests if d.production_task_line_id}
        take = float(donor.length_m) if payload.width_cuts else float(payload.length_precut_m or 0)
        film_reserve.guard_take(db, donor, take, target_lines or {None}, user, f"Раскрой рулона №{donor.id}")
        film_reserve.consume_on_cut(db, donor, target_lines, user.id)
    if payload.width_cuts:
        if donor.status != UnitStatus.NA_KHRANENII:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Резать по ширине можно только единицу на хранении")
    elif donor.status not in (UnitStatus.NA_KHRANENII, UnitStatus.VYDAN_UCHASTKU):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Раскрой по длине доступен только на складе или у участка, которому единица выдана",
        )

    # Раздел про отмену резки — заголовок операции создаём здесь, до любых
    # мутаций донора, чтобы снимок "до" был честным; id нужен уже для
    # первого record_event ниже, поэтому flush сразу.
    occurred_at_value = payload.occurred_at or datetime.now(timezone.utc)
    if payload.line_id is not None:
        from app.models.production import ProductionLine

        if db.get(ProductionLine, payload.line_id) is None:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Станок не найден")
    cutting_op = CuttingOperation(
        donor_unit_id=donor.id,
        donor_material_sku_id=donor.material_sku_id,
        donor_width_before_mm=donor.width_mm,
        donor_length_before_m=donor.length_m,
        donor_status_before=donor.status.value,
        donor_location_code_before=donor.location_code,
        donor_width_after_mm=donor.width_mm,
        donor_length_after_m=donor.length_m,
        donor_status_after=donor.status.value,
        length_precut_m=payload.length_precut_m,
        required_permissions=",".join(sorted(required)),
        occurred_at=occurred_at_value,
        user_id=user.id,
        line_id=payload.line_id,
    )
    db.add(cutting_op)
    db.flush()

    # Провалидировать все строки заданий заранее, до любых мутаций доноров
    # (тот же порядок, что уже в execute_cutting_plan/issue_donor_atomic).
    length_line: ProductionTaskLine | None = None
    if payload.length_destination is not None and payload.length_destination.production_task_line_id is not None:
        validate_matches_task_line(
            db, payload.length_destination.production_task_line_id, donor.material_sku, float(donor.width_mm)
        )
        length_line = db.get(ProductionTaskLine, payload.length_destination.production_task_line_id)

    can_override_task_line_spec = user.is_superuser or "production_tasks.manage" in get_permission_codes(user)
    width_lines: dict[int, ProductionTaskLine] = {}
    for w in payload.width_cuts:
        if w.destination.production_task_line_id is not None:
            validate_matches_task_line(
                db,
                w.destination.production_task_line_id,
                donor.material_sku,
                w.width_mm,
                allow_strip_width_override=w.override_strip_width and can_override_task_line_spec,
                allow_material_override=w.override_material and can_override_task_line_spec,
            )
            width_lines[w.destination.production_task_line_id] = db.get(
                ProductionTaskLine, w.destination.production_task_line_id
            )

    # Раздел про перемещение между складами — склад отправления берём с
    # донора один раз, до любых мутаций его адреса, если хоть один шаг
    # уходит "на перемещение" (add_unit_to_transfer сама переведёт
    # получившийся кусок в В_перемещении).
    has_transfer_step = (payload.length_destination is not None and payload.length_destination.kind == "transfer") or any(
        w.destination.kind == "transfer" for w in payload.width_cuts
    )
    # место по умолчанию склада донора (19.10) — кускам, что остаются на
    # складе без выбранной ячейки (раньше вставали «на хранение» без места)
    from app.services.warehouses import default_cell

    home_cell = default_cell(db, near_cell=donor.location_code, area=donor.area)
    donor_warehouse_id: int | None = None
    if has_transfer_step:
        donor_warehouse_id = resolve_warehouse_id(db, donor.location_code)
        if donor_warehouse_id is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail="Не удалось определить склад отправления для донора"
            )

    length_result_id: int | None = None

    if payload.length_precut_m is not None:
        dest = payload.length_destination
        if dest.kind == "discard":
            _record_length_cut(
                db, donor, payload.length_precut_m, user.id, dest.location_code, payload.occurred_at,
                operation=cutting_op,
            )
        else:
            try:
                outcome = split_by_length(
                    donor, payload.length_precut_m,
                    new_unit_location=dest.location_code or (home_cell if dest.kind == "keep" else None),
                )
            except ValueError as e:
                raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(e))
            donor.length_m = outcome.parent_length_m
            # Раздел про рулон/штрипс — см. комментарий в ветке discard выше.
            donor.is_strip = True
            record_event(
                db,
                unit=donor,
                event_type=outcome.parent_event.event_type,
                user_id=user.id,
                quantity_delta_m=outcome.parent_event.quantity_delta_m,
                from_length=outcome.parent_event.from_length,
                to_length=outcome.parent_event.to_length,
                occurred_at=payload.occurred_at,
                cutting_operation_id=cutting_op.id,
            )
            spec = outcome.new_unit
            is_issue = dest.kind == "issue"
            is_transfer = dest.kind == "transfer"
            issue_area = (length_line.task.area if length_line is not None else dest.area) if is_issue else None
            # Раздел про выдачу мимо хаба — если участок физически на
            # другом складе, чем донор, выдачу этого куска перенаправляем в
            # хаб (auto_transfer_if_wrong_warehouse ниже) вместо отказа.
            redirect_home_id = area_home_warehouse_id(db, issue_area) if is_issue else None
            donor_wh_for_issue = resolve_warehouse_id(db, donor.location_code) if is_issue else None
            if redirect_home_id is not None and (donor_wh_for_issue is None or donor_wh_for_issue == redirect_home_id):
                redirect_home_id = None
            if redirect_home_id is not None:
                guard_home_stock(
                    db, sku_id=spec.material_sku_id, width_mm=float(spec.width_mm), to_warehouse_id=redirect_home_id,
                    user=user, override_reason=None,
                )
            new_unit = MaterialUnit(
                parent_id=spec.parent_id,
                upd_number=spec.upd_number,
                pallet_number=spec.pallet_number,
                material_sku_id=spec.material_sku_id,
                width_mm=spec.width_mm,
                length_m=spec.length_m,
                # Раздел про рулон/штрипс — отрезанный кусок ВСЕГДА штрипс
                # (был рез), не наследует is_strip донора — раньше
                # унаследованный False у отреза по длине от целого рулона
                # выглядел как "рулон", хотя он уже отрезан.
                is_strip=True,
                status=UnitStatus.VYDAN_UCHASTKU if is_issue else UnitStatus.NA_KHRANENII,
                area=issue_area,
                production_task_line_id=dest.production_task_line_id if is_issue else None,
                location_code=None if (is_issue or is_transfer) else (dest.location_code or home_cell),
                created_by_cutting_operation_id=cutting_op.id,
            )
            db.add(new_unit)
            db.flush()
            record_event(
                db,
                unit=new_unit,
                event_type=outcome.new_unit_event.event_type,
                user_id=user.id,
                quantity_delta_m=outcome.new_unit_event.quantity_delta_m,
                to_length=outcome.new_unit_event.to_length,
                to_cell=None if (is_issue or is_transfer) else outcome.new_unit_event.to_cell,
                occurred_at=payload.occurred_at,
                cutting_operation_id=cutting_op.id,
            )
            if redirect_home_id is not None:
                add_unit_to_transfer(
                    db, new_unit, donor_wh_for_issue, redirect_home_id, user.id, payload.occurred_at,
                    cutting_operation_id=cutting_op.id,
                )
            elif is_issue:
                record_event(
                    db,
                    unit=new_unit,
                    event_type=EventType.VYDACHA_UCHASTKU,
                    user_id=user.id,
                    quantity_delta_m=-float(new_unit.length_m),
                    occurred_at=payload.occurred_at,
                    cutting_operation_id=cutting_op.id,
                )
            elif is_transfer:
                add_unit_to_transfer(
                    db, new_unit, donor_warehouse_id, dest.to_warehouse_id, user.id, payload.occurred_at,
                    cutting_operation_id=cutting_op.id,
                )
            length_result_id = new_unit.id

    width_result_ids: list[tuple[int, bool]] = []

    if payload.width_cuts:
        if float(donor.length_m) <= 0:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="После отреза по длине у донора не осталось длины для резки по ширине"
            )
        try:
            outcome = split_lengthwise_multi(donor, [w.width_mm for w in payload.width_cuts])
        except ValueError as e:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(e))

        donor.width_mm = outcome.parent_width_mm
        donor.length_m = outcome.parent_length_m
        # Раздел про рулон/штрипс — продольная резка (по ширине) тоже рез:
        # донор навсегда штрипс, даже если оставшаяся ширина всё ещё
        # ≥ MIN_ROLL_WIDTH_MM.
        donor.is_strip = True
        record_event(
            db,
            unit=donor,
            event_type=outcome.parent_event.event_type,
            user_id=user.id,
            quantity_delta_m=outcome.parent_event.quantity_delta_m,
            from_length=outcome.parent_event.from_length,
            to_length=outcome.parent_event.to_length,
            occurred_at=payload.occurred_at,
            cutting_operation_id=cutting_op.id,
        )

        expected_length_m = float(donor.length_m)
        tolerance = max(0.1, expected_length_m * 0.05)

        for w, spec, new_unit_event in zip(payload.width_cuts, outcome.new_units, outcome.new_unit_events):
            dest = w.destination
            is_issue = dest.kind == "issue"
            is_transfer = dest.kind == "transfer"
            line = width_lines.get(dest.production_task_line_id) if dest.production_task_line_id else None
            actual_length_m = w.actual_length_m if (is_issue and w.actual_length_m is not None) else expected_length_m
            issue_area = (line.task.area if line is not None else dest.area) if is_issue else None
            # Раздел про выдачу мимо хаба — см. аналогичный комментарий у
            # отреза по длине выше.
            redirect_home_id = area_home_warehouse_id(db, issue_area) if is_issue else None
            donor_wh_for_issue = resolve_warehouse_id(db, donor.location_code) if is_issue else None
            if redirect_home_id is not None and (donor_wh_for_issue is None or donor_wh_for_issue == redirect_home_id):
                redirect_home_id = None
            if redirect_home_id is not None:
                guard_home_stock(
                    db, sku_id=spec.material_sku_id, width_mm=float(spec.width_mm), to_warehouse_id=redirect_home_id,
                    user=user, override_reason=None,
                )
            new_unit = MaterialUnit(
                parent_id=spec.parent_id,
                upd_number=spec.upd_number,
                pallet_number=spec.pallet_number,
                material_sku_id=spec.material_sku_id,
                width_mm=spec.width_mm,
                length_m=actual_length_m if is_issue else spec.length_m,
                is_strip=True,
                status=UnitStatus.VYDAN_UCHASTKU if is_issue else UnitStatus.NA_KHRANENII,
                area=issue_area,
                production_task_line_id=dest.production_task_line_id if is_issue else None,
                location_code=None if (is_issue or is_transfer) else (dest.location_code or home_cell),
                created_by_cutting_operation_id=cutting_op.id,
            )
            db.add(new_unit)
            db.flush()
            record_event(
                db,
                unit=new_unit,
                event_type=new_unit_event.event_type,
                user_id=user.id,
                quantity_delta_m=new_unit_event.quantity_delta_m,
                to_length=expected_length_m if is_issue else new_unit_event.to_length,
                to_cell=None if (is_issue or is_transfer) else new_unit_event.to_cell,
                occurred_at=payload.occurred_at,
                cutting_operation_id=cutting_op.id,
            )
            discrepancy_flagged = False
            if redirect_home_id is not None:
                add_unit_to_transfer(
                    db, new_unit, donor_wh_for_issue, redirect_home_id, user.id, payload.occurred_at,
                    cutting_operation_id=cutting_op.id,
                )
            elif is_issue:
                discrepancy_flagged = abs(actual_length_m - expected_length_m) > tolerance
                record_event(
                    db,
                    unit=new_unit,
                    event_type=EventType.VYDACHA_UCHASTKU,
                    user_id=user.id,
                    quantity_delta_m=-actual_length_m,
                    to_length=actual_length_m,
                    expected_length_m=expected_length_m,
                    occurred_at=payload.occurred_at,
                    cutting_operation_id=cutting_op.id,
                )
            elif is_transfer:
                add_unit_to_transfer(
                    db, new_unit, donor_warehouse_id, dest.to_warehouse_id, user.id, payload.occurred_at,
                    cutting_operation_id=cutting_op.id,
                )
            width_result_ids.append((new_unit.id, discrepancy_flagged))

    _finish_donor(db, donor, cutting_op, user.id, payload.occurred_at)
    return CuttingRecipeResult(donor.id, length_result_id, width_result_ids)


def _finish_donor(
    db: Session, donor: MaterialUnit, cutting_op: CuttingOperation, user_id: int, occurred_at: datetime | None,
) -> None:
    settings = db.get(CalcSettings, 1)
    min_useful_width = float(settings.min_useful_width_mm) if settings else 30.0
    write_off_m = donor_remainder_write_off_m(float(donor.width_mm), float(donor.length_m), min_useful_width)
    if write_off_m is not None:
        donor.status = UnitStatus.SPISAN
        donor.location_code = None
        record_event(
            db,
            unit=donor,
            event_type=EventType.SPISANIE,
            user_id=user_id,
            quantity_delta_m=-write_off_m,
            from_length=float(donor.length_m),
            to_length=0,
            write_off_reason="cutting_waste",
            occurred_at=occurred_at,
            cutting_operation_id=cutting_op.id,
        )
        cutting_op.donor_auto_written_off = True

    cutting_op.donor_width_after_mm = donor.width_mm
    cutting_op.donor_length_after_m = donor.length_m
    cutting_op.donor_status_after = donor.status.value


def run_length_cut(db: Session, unit_id: int, payload: CutRequest, user: User) -> None:
    """Провести совместимый прямой раскрой по длине."""
    with db.begin_nested():
        _apply_length_cut(db, unit_id, payload, user)


def _apply_length_cut(db: Session, unit_id: int, payload: CutRequest, user: User) -> None:
    unit = get_storable_unit(db, unit_id)
    if unit.status not in (UnitStatus.NA_KHRANENII, UnitStatus.VYDAN_UCHASTKU):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Раскрой по длине доступен только на складе или у участка, которому единица выдана",
        )

    if unit.status == UnitStatus.NA_KHRANENII:
        from app.services import film_reserve

        film_reserve.guard_take(db, unit, payload.cut_length_m, {None}, user, f"Раскрой рулона №{unit.id}")
    _record_length_cut(db, unit, payload.cut_length_m, user.id, payload.remainder_location, payload.occurred_at)


def _record_length_cut(
    db: Session, unit: MaterialUnit, length_m: float, user_id: int,
    remainder_location: str | None, occurred_at: datetime | None,
    *, operation: CuttingOperation | None = None,
) -> None:
    """Списать метраж и записать исходную ячейку и адрес остатка."""
    source_cell = (
        operation.donor_location_code_before if operation is not None
        else unit.location_code if unit.status == UnitStatus.NA_KHRANENII else None
    )
    factory_cut = _is_factory_warehouse_cut(db, unit)
    try:
        outcome = cut_to_length(unit, length_m, remainder_location=remainder_location)
    except ValueError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(e)) from e

    if operation is not None:
        # В рецепте ячейка назначается только остатку на хранении.
        if outcome.parent_status != UnitStatus.NA_KHRANENII:
            remainder_location = None
        if remainder_location:
            validate_zone_rule(db, remainder_location, unit.material_sku)

    unit.length_m = outcome.parent_length_m
    unit.status = outcome.parent_status
    unit.is_strip = True
    if remainder_location:
        unit.location_code = remainder_location
    event = outcome.parent_event
    movement = record_event(
        db,
        unit=unit,
        event_type=event.event_type,
        user_id=user_id,
        quantity_delta_m=event.quantity_delta_m,
        from_length=event.from_length,
        to_length=event.to_length,
        from_cell=source_cell,
        to_cell=remainder_location,
        occurred_at=occurred_at,
        cutting_operation_id=operation.id if operation is not None else None,
    )
    if factory_cut:
        movement.area = "fabrika"
