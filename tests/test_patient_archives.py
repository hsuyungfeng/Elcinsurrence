"""Tests for patient clinical archives (JSON + MD dual-file, versioning, nightly consolidation, API, Windows overlay)."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from elc_audit_engine.patient_archives import (
    PatientArchiveStore,
    consolidate_date,
    sanitize_patient_key,
    synthesize_with_local_llm,
)


def _sample_inputs(doctor_id: str = "DR_A", light: str = "YELLOW"):
    return dict(
        patient_key="P_SYNTH_001",
        visit_date="2026-12-18",
        clinic_id="clinic_main",
        crm_chart_no="CRM001",
        doctor_id=doctor_id,
        soap={"s": "右膝疼痛兩週", "o": "輕度腫脹", "a": "退化性關節炎", "p": "兩週後追蹤；避免負重"},
        icd10_codes=["M17.11"],
        proposed_orders=[{"code": "AC12345", "name": "消炎止痛藥"}],
        extracted_care_plan=["兩週後追蹤", "避免負重"],
        rationality={
            "audit_id": f"AUD_{doctor_id}",
            "overall_light": light,
            "findings": [
                {
                    "severity": light,
                    "code": "R01",
                    "title": "未記載疼痛評分",
                    "message": "建議補充 VAS 分數",
                    "suggestion": "記錄 VAS 0-10",
                }
            ],
        },
        handoff={
            "handoff_id": f"HO_{doctor_id}",
            "summary": f"{doctor_id} 看診完成，先保守治療",
            "medication_changes": ["新增 NSAID 7 天"],
            "future_plan": ["2 週後複診評估腫脹"],
            "next_visit_checklist": ["複查關節活動度"],
            "red_flags": ["膝蓋紅腫發熱立即回診"],
        },
        selfpay={
            "clinic_catalog": [
                {"item_key": "SP_PRP", "name": "自體血小板注射 (PRP)", "rationale": "加速軟骨與組織修復"}
            ],
            "literature_non_formulary": [
                {"item_key": "UC2", "name": "非變性二型膠原蛋白", "rationale": "輔助關節保養"}
            ],
        },
    )


def test_dual_file_save_and_multi_version_single_daily_file(tmp_path):
    store = PatientArchiveStore(tmp_path)

    r1 = store.save_version(**_sample_inputs(doctor_id="DR_A", light="YELLOW"))
    assert r1["version"] == 1
    assert r1["version_count"] == 1
    assert (tmp_path / "P_SYNTH_001" / "2026-12-18.json").is_file()
    assert (tmp_path / "P_SYNTH_001" / "2026-12-18.md").is_file()

    # 第二位醫師看診，同日產生 v2（紅燈＋覆寫理由＋自費採納）
    v2_in = _sample_inputs(doctor_id="DR_B", light="RED")
    v2_in["icd10_codes"] = ["M17.11", "I10"]
    v2_in["physician_decisions"] = [
        {"audit_id": "AUD_DR_B", "decision": "overridden", "override_reason": "病患無腸胃潰瘍史", "doctor_id": "DR_B"}
    ]
    v2_in["selfpay_feedback"] = [{"item_key": "SP_PRP", "accepted": True, "source_ref_id": "SRC1"}]
    r2 = store.save_version(**v2_in)

    assert r2["version"] == 2
    assert r2["version_count"] == 2

    # 每天每位病人最多只有 1 份當日正式 JSON 與 1 份 MD
    patient_dir = tmp_path / "P_SYNTH_001"
    daily_jsons = [p.name for p in patient_dir.glob("*.json") if p.name != "index.json"]
    daily_mds = [p.name for p in patient_dir.glob("*.md")]
    assert daily_jsons == ["2026-12-18.json"]
    assert daily_mds == ["2026-12-18.md"]

    # 原始版本保留 2 版
    versions = store.list_daily_versions("P_SYNTH_001", "2026-12-18")
    assert len(versions) == 2

    # 當日綜合檔應採最高燈號 RED、合併診斷碼、保留醫師覆寫與自費回饋
    daily = store.get_daily_archive("P_SYNTH_001", "2026-12-18", fmt="json")
    assert daily["current_treatment_advice"]["overall_light"] == "RED"
    assert set(daily["clinical_context"]["icd10_codes"]) == {"M17.11", "I10"}
    assert daily["analytics"]["doctor_count"] == 2
    assert daily["analytics"]["override_count"] == 1
    assert daily["analytics"]["selfpay_accepted_count"] == 1

    md_text = store.get_daily_archive("P_SYNTH_001", "2026-12-18", fmt="md")
    assert "## 1. 🩺 目前處置建議" in md_text
    assert "## 2. 📋 病人後續治療計畫交班本" in md_text
    assert "## 3. 💊 自費與健保互補建議" in md_text
    assert "病患無腸胃潰瘍史" in md_text


def test_nightly_consolidation_with_llm_and_rule_fallback(tmp_path):
    store = PatientArchiveStore(tmp_path)
    store.save_version(**_sample_inputs(doctor_id="DR_A", light="GREEN"))
    store.save_version(**_sample_inputs(doctor_id="DR_B", light="YELLOW"))

    def fake_llm(merged, versions):
        return {
            "mode": "llm",
            "model": "qwen-local",
            "summary": "- 全日綜合：退化性關節炎保守治療，兩週後追蹤並討論 PRP 互補。",
            "synthesized_at": "2026-12-18T01:30:00+08:00",
        }

    report = consolidate_date(store, "2026-12-18", use_llm=True, llm_fn=fake_llm)
    assert report["processed_count"] == 1
    assert report["processed"][0]["synthesis_mode"] == "llm"

    daily = store.get_daily_archive("P_SYNTH_001", "2026-12-18", fmt="json")
    assert daily["meta"]["consolidation_state"] == "nightly_finalized"
    assert daily["nightly_synthesis"]["mode"] == "llm"
    md = store.get_daily_archive("P_SYNTH_001", "2026-12-18", fmt="md")
    assert "全日全人整合摘要（本地 LLM 歸納）" in md

    # 本地 LLM 無法連線時自動降級純規則摘要，不應拋錯
    fallback = synthesize_with_local_llm(daily, store.list_daily_versions("P_SYNTH_001", "2026-12-18"), base_url="http://127.0.0.1:1/unreachable", timeout=0.5)
    assert fallback["mode"] == "rule_fallback"
    assert "本日共彙整" in fallback["summary"]


def test_zero_phi_and_path_traversal_guard():
    for bad in ("", "   ", "case_auto_123", "../etc/passwd", "P001/../../x", "a\\b"):
        with pytest.raises(ValueError):
            sanitize_patient_key(bad)


def test_patient_archives_rest_api_for_toolbox_and_stats(monkeypatch, tmp_path):
    monkeypatch.setenv("ELC_PATIENT_ARCHIVE_DIR", str(tmp_path))
    from elc_audit_engine.api.app import create_app

    app = create_app()
    app.config["TESTING"] = True
    client = app.test_client()

    payload = _sample_inputs(doctor_id="DR_API", light="GREEN")
    resp = client.post("/api/patient-archives/save", json=payload)
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["version"] == 1

    # Doctor Toolbox / CRM 讀取時間軸
    r_idx = client.get("/api/patient-archives/P_SYNTH_001")
    assert r_idx.status_code == 200
    assert r_idx.get_json()["archive_index"]["total_visit_days"] == 1

    # 讀取當日 JSON 與 MD
    r_json = client.get("/api/patient-archives/P_SYNTH_001/2026-12-18?format=json")
    assert r_json.status_code == 200
    assert r_json.get_json()["archive"]["meta"]["patient_key"] == "P_SYNTH_001"

    r_md = client.get("/api/patient-archives/P_SYNTH_001/2026-12-18?format=md")
    assert r_md.status_code == 200
    assert "text/markdown" in r_md.content_type
    assert "病患臨床分析歸檔" in r_md.get_data(as_text=True)

    # 查詢原始版本與統計
    r_ver = client.get("/api/patient-archives/P_SYNTH_001/2026-12-18/versions")
    assert r_ver.status_code == 200
    assert r_ver.get_json()["version_count"] == 1

    r_stats = client.get("/api/patient-archives/stats?date_from=2026-12-01&date_to=2026-12-31")
    assert r_stats.status_code == 200, r_stats.get_data(as_text=True)
    assert r_stats.get_json()["stats"]["visit_day_count"] == 1

    # 手動觸發整併（不連外部 LLM）
    r_con = client.post("/api/patient-archives/consolidate", json={"visit_date": "2026-12-18", "use_llm": False})
    assert r_con.status_code == 200
    assert r_con.get_json()["processed_count"] == 1


def test_windows_overlay_passive_popup_and_auto_close_on_patient_switch():
    from deploy.windows_agent.config import AgentSettings
    from deploy.windows_agent.traffic_bar.controller import BarController

    sv = MagicMock()
    srv = MagicMock()
    srv.get_decision_bundle.return_value = {
        "cycle_id": "CYC-GREEN-ARCH",
        "content_hash": "h-123",
        "brain_status": "ready",
        "rationality": {"overall_light": "GREEN"},
        "soap": {"s": "S", "o": "O", "a": "A", "p": "P"},
    }
    settings = AgentSettings(machine_id="M1", reviewer_id="DR01")

    opened = []
    closed_count = [0]

    ctrl = BarController(
        sv,
        srv,
        settings,
        open_confirm_window=lambda cid: None,
        auto_recover=False,
        on_decision_alert=lambda b: opened.append(b),
        on_decision_close=lambda: closed_count.__setitem__(0, closed_count[0] + 1),
    )

    # Local server 分析完成並附帶 archive_version 時，即使綠燈也自動跳出被動預覽視窗
    ctrl.enqueue_live_event(
        "brain_ready",
        {"machine_id": "M1", "cycle_id": "CYC-GREEN-ARCH", "audit_light": "GREEN", "archive_version": 1},
    )
    ctrl.drain_live_events()
    assert len(opened) == 1
    assert ctrl.active_overlay_cycle_id == "CYC-GREEN-ARCH"

    # 換病人（cycle_recording）自動關閉前一位病患的預覽視窗
    prev_closed = closed_count[0]
    ctrl.enqueue_live_event("cycle_recording", {"machine_id": "M1", "cycle_id": "CYC-NEXT"})
    ctrl.drain_live_events()
    assert closed_count[0] == prev_closed + 1
    assert ctrl.active_overlay_cycle_id is None


def test_doctor_toolbox_cloud_push_and_offline_outbox_flush(tmp_path):
    from elc_audit_engine.patient_archives import (
        flush_toolbox_outbox,
        push_archive_to_doctor_toolbox,
    )

    store = PatientArchiveStore(tmp_path)
    saved = store.save_version(**_sample_inputs(doctor_id="DR_CLOUD", light="GREEN"))
    daily = saved["daily_record"]

    # 未設定 URL 時靜默略過
    skipped = push_archive_to_doctor_toolbox(daily, base_dir=tmp_path, url="")
    assert skipped["status"] == "skipped"

    # 雲端離線時自動寫入本機 outbox 佇列
    def failing_post(url, payload, api_key, timeout):
        raise TimeoutError("cloud offline")

    queued = push_archive_to_doctor_toolbox(
        daily,
        base_dir=tmp_path,
        url="https://toolbox.example/api/ingest",
        api_key="tok-123",
        post_fn=failing_post,
    )
    assert queued["status"] == "queued"

    # 雲端恢復後補送清空 outbox
    received = []

    def ok_post(url, payload, api_key, timeout):
        received.append((url, api_key, payload))
        return 200

    flushed = flush_toolbox_outbox(
        tmp_path,
        url="https://toolbox.example/api/ingest",
        api_key="tok-123",
        post_fn=ok_post,
    )
    assert flushed["pushed"] == 1
    assert flushed["remaining"] == 0
    assert len(received) == 1
    assert received[0][2]["patient_key"] == "P_SYNTH_001"

