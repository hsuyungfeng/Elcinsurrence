"""Phase 42 Workstream B: Windows SSE 訂閱、執行緒安全佇列與懸浮決策卡測試。"""

from __future__ import annotations

import io
from pathlib import Path
import sys
from unittest.mock import MagicMock
from urllib.error import HTTPError
import pytest

from deploy.windows_agent.config import AgentSettings, load_settings, save_settings
from deploy.windows_agent.traffic_bar.bar_state import STATE_CONFIRMED
from deploy.windows_agent.traffic_bar.controller import BarController
from deploy.windows_agent.traffic_bar.decision_overlay import (
    build_clipboard_segments,
    build_decision_overlay_vm,
    format_handoff_preview,
)
from deploy.windows_agent.traffic_bar.live_sse_client import LiveSSEClient, parse_sse_lines
from elc_audit_engine.api.routes.live_encounter import format_handoff_note
import elc_audit_engine.cycles.store as cycle_store_mod


@pytest.fixture(autouse=True)
def _isolate_cycle_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """確保測試絕不洩漏檔案至 data/cycles/ 或 logs/。"""
    monkeypatch.setenv("ELC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(cycle_store_mod, "DATA_DIR", tmp_path / "cycles_data", raising=False)
    yield


def test_no_tkinter_imported_on_module_load():
    sys.modules.pop("tkinter", None)
    import deploy.windows_agent.traffic_bar.live_sse_client  # noqa: F401
    import deploy.windows_agent.traffic_bar.decision_overlay  # noqa: F401
    assert "tkinter" not in sys.modules


def test_parse_sse_lines_and_client_timeout_and_503():
    lines = [
        ": keepalive\n",
        "\n",
        "event: soap_ready\n",
        'data: {"cycle_id": "CYC-1", "machine_id": "M1"}\n',
        "\n",
        "event: bad_json\n",
        "data: {not valid json\n",
        "\n",
        "event: reconnect\n",
        "retry: 1500\n",
        'data: {"reason": "rotate"}\n',
        "\n",
    ]
    events = list(parse_sse_lines(lines))
    assert len(events) == 2
    assert events[0][0] == "soap_ready"
    assert events[0][1]["cycle_id"] == "CYC-1"
    assert events[1][0] == "reconnect"
    assert events[1][2] == 1500

    # 測試 read_timeout >= 35 與 503 Retry-After
    def opener_503(req, timeout):
        assert timeout >= 35.0
        raise HTTPError(req.full_url, 503, "Busy", {"Retry-After": "12"}, io.BytesIO(b""))

    client = LiveSSEClient(
        "http://127.0.0.1:5000",
        "M1",
        on_event=lambda e, p: None,
        stream_opener=opener_503,
    )
    assert client.read_timeout >= 35.0
    should_reconn, wait_s = client.run_once()
    assert should_reconn is True
    assert wait_s == 12.0


def test_controller_sse_queue_green_silent_yellow_popup_and_dedup():
    sv = MagicMock()
    srv = MagicMock()
    settings = AgentSettings(machine_id="M1", reviewer_id="DR01")
    alerts = []

    srv.get_decision_bundle.return_value = {
        "cycle_id": "CYC-2",
        "content_hash": "hash-abc",
        "rationality": {"overall_light": "YELLOW", "rule_findings": [{"message": "注意劑量"}]},
        "soap": {"s": "主訴", "o": "客觀", "a": "評估", "p": "計畫"},
    }

    ctrl = BarController(
        sv,
        srv,
        settings,
        open_confirm_window=lambda cid: None,
        auto_recover=False,
        on_decision_alert=lambda b: alerts.append(b),
    )

    # 跨機事件應被過濾
    assert ctrl.enqueue_live_event("brain_ready", {"machine_id": "OTHER", "cycle_id": "CYC-X", "audit_light": "RED"})
    # 綠燈靜默不彈窗
    assert ctrl.enqueue_live_event("brain_ready", {"machine_id": "M1", "cycle_id": "CYC-1", "audit_light": "GREEN"})
    # 黃燈彈窗
    assert ctrl.enqueue_live_event("brain_ready", {"machine_id": "M1", "cycle_id": "CYC-2", "audit_light": "YELLOW"})
    # 同 cycle_id + light 去重
    assert ctrl.enqueue_live_event("brain_ready", {"machine_id": "M1", "cycle_id": "CYC-2", "audit_light": "YELLOW"})

    processed = ctrl.drain_live_events()
    assert processed == 4
    assert len(alerts) == 1
    assert alerts[0]["cycle_id"] == "CYC-2"
    srv.get_decision_bundle.assert_called_once_with("CYC-2")


def test_submit_his_writeback_validation_and_success():
    sv = MagicMock()
    srv = MagicMock()
    srv.dispatch_encounter_action.return_value = {"status": "queued"}
    settings = AgentSettings(machine_id="M1", reviewer_id="DR01")
    ctrl = BarController(sv, srv, settings, open_confirm_window=lambda cid: None, auto_recover=False)
    ctrl.current_cycle = {"cycle_id": "CYC-9", "state": "READY"}

    with pytest.raises(ValueError, match="reviewer_id"):
        ctrl.submit_his_writeback("CYC-9", presented_content_hash="h1", reviewer_id="")
    with pytest.raises(ValueError, match="reviewer_id"):
        ctrl.submit_his_writeback("CYC-9", presented_content_hash="h1", reviewer_id="system_reviewer")
    with pytest.raises(ValueError, match="presented_content_hash"):
        ctrl.submit_his_writeback("CYC-9", presented_content_hash="", reviewer_id="DR01")

    res = ctrl.submit_his_writeback(
        "CYC-9",
        presented_content_hash="h1",
        reviewer_id="DR01",
        soap={"s": "S", "o": "O", "a": "A", "p": "P"},
        include_handoff=True,
    )
    assert res["status"] == "queued"
    assert ctrl.current_cycle["state"] == STATE_CONFIRMED


def test_decision_overlay_vm_clipboard_and_format_handoff():
    handoff = {
        "today_procedures": ["換藥", "拆線"],
        "future_plan": "一週後追蹤",
        "red_flag_warnings": ["發燒超過38.5度請立即回診"],
    }
    note = format_handoff_note(handoff)
    assert "今日處置：換藥、拆線" in note
    assert "後續計畫：一週後追蹤" in note
    assert "紅旗警示：發燒超過38.5度請立即回診" in note
    assert format_handoff_preview(handoff) == note

    bundle = {
        "cycle_id": "CYC-10",
        "content_hash": "top-hash-123",
        "brain_status": "ready",
        "rationality": {
            "overall_light": "RED",
            "rule_findings": [{"message": "重複開立止痛藥"}],
            "llm_findings": [{"message": "建議追蹤腎功能"}],
        },
        "soap": {"s": "頭痛", "o": "BP 130/80", "a": "偏頭痛", "p": "開立止痛"},
        "handoff": handoff,
        "selfpay": {"recommendations": [{"name": "自費止痛貼片"}]},
    }
    vm = build_decision_overlay_vm(bundle)
    assert vm["presented_content_hash"] == "top-hash-123"
    assert vm["audit_light"] == "RED"
    assert vm["auto_popup"] is True
    assert len(vm["alerts"]) == 2
    assert vm["selfpay_items"] == ["自費止痛貼片"]

    segs = build_clipboard_segments(vm["soap"], handoff_summary=vm["handoff_summary"], include_handoff=True)
    assert "[交班摘要]" in segs["P"]
    assert "[交班摘要]" in segs["ALL"]


def test_config_roundtrip_reviewer_id_and_enable_live_sse(tmp_path: Path):
    cfg_path = tmp_path / "settings.json"
    s = AgentSettings(machine_id="M-CFG", reviewer_id="DR-88", enable_live_sse=False)
    save_settings(cfg_path, s)
    loaded = load_settings(cfg_path)
    assert loaded.reviewer_id == "DR-88"
    assert loaded.enable_live_sse is False
