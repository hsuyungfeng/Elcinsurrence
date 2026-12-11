"""Phase 3 API, schema, security (chunked 413, cross-site 403), and CSP static scan tests."""

from __future__ import annotations

import io
import json
import re
from pathlib import Path

import pytest

from elc_audit_engine.case_store.db import get_connection, init_schema
from elc_audit_engine.api.app import create_app


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "cases.sqlite3"
    init_schema(str(db_path))
    from elc_audit_engine.case_store.store import CaseStore
    store = CaseStore(str(db_path))
    monkeypatch.setattr("elc_audit_engine.api.routes.clinic_assist.case_store", lambda: store)
    app = create_app()
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c, db_path


def _seed_lead(db_path: Path) -> None:
    conn = get_connection(str(db_path))
    now = "2026-12-10T10:00:00+08:00"
    conn.execute(
        """
        INSERT INTO clinic_assist_pre_intakes (
            intake_id, visit_date, patient_key, identity_type, chart_no,
            patient_profile_json, cloud_records_json, clinic_history_json,
            status, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        ("int_p3", "2026-12-10", "pk_p3", "NHI", "C003", json.dumps({"name": "林小華", "birth_date": "1985-03-15", "gender": "F"}), "{}", "{}", "scored", now, now),
    )
    conn.execute(
        """
        INSERT INTO clinic_assist_selfpay_leads (
            lead_id, intake_id, patient_key, is_selfpay_patient, lead_status,
            recommended_items_json, notes, synced_to_cloud, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        ("lead_p3", "int_p3", "pk_p3", 0, "new", "[]", "備註 0912345678", 0, now, now),
    )
    conn.commit()
    conn.close()


def test_phase3_endpoints_and_outbox_no_payload_json(client, monkeypatch: pytest.MonkeyPatch) -> None:
    c, db_path = client
    _seed_lead(db_path)

    # 1. Analyze
    r_ana = c.post("/api/clinic-assist/selfpay/analyze", json={"intake_id": "int_p3"})
    assert r_ana.status_code == 200
    assert r_ana.get_json()["analysis"]["intake_id"] == "int_p3"

    # 2. Backup before is_selfpay_patient=1 -> 409
    r_bk_409 = c.post("/api/clinic-assist/sync/doctor-toolbox/backup", json={"lead_id": "lead_p3"})
    assert r_bk_409.status_code == 409

    # 3. PATCH lead to is_selfpay_patient=1 + crm_chart_no
    r_patch = c.patch(
        "/api/clinic-assist/leads/lead_p3",
        json={"is_selfpay_patient": 1, "crm_chart_no": "SYNTH-CHART-P3", "lead_status": "contacted"},
    )
    assert r_patch.status_code == 200
    assert r_patch.get_json()["lead"]["is_selfpay_patient"] == 1

    # 4. Backup dry_run
    r_bk_dry = c.post("/api/clinic-assist/sync/doctor-toolbox/backup", json={"lead_id": "lead_p3", "idempotency_key": "bk-p3-1"})
    assert r_bk_dry.status_code == 200
    assert r_bk_dry.get_json()["status"] == "dry_run"

    # 5. CRM intake / billing / preschedule (mock 503 -> retry_pending)
    monkeypatch.setenv("CRMSCHEDULE_CLINIC_ID", "clinic_p3")
    monkeypatch.setenv("CRMSCHEDULE_HMAC_SECRET", "sec_p3")
    monkeypatch.setenv("CRMSCHEDULE_BASE_URL", "http://127.0.0.1:3100")

    from src.clinic_assist.crm_schedule_client import CrmHttpResponse, UrllibCrmTransport
    monkeypatch.setattr(
        UrllibCrmTransport,
        "post",
        lambda self, url, raw_bytes, headers, timeout_sec: CrmHttpResponse(status_code=503, error="http_503"),
    )

    r_in = c.post("/api/clinic-assist/sync/crm/intake", json={"lead_id": "lead_p3", "facts": {"anatomyRegion": "EXTREMITIES_MSK"}})
    assert r_in.status_code == 200
    assert r_in.get_json()["status"] == "retry_pending"

    r_bill = c.post(
        "/api/clinic-assist/sync/crm/billing",
        json={
            "lead_id": "lead_p3",
            "occurredAt": "2026-12-10T09:30:00Z",
            "billingType": "SELF_PAY",
            "anatomyRegion": "EXTREMITIES_MSK",
            "totalAmount": 1000,
            "lineItems": [{"itemCode": "SP-01", "nameZh": "療程", "category": "ORDER", "quantity": 1, "unitAmount": 1000, "subtotalAmount": 1000}],
        },
    )
    assert r_bill.status_code == 200

    r_pre = c.post(
        "/api/clinic-assist/sync/crm/preschedule",
        json={"lead_id": "lead_p3", "spec": {"intentCertainty": "CONFIRMED", "itemLabel": "評估", "confidence": 0.8}},
    )
    assert r_pre.status_code == 200

    # 6. GET /sync/outbox must NOT return payload_json
    r_ob = c.get("/api/clinic-assist/sync/outbox?lead_id=lead_p3")
    assert r_ob.status_code == 200
    items = r_ob.get_json()["items"]
    assert len(items) >= 4
    for item in items:
        assert "payload_json" not in item


def test_phase3_security_chunked_413_cross_origin_403_and_csp(client) -> None:
    c, _ = client

    # Cross-site Origin on POST and PATCH -> 403
    r_post_403 = c.post(
        "/api/clinic-assist/selfpay/analyze",
        json={"intake_id": "x"},
        headers={"Origin": "https://evil.example.com"},
    )
    assert r_post_403.status_code == 403

    r_patch_403 = c.patch(
        "/api/clinic-assist/leads/lead_x",
        json={"lead_status": "contacted"},
        headers={"Origin": "https://evil.example.com"},
    )
    assert r_patch_403.status_code == 403

    # Chunked > 1MB without Content-Length -> 413
    oversized = b'{"intake_id":"' + (b"a" * (1_048_576 + 100)) + b'"}'
    r_413 = c.post(
        "/api/clinic-assist/selfpay/analyze",
        data=oversized,
        content_type="application/json",
    )
    assert r_413.status_code == 413

    # CSP static scan
    repo_root = Path(__file__).resolve().parent.parent
    html_text = (repo_root / "static" / "clinic_assist.html").read_text(encoding="utf-8")
    js_text = (repo_root / "static" / "js" / "clinic_assist.js").read_text(encoding="utf-8")

    assert not re.search(r"<script(?![^>]*\bsrc=)", html_text, re.IGNORECASE)
    assert not re.search(r"\bstyle\s*=", html_text, re.IGNORECASE)
    assert not re.search(r"\bon[a-z]+\s*=", html_text, re.IGNORECASE)
    assert "innerHTML" not in js_text
    assert "outerHTML" not in js_text
    assert "insertAdjacentHTML" not in js_text
