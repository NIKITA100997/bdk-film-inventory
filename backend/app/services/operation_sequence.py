"""Порядок производственных операций для экранов монитора и проверки отчётов."""


def area_operation_sequence(area: str, part_name: str | None = None) -> int:
    """Возвращает порядок операции для заданий без явного PartStage.

    Для детали с маршрутом порядок берётся из PartStage.sequence_order.
    Эти значения описывают только операции, определяемые участком.
    """
    name = (part_name or "").lower()
    if area == "sborka_karkasov":
        return 10
    if area == "raspil_paneley_fabrika":
        return 20
    if area == "skleyka_mdf_s_zagotovkoy":
        return 20 if any(word in name for word in ("распил", "заготовк")) else 25
    if area in ("frezerovka", "frezerovka_paneley"):
        return 30
    if area in ("shlifovka", "shlifovka_paneley"):
        return 40
    if area == "uchastok_membranno_vakuumnykh_pressov":
        return 50
    if area == "fabrika":
        return 51
    if area == "frezerovka_laminirovannykh_paneley":
        return 60
    if area == "skleyka_shchitov":
        return 70
    if area == "frezerovka_perimetra_shchitov":
        return 75
    if area == "kromka_shchitovykh_dverey":
        return 80
    if area == "frezerovka_pod_zamok":
        return 85
    if area == "sborka_shchitovykh_dverey":
        return 90
    if area == "upakovka_shchitovykh_dverey":
        return 95
    return 100
