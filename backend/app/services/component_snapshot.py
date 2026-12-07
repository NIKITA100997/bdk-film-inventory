"""Material and component quantities captured when a work order is released."""
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.models.items import Item, ItemComponent
from app.models.dictionaries import PartStage


@dataclass(frozen=True)
class ComponentUse:
    component_item_id: int
    qty_per_unit: float
    alt_group: int | None
    from_defect: bool
    stage_id: int | None
    sort_order: int
    id: int = 0


def capture_components(
    db: Session, item: Item, cache: dict, *, successor_stages: dict[int, PartStage],
) -> list[dict]:
    if item.id not in cache:
        rows = (
            db.query(ItemComponent, Item)
            .join(Item, Item.id == ItemComponent.component_item_id)
            .filter(ItemComponent.parent_item_id == item.id)
            .order_by(ItemComponent.sort_order, ItemComponent.id)
        )
        first_stage_id = item.stages[0].id if item.stages else None
        cache[item.id] = [
            {
                "component_item_id": child.id,
                "qty_per_unit": float(link.qty_per_unit),
                "alt_group": link.alt_group,
                "from_defect": link.from_defect,
                "stage_id": (
                    successor_stages[stage_id].id if stage_id in successor_stages else stage_id
                ),
                "print_name": child.name if not child.stages and child.kind.code in {"pf", "material"} else None,
            }
            for link, child in rows
            for stage_id in (link.stage_id if link.stage_id is not None else first_stage_id,)
        ]
    return cache[item.id]


def snapshot_components(snapshot: list[dict]) -> list[ComponentUse]:
    return [
        ComponentUse(
            row["component_item_id"], row["qty_per_unit"], row["alt_group"],
            row["from_defect"], row["stage_id"], sort_order,
        )
        for sort_order, row in enumerate(snapshot)
    ]


def operation_components(
    snapshot: list[dict], stage: PartStage, extra_stage_ids: tuple[int, ...] = ()
) -> list[ComponentUse]:
    """Комплектующие операции по снимку состава. extra_stage_ids — входные
    операции, которые считаются вместе с текущей (шлифовка щита)."""
    stage_ids = {stage.id, *extra_stage_ids}
    return [row for row in snapshot_components(snapshot) if row.stage_id in stage_ids]
