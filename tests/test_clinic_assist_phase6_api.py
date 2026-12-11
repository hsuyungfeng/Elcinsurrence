"""Phase 6 API tests: single-instance clinic_id lock on /api/clinic-assist/pre-intake/fhir."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from elc_audit_engine.api.app import create_app
from elc_audit_engine.case_store.db import init_schema


def _mock_fhir_bundle(id_no: str = "A123456789") -> dict:
    return {
        "resourceType": "Bundle",
        "type": "collection",
        "entry": [
            {
                "resource": {
                    "resourceType": "Patient",
                    "id": "pat-001",
                    "identifier": [{"system": "urn:oid:2.16.886.101.20003", "value": id_no}],
                    "gender": "female",
                    "birthDate": "1985-05-15",
                }
            }
        ],
    }


@pytest.fixture
def phase6_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "cases.sqlite3"
    init_schema(str(db_path))

    clinics_cfg = tmp_path / "clinics.json"
    clinics_cfg.write_text(
        json.dumps(
            {
                "default_clinic_id": "clinic-a",
                "clinics": {
                    "clinic-a": {"crm_hmac_secret_env": "SEC_A"},
                    "clinic-b": {"crm_hmac_secret_env": "SEC_B"},
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("ELC_CASE_DB_PATH", str(db_path))
    monkeypatch.setenv("CLINIC_ASSIST_CLINICS_CONFIG", str(clinics_cfg))
    monkeypatch.setenv("CLINIC_ASSIST_HMAC_KEY", "test-patient-hmac-key")
    app = create_app()
    app.config["TESTING"] = True
    from elc_audit_engine.api.context import case_store

    with app.app_context():
        actual_db_path = Path(case_store().db_path)
    return app.test_client(), actual_db_path


def test_fhir_single_instance_clinic_lock_and_idempotency(phase6_client) -> None:
    client, db_path = phase6_client
    bundle = _mock_fhir_bundle()

    # 1. Matching X-Clinic-Id -> 200 & writes clinic_id='clinic-a'
    r1 = client.post(
        "/api/clinic-assist/pre-intake/fhir",
        json=bundle,
        headers={"X-Clinic-Id": "clinic-a"},
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    )
    assert r1.status_code == 200
    assert r1.get_json()["is_update"] is False

    # 2. Same-day re-swipe -> is_update=True, single row in pre_intakes
    r2 = client.post(
        "/api/clinic-assist/pre-intake/fhir",
        json=bundle,
        headers={"X-Clinic-Id": "clinic-a"},
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    )
    assert r2.status_code == 200
    assert r2.get_json()["is_update"] is True

    conn = sqlite3.connect(str(db_path))
    try:
        cnt = conn.execute("SELECT COUNT(*) FROM clinic_assist_pre_intakes").fetchone()[0]
        assert cnt == 1
        cid = conn.execute("SELECT clinic_id FROM clinic_assist_selfpay_leads").fetchone()[0]
        assert cid == "clinic-a"
    finally:
        conn.close()

    # 3. Other clinic in config (clinic-b) rejected with 400
    r_other = client.post(
        "/api/clinic-assist/pre-intake/fhir",
        json=bundle,
        headers={"X-Clinic-Id": "clinic-b"},
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    )
    assert r_other.status_code == 400

    # 4. Unknown clinic rejected with 400
    r_evil = client.post(
        "/api/clinic-assist/pre-intake/fhir",
        json=bundle,
        headers={"X-Clinic-Id": "unknown-evil"},
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    )
    assert r_evil.status_code == 400

    # 5. Header & query mismatch -> 400
    r_mis = client.post(
        "/api/clinic-assist/pre-intake/fhir?clinic_id=clinic-b",
        json=bundle,
        headers={"X-Clinic-Id": "clinic-a"},
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    )
    assert r_mis.status_code == 400

    # 6. No header -> backward compatible default clinic_id
    r_no_hdr = client.post(
        "/api/clinic-assist/pre-intake/fhir",
        json=bundle,
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    )
    assert r_no_hdr.status_code == 200
