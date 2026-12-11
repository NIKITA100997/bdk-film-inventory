from dataclasses import dataclass
from hashlib import sha256
import json
from types import SimpleNamespace

from sqlalchemy import select
from sqlalchemy.orm import aliased

from app.models.areas import Area
from app.models.dictionaries import PartStage
from app.models.items import Item, ItemComponent, ItemType
from app.models.sites import Site
from app.services.areas import resolve_task_site
from app.services.shield_sanding import PANEL_TYPES


@dataclass(frozen=True)
class RouteStage:
    id: int
    item_id: int
    part_id: int | None
    sequence_order: int
    code: str
    name: str
    area: str | None
    role: str | None


def capture_line_route(connection, line) -> None:
    """Зафиксировать порядок и назначение этапов вместе со строкой задания."""
    if line.part_stage_id is None or line.route_snapshot is not None:
        return
    owner = aliased(PartStage)
    stages = connection.execute(
        select(
            PartStage.id, PartStage.item_id, PartStage.part_id, PartStage.sequence_order,
            PartStage.code, PartStage.name, PartStage.area, PartStage.role, ItemType.name.label("type_name"),
        )
        .select_from(PartStage)
        .join(owner, owner.item_id == PartStage.item_id)
        .join(Item, Item.id == PartStage.item_id)
        .outerjoin(ItemType, ItemType.id == Item.type_id)
        .where(owner.id == line.part_stage_id)
        .order_by(PartStage.sequence_order, PartStage.id)
    ).mappings().all()
    if not stages:
        return
    line.route_snapshot = {
        "stages": [{k: v for k, v in row.items() if k != "type_name"} for row in stages],
        "shield_panel": stages[0]["type_name"] in PANEL_TYPES,
    }
    if line.component_snapshot is None:
        components = connection.execute(
            select(
                ItemComponent.component_item_id, ItemComponent.qty_per_unit, ItemComponent.alt_group,
                ItemComponent.from_defect, ItemComponent.stage_id,
            )
            .where(ItemComponent.parent_item_id == stages[0]["item_id"])
            .order_by(ItemComponent.sort_order, ItemComponent.id)
        ).mappings()
        line.component_snapshot = [
            {**dict(row), "qty_per_unit": float(row["qty_per_unit"]), "stage_id": row["stage_id"] or stages[0]["id"]}
            for row in components
        ]


def frozen_stages(line) -> list[RouteStage] | None:
    snapshot = getattr(line, "route_snapshot", None)
    return [RouteStage(**stage) for stage in snapshot["stages"]] if snapshot is not None else None


def stage_for_line(line, live_stage: PartStage | None) -> PartStage | RouteStage | None:
    stages = frozen_stages(line)
    if stages is None:
        return live_stage
    return next((stage for stage in stages if stage.id == line.part_stage_id), None)


def route_version(line) -> str | None:
    snapshot = getattr(line, "route_snapshot", None)
    if snapshot is None:
        return None
    version = json.dumps([snapshot, line.component_snapshot], sort_keys=True, separators=(",", ":"))
    return sha256(version.encode()).hexdigest()


def capture_task_sites(connection, task) -> None:
    if task.site_snapshot is not None:
        return
    rows = connection.execute(
        select(Area.code, Site.id.label("site_id"), Site.name)
        .outerjoin(Site, Site.id == Area.site_id).where(Area.code.in_({task.area, task.lam_area} - {None}))
    ).all()
    sites = {row.site_id: SimpleNamespace(id=row.site_id, name=row.name) for row in rows if row.site_id is not None}
    areas = {row.code: row for row in rows}
    site_id, site_name = resolve_task_site(task.area, task.lam_area, areas, sites)
    physical = areas.get(task.area)
    task.site_snapshot = {
        "id": site_id, "name": site_name,
        "physical_id": physical.site_id if physical else None,
        "physical_name": physical.name if physical else None,
    }


def task_site(task, area_map=None, site_map=None, *, db=None) -> tuple[int, str]:
    if getattr(task, "site_snapshot", None) is not None:
        return task.site_snapshot["id"], task.site_snapshot["name"]
    return resolve_task_site(task.area, getattr(task, "lam_area", None), area_map, site_map, db=db)


def operation_site(task, areas=None, sites=None, *, db=None) -> str:
    """Площадка выполнения. Назначение ламинации хранится отдельно."""
    _, destination = task_site(task, areas, sites, db=db)
    if not task.lam_area:
        return destination
    snapshot = task.site_snapshot
    if snapshot is not None:
        if snapshot.get("physical_name"):
            return snapshot["physical_name"]
        site_id = snapshot.get("physical_id")
    else:
        area = areas.get(task.area) if areas is not None else db.get(Area, task.area)
        site_id = area.site_id if area else None
    site = (sites.get(site_id) if sites is not None else db.get(Site, site_id)) if site_id is not None else None
    return site.name if site else destination
