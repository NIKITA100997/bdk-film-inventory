"""Все pydantic-модели приложения должны быть достроены.

Pydantic v2 не падает на импорте, если аннотация ссылается на неопределённое
имя: он откладывает сборку и помечает модель `__pydantic_complete__ = False`.
Ошибка всплывает позже — при валидации тела запроса (500 на эндпоинте) и при
генерации OpenAPI. Так 10.11.2026 `BatchCuttingPlanItem.area: ProductionArea | None`
ссылался на тип, которого нет в бэкенде, и /units/batch-cutting-plans отдавал 500.
"""

import importlib
import pkgutil

import pydantic

import app


def _iter_models():
    seen: set[int] = set()
    for mod_info in pkgutil.walk_packages(app.__path__, "app."):
        module = importlib.import_module(mod_info.name)
        for name in dir(module):
            obj = getattr(module, name, None)
            if (
                isinstance(obj, type)
                and issubclass(obj, pydantic.BaseModel)
                and obj is not pydantic.BaseModel
                and id(obj) not in seen
            ):
                seen.add(id(obj))
                yield obj


def test_every_model_can_be_rebuilt():
    broken = []
    for model in _iter_models():
        if model.__pydantic_complete__:
            continue
        try:
            rebuilt = model.model_rebuild(raise_errors=True)
        except Exception as exc:  # noqa: BLE001 — собираем все случаи в отчёт
            broken.append(f"{model.__module__}.{model.__name__}: {exc}")
            continue
        if rebuilt is False:
            broken.append(f"{model.__module__}.{model.__name__}: rebuild вернул False")
    assert not broken, "Недостроенные модели:\n" + "\n".join(broken)


def test_openapi_schema_builds():
    from app.main import app as fastapi_app

    schema = fastapi_app.openapi()
    assert "/api/units/batch-cutting-plans" in schema["paths"]


def test_batch_cutting_plan_request_validates():
    from app.schemas.units import BatchCuttingPlanRequest

    payload = BatchCuttingPlanRequest.model_validate(
        {
            "items": [
                {
                    "group_key": "g1",
                    "material": "ПВХ",
                    "color": "белый",
                    "thickness": 0.5,
                    "manufacturer": "Greenwood",
                    "needed_widths_mm": [100.0],
                    "needed_lengths_m": [2.0],
                    "area": "Цех 1",
                }
            ]
        }
    )
    assert payload.items[0].area == "Цех 1"
    assert payload.items[0].manufacturer == "Greenwood"


def test_batch_cutting_plan_item_requires_manufacturer():
    """Без manufacturer позиция не принимается — иначе эндпоинт падал бы 500."""
    import pytest

    from app.schemas.units import BatchCuttingPlanRequest

    with pytest.raises(pydantic.ValidationError):
        BatchCuttingPlanRequest.model_validate(
            {
                "items": [
                    {
                        "group_key": "g1",
                        "material": "ПВХ",
                        "color": "белый",
                        "thickness": 0.5,
                        "needed_widths_mm": [100.0],
                        "needed_lengths_m": [2.0],
                    }
                ]
            }
        )


def test_batch_cutting_plan_endpoint_answers_422_without_manufacturer():
    """Позиция без manufacturer должна отклоняться с 422, а не ронять эндпоинт в 500."""
    from starlette.testclient import TestClient

    from app.core.security import get_current_user
    from app.db.session import SessionLocal
    from app.main import app as fastapi_app
    from app.models.users import User

    db = SessionLocal()
    try:
        user = db.query(User).filter(User.is_active.is_(True)).first()
        assert user is not None
        fastapi_app.dependency_overrides[get_current_user] = lambda: user
        client = TestClient(fastapi_app, raise_server_exceptions=False)
        item = {
            "group_key": "g1",
            "material": "ПВХ",
            "color": "белый",
            "thickness": 0.5,
            "needed_widths_mm": [100.0],
            "needed_lengths_m": [2.0],
        }
        r = client.post("/api/units/batch-cutting-plans", json={"items": [item]})
        assert r.status_code == 422, r.text
        r_ok = client.post(
            "/api/units/batch-cutting-plans",
            json={"items": [{**item, "manufacturer": "Нет такого производителя"}]},
        )
        assert r_ok.status_code == 200, r_ok.text
        assert "g1" in r_ok.json()["plans"]
    finally:
        fastapi_app.dependency_overrides.pop(get_current_user, None)
        db.close()
