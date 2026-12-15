"""Аналоги ширин штрипса плёнки (раздел про аналоги ширин при выдаче) —
разные детали могут указывать чуть разную ширину штрипса для одной и той
же на деле взаимозаменяемой плёнки (290/285/287мм у "Стоевой"), и склад
должен уметь выдать любую из них под потребность в любой другой. Группы
заводятся вручную (DictionaryAdmin.tsx → «Аналоги ширин штрипса»), не
автоматическим допуском в мм — см. WidthAnalogGroup."""

from collections import defaultdict

from sqlalchemy.orm import Session

from app.db.read_cache import read_cache

from app.models.production import ProductionTaskLine
from app.models.width_analogs import WidthAnalogMember
from app.services.production import calc_default_strip_width


def equivalent_widths(db: Session, width_mm: float) -> list[float]:
    """Все ширины из той же группы аналогов, включая саму width_mm. Ширина
    вне всех групп — список из одного элемента (сама она), т.е. поведение
    как раньше (точное совпадение)."""
    cache = read_cache(db, "width_analog_catalog")
    if cache is not None:
        if "by_width" not in cache:
            groups = defaultdict(list)
            for group_id, width in db.query(WidthAnalogMember.group_id, WidthAnalogMember.width_mm):
                groups[group_id].append(float(width))
            cache["by_width"] = {width: group for group in groups.values() for width in group}
        return cache["by_width"].get(width_mm, [width_mm])
    member = db.query(WidthAnalogMember).filter(WidthAnalogMember.width_mm == width_mm).first()
    if member is None:
        out = [width_mm]
    else:
        out = [float(m.width_mm) for m in db.query(WidthAnalogMember).filter(WidthAnalogMember.group_id == member.group_id).all()]
    return out


def effective_strip_width(line: ProductionTaskLine) -> float | None:
    if line.strip_width_mm is not None:
        return float(line.strip_width_mm)
    if not line.material_id:
        return None
    return calc_default_strip_width(line.part_name, float(line.width_mm))


def report_strip_over_mm(db: Session) -> float:
    """Допуск «штрипс шире нужного» для отчёта (Параметры расчётов, 15.10)."""
    from app.models.abc import CalcSettings

    cache = read_cache(db, "strip_width_settings")
    if cache is not None and "over_mm" in cache:
        return cache["over_mm"]
    settings = db.get(CalcSettings, 1)
    value = float(settings.report_strip_over_mm) if settings is not None and settings.report_strip_over_mm is not None else 10.0
    if cache is not None:
        cache["over_mm"] = value
    return value


def strip_width_fits(unit_w: float, strip_w: float, equiv: set[float], over_mm: float) -> bool:
    """Рулон годится под строку: та же ширина или аналог, или шире нужного
    не больше чем на over_mm (лишнее обрезают; 15.10 — Филадельфия Крем 140
    под строку 135)."""
    return unit_w in equiv or (strip_w < unit_w <= strip_w + over_mm + 1e-6)
