"""Phase 5 API tests: schema sync, CRM outcome webhook, LAN trust, and Origin guards."""

from __future__ import annotations

import json
import sqlite3
import sys
import time
from pathlib import Path

import pytest

from elc_audit_engine.api.app import create_app
from elc_audit_engine.case_store.db import init_schema

_CLINIC_ASSIST_ROOT = Path(__file__).resolve().parents[2] / "ClinicAssist"
if str(_CLINIC_ASSIST_ROOT) not in sys.path:
    sys.path.insert(0, str(_CLINIC_ASSIST_ROOT))

from src.clinic_assist_contracts.hmac_auth import build_signed_headers  # noqa: E402


@pytest.fixture
def phase5_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "cases.sqlite3"
    init_schema(str(db_path))
    monkeypatch.setenv("ELC_CASE_DB_PATH", str(db_path))
    monkeypatch.setenv("CLINIC_ASSIST_HMAC_KEY", "test-patient-hmac-key")
    monkeypatch.setenv("CRMSCHEDULE_CLINIC_ID", "clinic-a")
    monkeypatch.setenv("CRMSCHEDULE_HMAC_SECRET", "test-secret-a")
    app = create_app()
    app.config["TESTING"] = True
    return app.test_client(), db_path


def test_phase5_schema_sync(tmp_path: Path) -> None:
    db_path = tmp_path / "cases.sqlite3"
    init_schema(str(db_path))
    conn = sqlite3.connect(str(db_path))
    try:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert "clinic_assist_selfpay_outcomes" in tables
        lead_cols = {
            row[1]
            for row in conn.execute("PRAGMA table_info(clinic_assist_selfpay_leads)").fetchall()
        }
        assert "clinic_id" in lead_cols
    finally:
        conn.close()


def test_crm_outcome_webhook_all_status_codes(phase5_client, monkeypatch: pytest.MonkeyPatch) -> None:
    client, db_path = phase5_client

    # Seed pre-intake + lead with crm_chart_no
    pre_res = client.post(
        "/api/clinic-assist/pre-intake",
        json={
            "clinic_id": "clinic-a",
            "visit_date": "2026-10-01",
            "identity_type": "national_id",
            "national_id": "A123456789",
            "chart_no": "C001",
            "patient_profile": {"age": 40},
            "cloud_records": {"medications": [], "diagnoses": []},
            "clinic_history": {"visits": []},
        },
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    )
    assert pre_res.status_code == 200
    lead_id = f"LEAD-{pre_res.get_json()['intake_id'][3:]}"

    patch_res = client.patch(
        f"/api/clinic-assist/leads/{lead_id}",
        json={"crm_chart_no": "CRM-500", "clinic_id": "clinic-a"},
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    )
    assert patch_res.status_code == 200

    now = int(time.time())
    payload = {
        "schemaVersion": "crm_outcome_v1",
        "clinicId": "clinic-a",
        "idempotencyKey": "webhook-paid-0001",
        "crmChartNo": "CRM-500",
        "outcomeType": "paid",
        "amountNtd": 12000,
        "occurredAt": "2026-10-02T10:00:00Z",
    }
    raw_bytes = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    headers = build_signed_headers("clinic-a", "test-secret-a", raw_bytes, timestamp=now)

    # 200 OK
    r200 = client.post(
        "/api/clinic-assist/webhooks/crm/outcome",
        data=raw_bytes,
        headers=headers,
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    )
    assert r200.status_code == 200
    assert r200.get_json()["lead_status"] == "converted"

    # 200 Deduplicated
    r_dup = client.post(
        "/api/clinic-assist/webhooks/crm/outcome",
        data=raw_bytes,
        headers=headers,
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    )
    assert r_dup.status_code == 200
    assert r_dup.get_json()["deduplicated"] is True

    # 409 Conflict (same key, different payload)
    diff_payload = dict(payload, amountNtd=15000)
    diff_bytes = json.dumps(diff_payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    diff_headers = build_signed_headers("clinic-a", "test-secret-a", diff_bytes, timestamp=now)
    r409 = client.post(
        "/api/clinic-assist/webhooks/crm/outcome",
        data=diff_bytes,
        headers=diff_headers,
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    )
    assert r409.status_code == 409

    # 404 Unknown patient
    unknown_payload = dict(payload, idempotencyKey="webhook-unknown-0001", crmChartNo="CRM-999")
    unknown_bytes = json.dumps(unknown_payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    unknown_headers = build_signed_headers("clinic-a", "test-secret-a", unknown_bytes, timestamp=now)
    r404 = client.post(
        "/api/clinic-assist/webhooks/crm/outcome",
        data=unknown_bytes,
        headers=unknown_headers,
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    )
    assert r404.status_code == 404

    # 401 Invalid HMAC
    bad_headers = dict(headers)
    bad_headers["X-HMAC-SHA256"] = "0" * 64
    r401 = client.post(
        "/api/clinic-assist/webhooks/crm/outcome",
        data=raw_bytes,
        headers=bad_headers,
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    )
    assert r401.status_code == 401

    # 413 >64KB
    big_bytes = b"{" + b" " * 65536 + b"}"
    r413 = client.post(
        "/api/clinic-assist/webhooks/crm/outcome",
        data=big_bytes,
        headers=headers,
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    )
    assert r413.status_code == 413

    # 403 Untrusted IP
    r_ip = client.post(
        "/api/clinic-assist/webhooks/crm/outcome",
        data=raw_bytes,
        headers=headers,
        environ_base={"REMOTE_ADDR": "8.8.8.8"},
    )
    assert r_ip.status_code == 403

    # 403 Cross-site Origin
    cross_headers = dict(headers)
    cross_headers["Origin"] = "https://evil.example.com"
    r_origin = client.post(
        "/api/clinic-assist/webhooks/crm/outcome",
        data=raw_bytes,
        headers=cross_headers,
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    )
    assert r_origin.status_code == 403

    # 500 Secret not configured
    monkeypatch.delenv("CRMSCHEDULE_HMAC_SECRET", raising=False)
    r500 = client.post(
        "/api/clinic-assist/webhooks/crm/outcome",
        data=raw_bytes,
        headers=headers,
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    )
    assert r500.status_code == 500
