from sqlalchemy import select

from app.models.dictionaries import MaterialSku


def film_spec(item):
    """Operational film identity. The third slot preserves existing basket keys."""
    return item.material_id, item.color_id, None


def film_sku_ids(sku: MaterialSku):
    return select(MaterialSku.id).where(
        MaterialSku.material_id == sku.material_id,
        MaterialSku.color_id == sku.color_id,
    )
