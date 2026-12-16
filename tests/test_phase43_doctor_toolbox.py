"""Phase 43: Doctor Toolbox 工作台、階段演進引擎與 ClinicAssist 真實對接測試。"""

from __future__ import annotations

import inspect
import json
import re
from pathlib import Path

import pytest

from config import settings as config_settings
from elc_audit_engine.cycles import store as cycles_store
from elc_audit_engine.cycles.decision_bundle import (
    _ensure_clinic_assist_on_path,
    merge_cycle_extras,
)
from elc_audit_engine.cycles.store import create_cycle
from elc_audit_engine.live_events import get_live_event_bus
from elc_audit_engine.toolbox_mode import (
    STAGE_TOOLBOX_B1,
    STAGE_TOOLBOX_B2,
    load_toolbox_profile,
    save_toolbox_profile,
)


@pytest.fixture(autouse=True)
def _isolate_phase43_env(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    facility_path = tmp_path / "config" / "facility.json"
    facility_path.parent.mkdir(parents=True, exist_ok=True)
    facility_path.write_text(
        json.dumps({"code": "C001", "name": "測試診所", "rooms": ["R1"]}, ensure_ascii=False),
        encoding="utf-8",
    )

    monkeypatch.setattr(config_settings, "DATA_DIR", data_dir)
    monkeypatch.setattr(config_settings, "FACILITY_CONFIG_PATH", facility_path)
    monkeypatch.setattr(cycles_store, "DATA_DIR", data_dir, raising=False)
    monkeypatch.delenv("ELC_TOOLBOX_STAGE", raising=False)
    monkeypatch.delenv("ELC_TOOLBOX_NHI_ENABLED", raising=False)


def test_toolbox_mode_preserves_facility_and_rejects_corrupt_json(tmp_path):
    profile = load_toolbox_profile()
    assert profile["stage"] == STAGE_TOOLBOX_B1
    assert profile["nhi_enabled"] is False
    assert profile["allowed_record_scopes"] == ["selfpay"]

    updated = save_toolbox_profile(STAGE_TOOLBOX_B2)
    assert updated["stage"] == STAGE_TOOLBOX_B2
    assert updated["nhi_enabled"] is True
    assert updated["allowed_record_scopes"] == ["selfpay", "nhi", "parallel"]

    saved_raw = json.loads(Path(config_settings.FACILITY_CONFIG_PATH).read_text(encoding="utf-8"))
    assert saved_raw["code"] == "C001"
    assert saved_raw["name"] == "測試診所"
    assert saved_raw["rooms"] == ["R1"]

    corrupt_path = tmp_path / "corrupt_facility.json"
    corrupt_path.write_text("{broken json", encoding="utf-8")
    with pytest.raises(ValueError, match="損毀"):
        save_toolbox_profile(STAGE_TOOLBOX_B1, facility_path=corrupt_path)


def test_toolbox_profile_api_and_commit_stage_gate(make_api_app):
    app = make_api_app()
    client = app.test_client()

    r_get = client.get("/api/toolbox/profile")
    assert r_get.status_code == 200
    assert r_get.get_json()["profile"]["stage"] == STAGE_TOOLBOX_B1

    with app.app_context():
        from elc_audit_engine.api.context import case_store

        store = case_store()
        cycle, _ = create_cycle(store, machine_id="M-TB", room_id="R1", command_id="cmd-tb-1")
        cid = cycle["cycle_id"]

    # B1 拒絕 nhi / parallel
    for scope in ("nhi", "parallel"):
        r_bad = client.post(
            f"/api/live/encounter/{cid}/action",
            json={"action": "commit_toolbox_record", "record_scope": scope},
        )
        assert r_bad.status_code == 400

    # B1 放行 selfpay 並推播 toolbox_committed SSE
    bus = get_live_event_bus()
    with bus.subscribe(machine_id="M-TB") as q:
        r_ok = client.post(
            f"/api/live/encounter/{cid}/action",
            json={"action": "commit_toolbox_record", "record_scope": "selfpay", "actor": "doc1"},
        )
        assert r_ok.status_code == 200
        assert r_ok.get_json()["record_scope"] == "selfpay"
        ev = q.get(timeout=1.0)
        assert ev["event_type"] == "toolbox_committed"
        assert ev["record_scope"] == "selfpay"
        assert ev["toolbox_stage"] == STAGE_TOOLBOX_B1

    # 切換至 B2 後放行 parallel
    r_put = client.put("/api/toolbox/profile", json={"stage": STAGE_TOOLBOX_B2})
    assert r_put.status_code == 200
    assert r_put.get_json()["profile"]["nhi_enabled"] is True

    r_parallel = client.post(
        f"/api/live/encounter/{cid}/action",
        json={"action": "commit_toolbox_record", "record_scope": "parallel"},
    )
    assert r_parallel.status_code == 200
    assert r_parallel.get_json()["record_scope"] == "parallel"


def test_live_encounters_zero_phi_and_selfpay_requires_patient_key(make_api_app):
    app = make_api_app()
    client = app.test_client()

    with app.app_context():
        from elc_audit_engine.api.context import case_store

        store = case_store()
        cycle, _ = create_cycle(store, machine_id="M-PHI", room_id="R2", command_id="cmd-phi-1")
        cid = cycle["cycle_id"]
        merge_cycle_extras(
            store,
            cid,
            {
                "decision_bundle": {
                    "brain_status": "ready",
                    "soap": {"S": "機密主訴病歷內容"},
                }
            },
        )

    r_list = client.get("/api/live/encounters?limit=10")
    assert r_list.status_code == 200
    encounters = r_list.get_json()["encounters"]
    assert len(encounters) >= 1
    serialized = json.dumps(encounters, ensure_ascii=False)
    assert "patient_key" not in serialized
    assert "機密主訴病歷內容" not in serialized

    # selfpay_feedback 缺 patient_key 必回 400（不以 source_ref_id 替代）
    r_sp = client.post(
        f"/api/live/encounter/{cid}/action",
        json={"action": "selfpay_feedback", "item_key": "PRP-01", "source_ref_id": cid},
    )
    assert r_sp.status_code == 400


def test_real_create_app_clinic_assist_import_and_signatures(make_api_app):
    _ = make_api_app()
    ca_root = _ensure_clinic_assist_on_path()
    if ca_root is None:
        pytest.skip("本機無 /home/hsu/Desktop/ClinicAssist")

    from src.clinic_assist.handoff_engine import (
        dispatch_handoff_to_crm_outbox,
        record_handoff_acceptance,
    )
    from src.clinic_assist.rationality_auditor import record_rationality_decision
    from src.clinic_assist.selfpay_analyzer import record_selfpay_clinical_feedback

    for fn in (
        record_rationality_decision,
        record_handoff_acceptance,
        dispatch_handoff_to_crm_outbox,
        record_selfpay_clinical_feedback,
    ):
        sig = inspect.signature(fn)
        assert any(
            p.kind == inspect.Parameter.KEYWORD_ONLY for p in sig.parameters.values()
        ), f"{fn.__name__} 應為 keyword-only 簽章"


def test_toolbox_page_csp_and_static_hygiene(make_api_app):
    app = make_api_app()
    client = app.test_client()

    r_page = client.get("/toolbox")
    assert r_page.status_code == 200
    html = r_page.get_data(as_text=True)
    assert "Doctor Toolbox" in html

    # 靜態掃描：零 inline script/style/handler、零 setAttribute("style") / style.cssText / innerHTML
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html, re.IGNORECASE)
    assert not re.search(r"<style\b", html, re.IGNORECASE)
    assert not re.search(r"(?<!-)\bon[a-z]+\s*=", html, re.IGNORECASE)
    assert not re.search(r"\bstyle\s*=", html, re.IGNORECASE)

    repo_root = Path(__file__).resolve().parent.parent
    js_text = (repo_root / "static" / "js" / "toolbox.js").read_text(encoding="utf-8")
    assert "setAttribute(\"style\"" not in js_text
    assert "setAttribute('style'" not in js_text
    assert "style.cssText" not in js_text
    assert "innerHTML" not in js_text
    assert "beforeunload" in js_text

    index_html = (repo_root / "static" / "index.html").read_text(encoding="utf-8")
    assert 'id="toolboxMenuLink"' in index_html
    assert 'href="/toolbox"' in index_html
