"""Phase 3.5 API, schema parity, and end-to-end purge tests in Elcinsurrence."""

from __future__ import annotations

import importlib.util
import json
import sqlite3
from pathlib import Path

from elc_audit_engine.api.app import create_app
from elc_audit_engine.case_store.db import init_schema


def _table_columns(db_path: Path) -> dict[str, list[str]]:
    conn = sqlite3.connect(str(db_path))
    try:
        tables = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'clinic_assist_%' ORDER BY name"
            ).fetchall()
        ]
        result: dict[str, list[str]] = {}
        for t in tables:
            cols = sorted(r[1] for r in conn.execute(f"PRAGMA table_info({t})").fetchall())
            result[t] = cols
        return result
    finally:
        conn.close()


def test_schema_parity_with_clinic_assist_conftest(tmp_path: Path) -> None:
    elc_db = tmp_path / "elc.sqlite3"
    ca_db = tmp_path / "ca.sqlite3"

    init_schema(elc_db)

    conftest_path = Path(__file__).resolve().parents[2] / "ClinicAssist" / "tests" / "conftest.py"
    spec = importlib.util.spec_from_file_location("ca_conftest", str(conftest_path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.init_clinic_assist_schema(ca_db)

    assert _table_columns(elc_db) == _table_columns(ca_db)


def test_init_schema_idempotent_upgrade_and_candidate_migration(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.sqlite3"
    init_schema(db_path)

    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        INSERT INTO clinic_assist_selfpay_leads (
            lead_id, intake_id, patient_key, is_selfpay_patient, lead_status,
            recommended_items_json, synced_to_cloud, created_at, updated_at
        ) VALUES ('LEAD-OLD', 'CA-OLD', 'PK-OLD', 0, 'candidate', '[]', 0, '2026-12-01', '2026-12-01')
        """
    )
    conn.commit()
    conn.close()

    # Re-run init_schema -> idempotent and migrates 'candidate' -> 'new'
    init_schema(db_path)
    conn = sqlite3.connect(str(db_path))
    status = conn.execute(
        "SELECT lead_status FROM clinic_assist_selfpay_leads WHERE lead_id = 'LEAD-OLD'"
    ).fetchone()[0]
    conn.close()
    assert status == "new"


def test_phase3_5_api_pre_intake_reconciliation_and_purge(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CLINIC_ASSIST_HMAC_KEY", "test-hmac-key")
    monkeypatch.setenv("ELC_DATA_DIR", str(tmp_path))
    app = create_app()
    client = app.test_client()

    # 1. Cross-site / untrusted Origin -> 403
    resp_403 = client.post(
        "/api/clinic-assist/maintenance/purge-cloud-records",
        headers={"Origin": "https://evil.example.com"},
        json={"max_age_hours": 24},
    )
    assert resp_403.status_code == 403

    # 2. POST /pre-intake returns reconciliation
    resp = client.post(
        "/api/clinic-assist/pre-intake",
        json={
            "visit_date": "2026-12-01",
            "id_number": "A123456789",
            "chart_no": "C001",
            "patient_profile": {
                "name": "測試病患",
                "birth_date": "1980-01-01",
                "gender": "M",
            },
            "cloud_records": {
                "diagnoses": [{"icd10": "E11.9", "name": "糖尿病"}],
                "allergies": [{"substance": "Penicillin"}],
            },
            "clinic_history": {"diagnoses": [], "allergies": []},
        },
    )
    assert resp.status_code == 200, resp.get_json()
    data = resp.get_json()
    assert data["status"] == "ok"
    assert "reconciliation" in data
    assert data["reconciliation"]["allergy_discrepancies"]["cloud_only"] == ["penicillin"]

    # 3. POST /maintenance/purge-cloud-records purges past visit_date intake
    resp_purge = client.post(
        "/api/clinic-assist/maintenance/purge-cloud-records",
        json={"max_age_hours": 0},
    )
    assert resp_purge.status_code == 200
    pdata = resp_purge.get_json()
    assert pdata["status"] == "ok"
    assert pdata["purged_count"] >= 1
    assert pdata["max_age_hours"] == 0
