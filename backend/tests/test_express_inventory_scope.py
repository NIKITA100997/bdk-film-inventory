from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.api import part_counts as api
from app.models.control import PeriodClosing
from app.models.dictionaries import MaterialSku
from app.models.events import EventType, MaterialEvent
from app.models.part_counts import PartCountLine, PartCountSession
from app.models.storage import Rack, RackType, Warehouse
from app.models.units import MaterialUnit, UnitStatus


def test_scoped_express_inventory(monkeypatch):
    engine = create_engine("sqlite://")
    for model in (Warehouse, Rack, MaterialSku, MaterialUnit, PartCountSession, PartCountLine, MaterialEvent, PeriodClosing):
        model.__table__.create(engine)
    user = SimpleNamespace(id=1, is_superuser=True, roles=[])
    monkeypatch.setattr(api, "_detail", lambda db, session, user: session)
    monkeypatch.setattr(api, "_lines_out", lambda *args: [])
    monkeypatch.setattr(api, "ScanCodeOut", SimpleNamespace)
    monkeypatch.setattr("app.services.unit_stock.validate_zone_rule", lambda *args: None)

    with Session(engine) as db:
        warehouse = Warehouse(name="Test", is_active=True)
        db.add(warehouse)
        db.flush()
        rack = Rack(code="R-1", warehouse_id=warehouse.id, type=RackType.ROLL, shelf_count=3, is_active=True)
        db.add(rack)
        units = [
            MaterialUnit(material_sku_id=1, status=UnitStatus.NA_KHRANENII,
                         width_mm=1000, length_m=25, location_code=cell,
                         upd_number="TEST", pallet_number="TEST")
            for cell in ("R-1-01", "R-1-02")
        ]
        db.add_all(units)
        db.commit()
        payload = api.SessionCreate(place_type="warehouse", place_ref=str(warehouse.id))
        payload.scope = api.ScopeIn(rack_id=rack.id, cell_codes=["R-1-01", "R-1-03"])
        assert api.warehouse_preview(payload, db, user) == {"expected_units": 1}
        assert db.query(PartCountSession).count() == 0
        session = api.start_session(payload, db, user)
        line = db.query(PartCountLine).filter_by(session_id=session.id).one()
        assert line.material_unit_id == units[0].id
        assert session.scope["cell_codes"] == ["R-1-01", "R-1-03"]

        with pytest.raises(HTTPException) as busy:
            api.start_session(payload, db, user)
        assert busy.value.status_code == 409

        selected = api.scan_code(session.id, api.ScanCodeIn(barcode="R-1-03"), db, user)
        assert selected.action == "cell_selected"
        with pytest.raises(HTTPException) as outside:
            api.scan_code(session.id, api.ScanCodeIn(barcode="R-1-02"), db, user)
        assert outside.value.status_code == 422

        scan = api.ScanCodeIn(barcode=str(units[0].id), current_cell="R-1-01", auto_confirm=False)
        for _ in range(2):
            api.scan_code(session.id, scan, db, user)
        assert session.scope["found_film"] == {str(line.id): "R-1-01"}
        assert line.counted_qty is None

        api.scan_code(session.id, api.ScanCodeIn(barcode="LABEL-UNKNOWN", current_cell="R-1-01"), db, user)
        assert session.scope["unknown_barcodes"] == {"LABEL-UNKNOWN": "R-1-01"}

        destination = api.RelocateLineIn(new_location_code="R-1-03")
        for _ in range(2):
            api.relocate_line_unit(session.id, line.id, destination, db, user)
        assert session.scope["moved_film_from"] == {str(line.id): "R-1-01"}
        assert units[0].location_code == "R-1-03"
        assert units[0].length_m == 25
        event = db.query(MaterialEvent).filter_by(event_type=EventType.INVENTARIZATSIYA_PEREMESHCHENO).one()
        assert (event.from_cell, event.to_cell) == ("R-1-01", "R-1-03")
