from pathlib import Path
import sys
from types   import SimpleNamespace
from uuid    import uuid4

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pytest
from fastapi import HTTPException

from app.core.enum               import STATUS_CODE_ENUM
from app.schemas.medicine_schema import MedicineCreate, MedicineUpdate
from app.services.medicine_service import MedicineService


class _FakeSession:
    def __init__(self):
        self.added     = []
        self.committed = 0
        self.refreshed = []

    def add(self, obj):
        self.added.append(obj)

    def commit(self):
        self.committed += 1

    def refresh(self, obj):
        self.refreshed.append(obj)


def _fake_med(
    *
    , name          : str = "Adrénaline"
    , code          : str = "INJ_ADR_NALINE_1MG"
    , category_code : str = "INJECTION"
    , form_code     : str = "AMP"
    , dosage        : str = "1mg"
    , status_code   : str = "ACTIVE"
):
    return SimpleNamespace(
        id               = uuid4()
        , code           = code
        , name           = name
        , category_code  = category_code
        , form_code      = form_code
        , form           = SimpleNamespace(name = "Amp")
        , dosage         = dosage
        , unit_label     = None
        , is_narcotic    = False
        , narcotic_doc_no = None
        , sort_order     = 1
        , min_stock      = 10
        , note           = None
        , status_code    = status_code
        , updated_by     = None
        , updated_datetime = None
    )


def test_create_medicine_rejects_active_duplicate(monkeypatch):
    existing = _fake_med(status_code = STATUS_CODE_ENUM.ACTIVE.value)
    session  = _FakeSession()

    monkeypatch.setattr(MedicineService, "_require_category", staticmethod(lambda s, c: SimpleNamespace(is_narcotic = False)))
    monkeypatch.setattr(MedicineService, "_require_form", staticmethod(lambda s, f: SimpleNamespace(code = f)))
    monkeypatch.setattr(MedicineService, "_find_matching_medicine", staticmethod(lambda **kw: existing))

    payload = MedicineCreate(
        name          = " Adrénaline "
        , category_code = "INJECTION"
        , form_code     = "AMP"
        , dosage        = " 1mg "
    )

    with pytest.raises(HTTPException) as exc:
        MedicineService.create_medicine(session, payload, "admin")

    assert exc.value.status_code == 409
    assert session.committed == 0
    assert session.added == []


def test_create_medicine_reactivates_inactive_match(monkeypatch):
    inactive = _fake_med(status_code = STATUS_CODE_ENUM.INACTIVE.value)
    session  = _FakeSession()

    monkeypatch.setattr(MedicineService, "_require_category", staticmethod(lambda s, c: SimpleNamespace(is_narcotic = False)))
    monkeypatch.setattr(MedicineService, "_require_form", staticmethod(lambda s, f: SimpleNamespace(code = f)))
    monkeypatch.setattr(MedicineService, "_find_matching_medicine", staticmethod(lambda **kw: inactive))
    monkeypatch.setattr(MedicineService, "get_medicine", staticmethod(lambda s, mid: inactive))

    payload = MedicineCreate(
        name          = " Adrénaline "
        , category_code = "INJECTION"
        , form_code     = "AMP"
        , dosage        = " 1mg "
        , min_stock     = 25
        , note          = "Restored"
    )

    res = MedicineService.create_medicine(session, payload, "admin")

    assert res.id == inactive.id
    assert res.code == "INJ_ADR_NALINE_1MG"
    assert res.status_code == STATUS_CODE_ENUM.ACTIVE.value
    assert inactive.min_stock == 25
    assert inactive.note == "Restored"
    assert inactive.updated_by == "admin"
    assert session.committed == 1
    assert session.added == []


def test_update_medicine_rejects_active_duplicate(monkeypatch):
    target   = _fake_med(name = "OtherMed", code = "OTHER_1")
    existing = _fake_med(name = "Adrénaline", code = "INJ_ADR_NALINE_1MG", status_code = STATUS_CODE_ENUM.ACTIVE.value)
    session  = _FakeSession()

    monkeypatch.setattr(MedicineService, "get_medicine", staticmethod(lambda s, mid: target))
    monkeypatch.setattr(MedicineService, "_find_matching_medicine", staticmethod(lambda **kw: existing))

    payload = MedicineUpdate(name = "Adrénaline", dosage = "1mg")

    with pytest.raises(HTTPException) as exc:
        MedicineService.update_medicine(session, target.id, payload, "admin")

    assert exc.value.status_code == 409
    assert session.committed == 0
