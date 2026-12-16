"""Phase 40 tests: Clinical Decision Brain Tab 5 integration and legacy /clinic-assist removal."""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture()
def client(make_api_app, tmp_path):
    app = make_api_app(tmp_path)
    return app.test_client()


def test_legacy_clinic_assist_routes_return_404(client) -> None:
    """舊版 /clinic-assist 頁面與非 Phase 10 路由應全數回傳 404。"""
    assert client.get("/clinic-assist").status_code == 404
    assert client.get("/api/clinic-assist/pre-intakes").status_code == 404
    assert client.post("/api/clinic-assist/pre-intake", json={}).status_code == 404
    assert client.post("/api/clinic-assist/consult/advise", json={}).status_code == 404
    assert client.post("/api/clinic-assist/selfpay/analyze", json={}).status_code == 404
    assert client.get("/api/clinic-assist/sync/outbox").status_code == 404
    assert client.get("/api/clinic-assist/catalog/selfpay").status_code == 404
    assert client.get("/api/clinic-assist/nhi6/health").status_code == 404


def test_index_contains_tab5_and_csp_safe_assets(client) -> None:
    """GET / 應包含 #tabMode5、#workflow5View、clinical_brain.js 且無 inline handler 或 innerHTML。"""
    resp = client.get("/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'id="tabMode5"' in html
    assert 'id="workflow5View"' in html
    assert "/static/js/clinical_brain.js" in html
    assert "onclick=" not in html.lower()
    assert "onchange=" not in html.lower()

    js_path = Path(__file__).resolve().parents[1] / "static" / "js" / "clinical_brain.js"
    js_text = js_path.read_text(encoding="utf-8")
    assert ".innerHTML" not in js_text

    wb_path = Path(__file__).resolve().parents[1] / "static" / "js" / "workbench.js"
    wb_text = wb_path.read_text(encoding="utf-8")
    assert "currentCase" not in wb_text
    assert "lastSelectedClinicalContext" in wb_text
    assert "syncClinicalBrainContext" in wb_text


def test_phase10_six_routes_end_to_end(client) -> None:
    """Phase 10 核心 6 支路由（含歷史查詢與回饋）應可正常運作。"""
    patient_key = "PT-TEST-PHASE40-001"
    visit_date = "2026-12-16"

    # 1. rationality/audit
    r_audit = client.post(
        "/api/clinic-assist/rationality/audit",
        json={
            "patient_key": patient_key,
            "visit_date": visit_date,
            "soap": {"s": "喉嚨痛兩天", "o": "咽喉紅腫", "a": "急性咽炎", "p": "門診藥物治療"},
            "diagnoses": ["J02.9"],
            "proposed_orders": [{"nhi_code": "AC12345678", "name": "Amoxicillin"}],
        },
    )
    assert r_audit.status_code == 200
    audit_payload = r_audit.get_json()
    assert audit_payload["status"] == "ok"
    audit_id = audit_payload["result"]["audit_id"]
    assert audit_id

    # 2. rationality/<audit_id>/decision
    r_dec = client.post(
        f"/api/clinic-assist/rationality/{audit_id}/decision",
        json={"decision": "accepted"},
    )
    assert r_dec.status_code == 200
    assert r_dec.get_json()["status"] == "ok"

    # 3. handoffs/generate
    r_gen = client.post(
        "/api/clinic-assist/handoffs/generate",
        json={
            "patient_key": patient_key,
            "visit_date": visit_date,
            "soap": {"s": "喉嚨痛兩天", "o": "咽喉紅腫", "a": "急性咽炎", "p": "門診藥物治療"},
            "diagnoses": ["J02.9"],
            "proposed_orders": [{"nhi_code": "AC12345678", "name": "Amoxicillin"}],
        },
    )
    assert r_gen.status_code == 200
    handoff_data = r_gen.get_json()
    assert handoff_data["status"] == "ok"
    handoff_id = handoff_data["handoff"]["handoff_id"]
    assert handoff_id

    # 4. handoffs/patient/<patient_key>
    r_hist = client.get(f"/api/clinic-assist/handoffs/patient/{patient_key}")
    assert r_hist.status_code == 200
    assert len(r_hist.get_json()["handoffs"]) >= 1

    # 5. handoffs/<handoff_id>/dispatch
    r_disp = client.post(
        f"/api/clinic-assist/handoffs/{handoff_id}/dispatch",
        json={"action": "his_writeback", "dry_run": True},
    )
    assert r_disp.status_code == 200
    assert r_disp.get_json()["status"] == "ok"

    # 6. selfpay/companion & feedback
    r_comp = client.post(
        "/api/clinic-assist/selfpay/companion",
        json={"rationality_audit": audit_payload["result"], "handoff": handoff_data["handoff"]},
    )
    assert r_comp.status_code == 200
    comp_data = r_comp.get_json()
    assert comp_data["ok"] is True
    assert len(comp_data["literature_non_formulary"]) <= 2

    r_fb = client.post(
        "/api/clinic-assist/selfpay/companion/feedback",
        json={
            "source_ref_id": audit_id,
            "item_key": "test-selfpay-item",
            "patient_key": patient_key,
            "accepted": True,
        },
    )
    assert r_fb.status_code == 200
    assert r_fb.get_json()["ok"] is True
