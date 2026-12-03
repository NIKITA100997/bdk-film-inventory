"""Столбцы строки двери как в Excel-мониторе щитовых (13.10): № счёта |
Серия | Размер | Цвет | Наименование (как в графике/счёте 1С) — каждое в
своём столбце, без повторов размера в названии и в характеристиках. Плюс
кромка — для фрезеровки периметра: у ABS обязательно её толщина."""

import re

_THICK = re.compile(r"(\d+(?:[.,]\d+)?)\s*мм", re.I)


def _num(v) -> str:
    return re.sub(r"\s*мм$", "", str(v or "")).strip()


_EDGE = re.compile(r"\bкромк[а-яё]*\s+", re.I)
_SIDES = re.compile(r"^(?:с\s+)?([24])\s*(?:[-–]?\s*[хx](?!\d)(?:\s+сторон\w*)?|сторон\w*)", re.I)
_EDGE_KIND = re.compile(r"\b(?:abs|абс|пэт|pet|алюмин\w*|alum\w*)\b", re.I)


def _edge_fields(text: str) -> tuple[str, str, str]:
    material = _EDGE_KIND.search(text)
    thickness = _THICK.search(text)
    kind = material.group().lower() if material else ""
    color = " ".join(_THICK.sub(" ", _EDGE_KIND.sub(" ", text)).split()).strip(" ,.:—-")
    return kind, thickness.group(1).replace(".", ",") if thickness else "", color


def _edge_clause(text: str) -> tuple[str, str, str, int | None]:
    kind = thickness = color = ""
    sides = None
    for clause in _EDGE.split(text or "")[1:]:
        clause = re.split(r"[();]|,(?!\d)|\s+[—–-]\s+", clause, maxsplit=1)[0].strip(" :")
        side = _SIDES.match(clause)
        if side:
            sides = int(side.group(1))
            clause = clause[side.end():].lstrip(" ,:")
        if not clause or clause[0].isdigit():
            # После количества сторон часто идут размеры двери и декор.
            if not _THICK.match(clause):
                continue
        k, t, c = _edge_fields(clause)
        kind, thickness, color = k or kind, t or thickness, c or color
    return kind, thickness, color, sides


def edge_parts(by: dict, text: str, fallback_text: str = "") -> dict:
    """Исполнение кромки из строки заказа, затем из свойств позиции."""
    src_kind, src_thickness, src_color, sides = _edge_clause(text)
    saved_kind, saved_thickness, _ = _edge_fields(str(by.get("кромка") or ""))
    value_kind, value_thickness, value_color = _edge_fields(str(by.get("цвет_кромки") or ""))
    fallback_kind, fallback_thickness, fallback_color, fallback_sides = _edge_clause(fallback_text)
    kind = src_kind or value_kind or saved_kind or fallback_kind
    color = src_color or value_color or fallback_color
    thickness = src_thickness
    if not thickness and (not src_kind or src_kind == (value_kind or saved_kind)):
        thickness = value_thickness or saved_thickness
    if not thickness and (not kind or kind == fallback_kind):
        thickness = fallback_thickness
    sides = sides if sides is not None else fallback_sides
    if kind.startswith(("алюм", "alum")):
        edge_type = "алюминий"
    elif kind in ("пэт", "pet"):
        edge_type = f"ПЭТ {thickness or '1'} мм"
    elif kind or color or thickness or sides or by.get("кромка"):
        edge_type = f"ABS {thickness or '2'} мм"
    else:
        edge_type = ""
    return {"edge_type": edge_type, "edge_color": color, "edge_sides": sides}


def door_cols(chars: list[dict], source: str | None = None, fallback_name: str | None = None) -> dict:
    by = {c["code"]: c["value"] for c in chars or []}
    w, h = _num(by.get("ширина")), _num(by.get("высота"))
    t = _num(by.get("толщина"))
    src = (source or fallback_name or "").strip()
    if t and w and h:
        size_str = f"{t}х{w}х{h}"
    elif w and h:
        size_str = f"{w}х{h}"
    else:
        # Приоритет дверных габаритов (напр. 800х2000 или 24х810х2010), исключая мелкие молдинги вроде 5х3
        m_s = re.search(r"\b(?:(\d{1,2}(?:[.,]\d+)?)\s*[хx]\s*)?(\d{3,4}\s*[хx]\s*\d{3,4})\b", src)
        if not m_s:
            m_s = re.search(r"(\d+(?:[.,]\d+)?\s*[хx]\s*\d+(?:\s*[хx]\s*\d+)?)", src)
        size_str = m_s.group(0 if m_s and m_s.lastindex is None else 0).replace(" ", "") if m_s else ""

    col = str(by.get("цвет") or "")
    if not col:
        # 1. Шаблон 1С: ' - <ЦВЕТ>'
        m_dash = re.search(r"-\s+([А-Яа-яЁёA-Za-z0-9\s\-]+?)(?:\s*\(|\s+кромка|\s+Молдинг|\s+стекло|\s+под\s+замок|\s+с\s+молдинг|$)", src)
        if m_dash:
            col = m_dash.group(1).strip()
        # 2. Шаблон по типу плёнки: (ПЭТ|ПВХ|Полипропилен) ...
        if not col:
            m_c = re.search(r"\((?:ПЭТ|ПВХ|Полипропилен)\s+([^,)]+)", src)
            if not m_c:
                m_c = re.search(r"(?:ПЭТ|ПВХ|Полипропилен)\s+([А-Яа-яЁёA-Za-z0-9\s\-]+?)(?:,|\s+с\s+|\s+под\s+|$)", src)
            if m_c:
                col = m_c.group(1).strip()
        if not col and fallback_name:
            m_fn = re.search(r"(?:ПЭТ|ПВХ|Полипропилен)\s+([А-Яа-яЁёA-Za-z0-9\s\-]+?)(?:,|\s+с\s+|\s+под\s+|$)", fallback_name)
            if m_fn:
                col = m_fn.group(1).strip()

    # Дедупликация повторов в наименовании декора (напр. 'Белый матовый EVO Белый матовый EVO')
    if col:
        parts = col.split()
        half = len(parts) // 2
        if half > 0 and parts[:half] == parts[half:half*2]:
            col = " ".join(parts[:half])

    ep = edge_parts(by, source or "", fallback_name or "")
    return {
        "series": str(by.get("серия") or "") or (re.search(r"\b([А-ЯA-Z]-\d+(?:\.\d+)?)\b", src).group(1) if re.search(r"\b([А-ЯA-Z]-\d+(?:\.\d+)?)\b", src) else ""),
        "size": size_str,
        "color": col,
        "source": src,
        "edge": ", ".join(filter(None, [ep["edge_type"], ep["edge_color"]])) if ep["edge_type"] else "",
        **ep,
    }
