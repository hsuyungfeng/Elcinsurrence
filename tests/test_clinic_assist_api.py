"""API integration and security tests for Elcinsurrence ClinicAssist Phase 1."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from elc_audit_engine.api.app import create_app
from elc_audit_engine.case_store.db import init_schema
from elc_audit_engine.case_store.store import CaseStore


def _make_valid_tw_id(prefix: str = "A12345678") -> str:
    letter_map = {
        "A": 10, "B": 11, "C": 12, "D": 13, "E": 14, "F": 15, "G": 16, "H": 17,
        "I": 34, "J": 18, "K": 19, "L": 20, "M": 21, "N": 22, "O": 35, "P": 23,
        "Q": 24, "R": 25, "S": 26, "T": 27, "U": 28, "V": 29, "W": 32, "X": 30,
        "Y": 31, "Z": 33,
    }
    weights = (1, 9, 8, 7, 6, 5, 4, 3, 2, 1)
    fv = letter_map[prefix[0]]
    digits = [fv // 10, fv % 10] + [int(c) for c in prefix[1:]]
    s = sum(d * w for d, w in zip(digits, weights))
    check = (10 - (s % 10)) % 10
    return f"{prefix}{check}"


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "cases.sqlite3"
    key_file = tmp_path / "keys" / "hmac.key"
    monkeypatch.setenv("CLINIC_ASSIST_HMAC_KEY_FILE", str(key_file))
    monkeypatch.delenv("CLINIC_ASSIST_HMAC_KEY", raising=False)

    init_schema(str(db_path))
    store = CaseStore(str(db_path))
    app = create_app(case_store=store)
    app.config["TESTING"] = True
    return app.test_client(), db_path


def test_init_schema_creates_3_tables_and_5_indexes(tmp_path: Path) -> None:
    db_path = tmp_path / "schema_check.sqlite3"
    init_schema(str(db_path))
    conn = sqlite3.connect(str(db_path))
    try:
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        indexes = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
        }
        assert {
            "clinic_assist_pre_intakes",
            "clinic_assist_scores",
            "clinic_assist_selfpay_leads",
        }.issubset(tables)
        assert {
            "idx_ca_pre_intakes_date_status",
            "idx_ca_pre_intakes_chart_identity",
            "idx_ca_scores_tier_score",
            "idx_ca_leads_status",
        }.issubset(indexes)
    finally:
        conn.close()


def test_post_and_get_pre_intake_flow(client) -> None:
    test_client, _ = client
    tw_id = _make_valid_tw_id("C12345678")
    payload = {
        "id_number": tw_id,
        "chart_no": "CH001",
        "visit_date": "2026-12-10",
        "patient_profile": {"name": "測試病患"},
        "clinic_history": {"visit_count": 5, "diagnoses": [{"code": "E11.9", "count": 3}]},
        "cloud_records": {"allergies": [{"substance": "Sulfa"}]},
    }

    # 1. Create (no Origin loopback -> 200)
    r1 = test_client.post("/api/clinic-assist/pre-intake", json=payload)
    assert r1.status_code == 200
    d1 = r1.get_json()
    assert d1["status"] == "ok"
    assert d1["is_update"] is False
    intake_id = d1["intake_id"]

    # 2. Idempotent update
    r2 = test_client.post("/api/clinic-assist/pre-intake", json=payload)
    assert r2.status_code == 200
    assert r2.get_json()["is_update"] is True

    # 3. GET list
    r_list = test_client.get("/api/clinic-assist/pre-intakes?visit_date=2026-12-10&limit=10")
    assert r_list.status_code == 200
    items = r_list.get_json()["items"]
    assert len(items) == 1
    assert items[0]["intake_id"] == intake_id

    # 4. GET list bad params -> 400
    assert test_client.get("/api/clinic-assist/pre-intakes?tier=invalid").status_code == 400
    assert test_client.get("/api/clinic-assist/pre-intakes?limit=999").status_code == 400

    # 5. GET single -> 200 / 400 / 404
    assert test_client.get(f"/api/clinic-assist/pre-intakes/{intake_id}").status_code == 200
    assert test_client.get("/api/clinic-assist/pre-intakes/BAD_ID").status_code == 400
    assert test_client.get("/api/clinic-assist/pre-intakes/CA-0000000000000000").status_code == 404


def test_post_validation_400_chunked_413_and_origin_403(client) -> None:
    test_client, _ = client

    # Bad checksum -> 400
    r_bad = test_client.post(
        "/api/clinic-assist/pre-intake",
        json={"id_number": "A123456780", "visit_date": "2026-12-10"},
    )
    assert r_bad.status_code == 400

    # Oversized > 1MB without Content-Length (simulating chunked) -> 413
    oversized = json.dumps({"chart_no": "C1", "pad": "x" * 1_050_000}).encode("utf-8")
    r_413 = test_client.post(
        "/api/clinic-assist/pre-intake",
        data=oversized,
        content_type="application/json",
    )
    assert r_413.status_code == 413

    # Cross-origin -> 403
    r_403 = test_client.post(
        "/api/clinic-assist/pre-intake",
        json={"chart_no": "C1"},
        headers={"Origin": "https://evil.example.com"},
    )
    assert r_403.status_code == 403


def test_static_frontend_strict_csp_compliance(client) -> None:
    test_client, _ = client
    resp = test_client.get("/clinic-assist")
    assert resp.status_code == 200

    elc_root = Path(__file__).resolve().parent.parent
    html = (elc_root / "static" / "clinic_assist.html").read_text(encoding="utf-8")
    js = (elc_root / "static" / "js" / "clinic_assist.js").read_text(encoding="utf-8")

    assert "<script>" not in html.lower()
    assert "<style>" not in html.lower()
    assert "onclick=" not in html.lower()
    assert "innerHTML" not in js
    assert "outerHTML" not in js
    assert "insertAdjacentHTML" not in js


def test_phase10_api_endpoints_smoke(client, monkeypatch) -> None:
    monkeypatch.setenv("CRMSCHEDULE_HMAC_SECRET", "test-hmac-secret")
    test_client, db_path = client
    # 1. rationality/audit
    r1 = test_client.post(
        "/api/clinic-assist/rationality/audit",
        json={"patient_key": "pk-smoke-1", "visit_date": "2026-12-15", "diagnoses": ["I10"]},
    )
    assert r1.status_code == 200
    audit_id = r1.get_json()["result"]["audit_id"]

    # 2. rationality/<audit_id>/decision (including idempotent repeat)
    r2 = test_client.post(
        f"/api/clinic-assist/rationality/{audit_id}/decision",
        json={"decision": "accepted"},
    )
    assert r2.status_code == 200
    r2_repeat = test_client.post(
        f"/api/clinic-assist/rationality/{audit_id}/decision",
        json={"decision": "overridden", "override_reason": "臨床必要"},
    )
    assert r2_repeat.status_code == 200

    # 3. handoffs/generate
    r3 = test_client.post(
        "/api/clinic-assist/handoffs/generate",
        json={"patient_key": "pk-smoke-1", "visit_date": "2026-12-15", "diagnoses": ["I10"]},
    )
    assert r3.status_code == 200
    handoff_id = r3.get_json()["handoff"]["handoff_id"]

    # 4. handoffs/patient/<patient_key>
    r4 = test_client.get("/api/clinic-assist/handoffs/patient/pk-smoke-1")
    assert r4.status_code == 200
    assert len(r4.get_json()["handoffs"]) >= 1

    # 5. handoffs/<handoff_id>/dispatch (Fail-Closed without crm_chart_no -> 400, with crm_chart_no -> 200)
    r5_fail = test_client.post(
        f"/api/clinic-assist/handoffs/{handoff_id}/dispatch",
        json={"action": "crm_preschedule", "patient_key": "pk-smoke-1"},
    )
    assert r5_fail.status_code == 400
    import sqlite3

    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            "INSERT INTO clinic_assist_selfpay_leads (lead_id, intake_id, patient_key, clinic_id, crm_chart_no, created_at, updated_at) "
            "VALUES ('lead-smoke-1', 'intake-smoke-1', 'pk-smoke-1', 'default', 'CRM-SMOKE-1', '2026-12-15T00:00:00Z', '2026-12-15T00:00:00Z')"
        )
        conn.commit()
    r5_ok = test_client.post(
        f"/api/clinic-assist/handoffs/{handoff_id}/dispatch",
        json={"action": "crm_preschedule", "patient_key": "pk-smoke-1", "crm_chart_no": "CRM-SMOKE-1"},
    )
    assert r5_ok.status_code == 200


def test_phase10_5_api_endpoints_and_idempotency(client, monkeypatch) -> None:
    """Phase 10.5: accept, selfpay/companion, selfpay/companion/feedback, and CRM re-dispatch idempotency."""
    monkeypatch.setenv("CRMSCHEDULE_HMAC_SECRET", "test-hmac-secret")
    test_client, db_path = client

    # Generate handoff
    r_gen = test_client.post(
        "/api/clinic-assist/handoffs/generate",
        json={"patient_key": "pk-105-1", "visit_date": "2026-12-15", "diagnoses": ["I10"]},
    )
    assert r_gen.status_code == 200
    handoff_id = r_gen.get_json()["handoff"]["handoff_id"]

    # 1. dispatch(action='accept')
    r_acc = test_client.post(
        f"/api/clinic-assist/handoffs/{handoff_id}/dispatch",
        json={"action": "accept", "accepted": True},
    )
    assert r_acc.status_code == 200
    assert r_acc.get_json()["event_domain"] == "handoff_accept"

    # 2. POST /api/clinic-assist/selfpay/companion (literature_non_formulary <= 2)
    r_comp = test_client.post(
        "/api/clinic-assist/selfpay/companion",
        json={
            "patient_key": "pk-105-1",
            "literature_suggestions": [
                {"name": "Lit A", "rationale": "r1"},
                {"name": "Lit B", "rationale": "r2"},
                {"name": "Lit C", "rationale": "r3"},
            ],
        },
    )
    assert r_comp.status_code == 200
    comp_data = r_comp.get_json()
    assert comp_data["ok"] is True
    assert isinstance(comp_data["clinic_catalog"], list)
    assert len(comp_data["literature_non_formulary"]) <= 2

    # 3. POST /api/clinic-assist/selfpay/companion/feedback
    r_fb = test_client.post(
        "/api/clinic-assist/selfpay/companion/feedback",
        json={
            "source_ref_id": "intake-105-1",
            "patient_key": "pk-105-1",
            "item_key": "SP-001",
            "accepted": True,
        },
    )
    assert r_fb.status_code == 200
    assert r_fb.get_json()["event_domain"] == "selfpay_clinical_feedback"

    # 4. Same handoff re-dispatch CRM idempotency (200, same outbox_id)
    import sqlite3

    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            "INSERT INTO clinic_assist_selfpay_leads (lead_id, intake_id, patient_key, clinic_id, crm_chart_no, created_at, updated_at) "
            "VALUES ('lead-105-1', 'intake-105-1', 'pk-105-1', 'default', 'CRM-105-1', '2026-12-15T00:00:00Z', '2026-12-15T00:00:00Z')"
        )
        conn.commit()
    r_crm_1 = test_client.post(
        f"/api/clinic-assist/handoffs/{handoff_id}/dispatch",
        json={"action": "crm_preschedule", "patient_key": "pk-105-1"},
    )
    r_crm_2 = test_client.post(
        f"/api/clinic-assist/handoffs/{handoff_id}/dispatch",
        json={"action": "crm_preschedule", "patient_key": "pk-105-1"},
    )
    assert r_crm_1.status_code == 200
    assert r_crm_2.status_code == 200
    assert r_crm_1.get_json()["outbox_id"] == r_crm_2.get_json()["outbox_id"]
