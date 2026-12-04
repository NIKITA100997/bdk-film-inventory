"""Create the Factory saw work center and give its panel milling center a neutral name."""
import argparse
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy.orm import Session

from app.models.areas import Area
from app.models.sites import Site


def configure_factory_panel_areas(db: Session) -> tuple[str, str]:
    factory = db.query(Site).filter_by(name="Фабрика", is_active=True).one()
    milling = db.get(Area, "frezerovka_laminirovannykh_paneley")
    if milling is None or milling.site_id != factory.id or not milling.is_active:
        raise ValueError("Не найден действующий участок фрезеровки панелей на Фабрике")
    taken = db.query(Area).filter(Area.name == "Фрезеровка", Area.code != milling.code).first()
    if taken:
        raise ValueError("Название «Фрезеровка» уже занято другим участком")
    code = "raspil_paneley_fabrika"
    saw = db.get(Area, code)
    if saw is not None and (saw.site_id != factory.id or not saw.is_active):
        raise ValueError("Код участка распила уже используется в другой настройке")
    if saw is None:
        saw = Area(code=code, name="Распил — Фабрика", site_id=factory.id, requires_roll_on_report=False)
        db.add(saw)
    # Код сохраняется: на него ссылаются существующие задания, операции и партии.
    milling.name = "Фрезеровка"
    db.flush()
    return saw.code, milling.code


if __name__ == "__main__":
    import app.models  # noqa: F401
    from app.db.session import SessionLocal

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    with SessionLocal() as db:
        print(*configure_factory_panel_areas(db))
        if args.apply:
            db.commit()
