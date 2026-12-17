"""Phase 41 單元與 API 測試（獨立於 ClinicAssist 兄弟 repo，任何環境皆可執行）。"""

from __future__ import annotations

import sys
import types
from typing import Any, Dict

import pytest

from config import settings
from elc_audit_engine.api.context import case_store
from elc_audit_engine.cycles.decision_bundle import (
    extract_care_plan_from_plan,
    load_cycle_decision_bundle,
    merge_cycle_extras,
    run_cycle_decision_brain,
)
from elc_audit_engine.cycles.drafts import submit_cycle_draft
from elc_audit_engine.cycles.store import create_cycle, get_cycle
from elc_audit_engine.live_events import (
    LiveEventBus,
    TooManySubscribersError,
    get_live_event_bus,
)


@pytest.fixture(autouse=True)
def _reset_bus(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    monkeypatch.setenv("DATA_DIR", str(data_dir))
    monkeypatch.setattr(settings, "DATA_DIR", data_dir)
    bus = get_live_event_bus()
    bus.reset()
    yield
    bus.reset()


def _create_ready_cycle(store, *, machine_id: str = "M-01", room_id: str = "R-1"):
    cycle, _ = create_cycle(
        store,
        machine_id=machine_id,
        room_id=room_id,
        command_id="cmd-1",
    )
    cycle_id = cycle["cycle_id"]
    with store._connect() as conn:
        conn.execute(
            "UPDATE recording_cycles SET upload_complete = 1, state = 'AWAITING_DRAFT' WHERE cycle_id = ?",
            (cycle_id,),
        )
        conn.commit()
    payload = {
        "session_id": f"auto_{cycle_id[:16]}",
        "soap": {
            "s": "患者主訴右側膝蓋疼痛已持續三天，上下樓梯時疼痛加劇，無明顯外傷史。",
            "o": "理學檢查顯示右膝關節局部輕微腫脹與壓痛，活動度略受限，無發燒或紅斑。",
            "a": "M17.11 右膝原發性退化性關節炎，目前無急性感染徵象。",
            "p": "1. 衛教減重與避免爬樓梯\n2. 一週後回診追蹤；若紅腫加劇提前就醫",
        },
        "transcript": "醫師您好，我右膝蓋痛三天了...",
        "extras": {
            "summary_zh": "右膝疼痛三天，建議追蹤",
            "asr_model": "sherpa-sensevoice-int8",
            "suggestions": {"icd10": ["M17.11"]},
        },
    }
    updated_cycle, draft_id, _ = submit_cycle_draft(
        store,
        cycle_id=cycle_id,
        payload=payload,
        actor="auto_pipeline",
    )
    draft = store.get_soap_draft(draft_id)
    return updated_cycle, draft


# ---------------------------------------------------------------------------
# 1. Zero-PHI SSE Event Bus & /api/live/events 測試
# ---------------------------------------------------------------------------


def test_live_event_bus_zero_phi_whitelist_and_machine_filter():
    bus = LiveEventBus(max_subscribers=4)
    with bus.subscribe(machine_id="M-01") as q1, bus.subscribe(machine_id="M-02") as q2:
        evt = bus.publish(
            "soap_ready",
            {
                "cycle_id": "CYC-1",
                "draft_id": "DRF-1",
                "machine_id": "M-01",
                "state": "AWAITING_CONFIRM",
                # PHI 欄位必須被強制剝除
                "patient_name": "王小明",
                "id_card": "A123456789",
                "soap": {"s": "秘密病歷"},
                "transcript": "秘密逐字稿",
            },
            machine_id="M-01",
        )
        assert evt["event_type"] == "soap_ready"
        assert evt["cycle_id"] == "CYC-1"
        for forbidden in ("patient_name", "id_card", "soap", "transcript"):
            assert forbidden not in evt

        got = q1.get_nowait()
        assert got["cycle_id"] == "CYC-1"
        assert q2.empty()


def test_live_event_bus_max_subscribers_and_finally_release():
    bus = LiveEventBus(max_subscribers=2)
    ctx1 = bus.subscribe()
    ctx2 = bus.subscribe()
    ctx1.__enter__()
    ctx2.__enter__()
    try:
        with pytest.raises(TooManySubscribersError):
            with bus.subscribe():
                pass
    finally:
        ctx2.__exit__(None, None, None)
        ctx1.__exit__(None, None, None)

    assert bus.subscriber_count() == 0
    with bus.subscribe() as q:
        bus.publish("brain_ready", {"cycle_id": "CYC-2", "brain_status": "ready"})
        assert q.get_nowait()["cycle_id"] == "CYC-2"


def test_sse_endpoint_once_and_503(make_api_app):
    app = make_api_app()
    client = app.test_client()

    resp = client.get("/api/live/events?once=1&machine_id=M-01&mode=his_overlay")
    assert resp.status_code == 200
    assert resp.mimetype == "text/event-stream"
    body = resp.get_data(as_text=True)
    assert "event: connected" in body
    assert "retry: 3000" in body
    assert get_live_event_bus().subscriber_count() == 0

    # 模擬滿載回 503
    bus = get_live_event_bus()
    held = []
    for _ in range(bus.max_subscribers):
        c = bus.subscribe()
        c.__enter__()
        held.append(c)
    try:
        resp_busy = client.get("/api/live/events?once=1")
        assert resp_busy.status_code == 503
        assert resp_busy.headers.get("Retry-After") == "5"
    finally:
        for c in held:
            c.__exit__(None, None, None)


# ---------------------------------------------------------------------------
# 2. Track 4→5 自動串接、缺失降級與故障隔離測試
# ---------------------------------------------------------------------------


def test_extract_care_plan_from_plan():
    items = extract_care_plan_from_plan(
        "1. 衛教減重\n- 避免爬樓梯；一週後回診\n• 若紅腫加劇提前就醫"
    )
    assert items == ["衛教減重", "避免爬樓梯", "一週後回診", "若紅腫加劇提前就醫"]


@pytest.mark.parametrize("bad_pk", [None, "", "case_auto_12345"])
def test_run_cycle_decision_brain_missing_patient_key_degrades(make_api_app, bad_pk):
    app = make_api_app()
    with app.app_context():
        store = case_store()
    cycle, draft = _create_ready_cycle(store)

    bundle = run_cycle_decision_brain(
        store,
        cycle["cycle_id"],
        soap=draft.soap,
        icd10_codes=["M17.11"],
        patient_key=bad_pk,
    )
    assert bundle["brain_status"] == "degraded"
    assert bundle["error_code"] == "PATIENT_KEY_MISSING"
    assert len(bundle["extracted_care_plan"]) >= 2
    assert bundle["rationality"] is None


def test_run_cycle_decision_brain_success_and_fault_isolation(make_api_app, monkeypatch):
    app = make_api_app()
    with app.app_context():
        store = case_store()
    cycle, draft = _create_ready_cycle(store)

    def _ok_runner(**kwargs) -> Dict[str, Any]:
        return {
            "rationality": {"overall_light": "GREEN", "items": []},
            "handoff": {"summary": "一週後回診追蹤"},
            "selfpay": {"recommendations": [{"code": "SP01"}]},
        }

    bundle = run_cycle_decision_brain(
        store,
        cycle["cycle_id"],
        soap=draft.soap,
        icd10_codes=["M17.11"],
        patient_key="PK-999",
        engine_runner=_ok_runner,
    )
    assert bundle["brain_status"] == "ready"
    assert bundle["error_code"] is None
    assert bundle["rationality"]["overall_light"] == "GREEN"

    # 模擬三引擎拋例外 → 降級為 BRAIN_ENGINE_ERROR，絕不偽造 GREEN，且不影響草稿
    def _boom_runner(**kwargs):
        raise RuntimeError("engine crashed")

    degraded = run_cycle_decision_brain(
        store,
        cycle["cycle_id"],
        soap=draft.soap,
        icd10_codes=["M17.11"],
        patient_key="PK-999",
        engine_runner=_boom_runner,
    )
    assert degraded["brain_status"] == "degraded"
    assert degraded["error_code"] == "BRAIN_ENGINE_ERROR"
    assert degraded["rationality"] is None
    assert store.get_soap_draft(draft.draft_id) is not None

    # 模擬 ClinicAssist ImportError → CLINIC_ASSIST_UNAVAILABLE
    monkeypatch.setitem(sys.modules, "clinic_assist", None)
    monkeypatch.setitem(sys.modules, "clinic_assist.clinical", None)
    monkeypatch.setitem(sys.modules, "clinic_assist.clinical.snapshot", None)
    monkeypatch.setitem(sys.modules, "src.clinic_assist", None)
    monkeypatch.setitem(sys.modules, "src.clinic_assist.clinical_snapshot", None)
    unavailable = run_cycle_decision_brain(
        store,
        cycle["cycle_id"],
        soap=draft.soap,
        icd10_codes=["M17.11"],
        patient_key="PK-999",
    )
    assert unavailable["brain_status"] == "degraded"
    assert unavailable["error_code"] == "CLINIC_ASSIST_UNAVAILABLE"


def test_merge_cycle_extras_preserves_existing_keys(make_api_app):
    app = make_api_app()
    with app.app_context():
        store = case_store()
    cycle, _draft = _create_ready_cycle(store)
    cid = cycle["cycle_id"]

    merged = merge_cycle_extras(store, cid, {"patient_key": "PK-100", "custom": 1})
    assert merged["summary_zh"] == "右膝疼痛三天，建議追蹤"
    assert merged["asr_model"] == "sherpa-sensevoice-int8"
    assert merged["suggestions"] == {"icd10": ["M17.11"]}
    assert merged["patient_key"] == "PK-100"

    loaded = load_cycle_decision_bundle(store, cid)
    assert loaded is not None
    assert loaded["brain_status"] == "pending"


# ---------------------------------------------------------------------------
# 3. 統一 Decision Bundle & Action API 測試
# ---------------------------------------------------------------------------


def test_live_encounter_api_actions_and_guards(make_api_app, monkeypatch):
    app = make_api_app()
    with app.app_context():
        store = case_store()
    client = app.test_client()

    # 不存在 cycle_id 回 404
    assert client.get("/api/live/encounter/nonexistent/decision-bundle").status_code == 404
    assert (
        client.post(
            "/api/live/encounter/nonexistent/action",
            json={"action": "commit_toolbox_record"},
        ).status_code
        == 404
    )

    cycle, draft = _create_ready_cycle(store)
    cid = cycle["cycle_id"]

    # write_his_soap: 缺 reviewer_id 或 system_reviewer 一律 400
    r_no_rev = client.post(
        f"/api/live/encounter/{cid}/action",
        json={
            "action": "write_his_soap",
            "presented_content_hash": draft.content_hash,
        },
    )
    assert r_no_rev.status_code == 400

    r_sys_rev = client.post(
        f"/api/live/encounter/{cid}/action",
        json={
            "action": "write_his_soap",
            "reviewer_id": "system_reviewer",
            "presented_content_hash": draft.content_hash,
        },
    )
    assert r_sys_rev.status_code == 400

    # content_hash 不符回 409
    r_conflict = client.post(
        f"/api/live/encounter/{cid}/action",
        json={
            "action": "write_his_soap",
            "reviewer_id": "dr_lin",
            "presented_content_hash": "wrong_hash_000",
        },
    )
    assert r_conflict.status_code == 409

    # 合法 write_his_soap 經 confirm_cycle 入列
    r_ok = client.post(
        f"/api/live/encounter/{cid}/action",
        json={
            "action": "write_his_soap",
            "reviewer_id": "dr_lin",
            "presented_content_hash": draft.content_hash,
            "soap": {
                "s": "Patient presents with right knee pain for three days, aggravated when climbing stairs, no recent trauma or fever.",
                "o": "Physical examination shows mild swelling and tenderness over the right knee joint with slightly limited range of motion.",
                "a": "M17.11 Unilateral primary osteoarthritis, right knee, stable without acute infection.",
                "p": "1. Weight reduction and avoid stair climbing\n2. Follow up in one week; return earlier if redness or swelling worsens.",
            },
        },
    )
    assert r_ok.status_code == 200, r_ok.get_json()
    assert r_ok.get_json()["action"] == "write_his_soap"
    assert get_cycle(store, cid)["state"] == "CONFIRMED"

    # commit_toolbox_record
    r_tb = client.post(
        f"/api/live/encounter/{cid}/action",
        json={"action": "commit_toolbox_record", "actor": "dr_lin"},
    )
    assert r_tb.status_code == 200
    assert r_tb.get_json()["toolbox_committed"] is True

    # handoff_crm_preschedule 缺 crm_chart_no 回 400
    r_crm = client.post(
        f"/api/live/encounter/{cid}/action",
        json={"action": "handoff_crm_preschedule"},
    )
    assert r_crm.status_code == 400

    # mock src.clinic_assist.handoff_engine 驗證合法 handoff_crm_preschedule
    fake_cfg_mod = types.ModuleType("src.clinic_assist.clinic_config")
    fake_cfg_mod.get_default_clinic_id = lambda: "default-clinic"
    fake_sync_mod = types.ModuleType("src.clinic_assist.sync_repo")
    fake_sync_mod.OutboxConflictError = type("OutboxConflictError", (ValueError,), {})
    fake_handoff_mod = types.ModuleType("src.clinic_assist.handoff_engine")
    fake_handoff_mod.record_handoff_acceptance = lambda **kw: {"accepted": True}
    fake_handoff_mod.dispatch_handoff_to_crm_outbox = lambda **kw: {"dispatched": True}
    monkeypatch.setitem(sys.modules, "src.clinic_assist.clinic_config", fake_cfg_mod)
    monkeypatch.setitem(sys.modules, "src.clinic_assist.sync_repo", fake_sync_mod)
    monkeypatch.setitem(sys.modules, "src.clinic_assist.handoff_engine", fake_handoff_mod)
    r_crm_ok = client.post(
        f"/api/live/encounter/{cid}/action",
        json={
            "action": "handoff_crm_preschedule",
            "handoff_id": "HF-1001",
            "patient_key": "PK-1001",
            "crm_chart_no": "C-1001",
        },
    )
    assert r_crm_ok.status_code == 200
    assert r_crm_ok.get_json()["result"]["dispatched"] is True


def test_load_cycle_decision_bundle_reads_persisted_extras_json(tmp_path):
    """回歸測試：load_cycle_decision_bundle 必須透過 read_cycle_extras 讀回 extras_json 中的 decision_bundle。"""
    from elc_audit_engine.case_store import CaseStore

    store = CaseStore(str(tmp_path / "cases_bundle_readback.sqlite3"))
    cyc, _ = create_cycle(store, command_id="cmd-rb-1", machine_id="M-RB")
    cid = cyc["cycle_id"]

    def fake_runner(**kwargs):
        return {
            "rationality": {"overall_light": "GREEN", "rule_findings": []},
            "handoff": {"handoff_id": "HO-RB-1", "future_plan": ["2週後回診"]},
            "selfpay": {"catalog_recommendations": []},
        }

    run_cycle_decision_brain(
        store,
        cid,
        soap={"s": "膝痛", "o": "輕度腫脹", "a": "退化性關節炎", "p": "2週後回診追蹤"},
        icd10_codes=["M17.11"],
        patient_key="PK-RB-01",
        visit_date="2026-12-17",
        engine_runner=fake_runner,
    )

    loaded = load_cycle_decision_bundle(store, cid)
    assert loaded is not None
    assert loaded["brain_status"] == "ready"
    assert loaded["rationality"]["overall_light"] == "GREEN"
    assert loaded["handoff"]["handoff_id"] == "HO-RB-1"

