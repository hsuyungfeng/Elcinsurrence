"""Unit tests for lightweight in-memory visual RIL fallback (Tier 2.5)."""

from __future__ import annotations

import io
import json
import logging
from typing import Any, Dict, List

import pytest
from PIL import Image

from elc_audit_engine.agent_desktop_bridge import HISPushAutomator, UIElementRef
from elc_audit_engine.visual_fallback import (
    RILReader,
    RiskLevel,
    SafetyGate,
    VisualFallbackHandler,
    VisualVLMClient,
    compact_history,
    map_coords_back,
)


def _make_png_bytes(width: int = 1920, height: int = 1080) -> bytes:
    img = Image.new("RGB", (width, height), color=(240, 240, 240))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class _FakeInputDriver:
    def __init__(self, readback_value: str = "", fail_readback: bool = False):
        self.clicks: List[tuple[int, int, str]] = []
        self.readback_value = readback_value
        self.fail_readback = fail_readback

    def click_and_paste(self, x: int, y: int, text: str) -> None:
        self.clicks.append((x, y, text))

    def readback_focused_field(self) -> str:
        if self.fail_readback:
            raise RuntimeError("readback unavailable")
        return self.readback_value


class _FakeRunner:
    def __init__(self, refs: List[UIElementRef]):
        self.refs = refs
        self.set_value_calls = 0

    def snapshot(self, _app_name: str) -> List[UIElementRef]:
        return self.refs

    def set_value(self, _ref_id: str, _val: str) -> None:
        self.set_value_calls += 1
        raise RuntimeError("tier1 failed")

    def set_clipboard_and_paste(self, _ref_id: str, _val: str) -> None:
        raise RuntimeError("tier2 failed")

    def get_value(self, _ref_id: str) -> str:
        return ""


def test_ril_streaming_and_zero_phi_bad(caplog: pytest.LogCaptureFixture) -> None:
    reader = RILReader()
    t1 = reader.feed("«cli")
    t2 = reader.feed("ck!640,360»«do")
    t3 = reader.feed("ne»")
    assert t1 == []
    assert t2 == [("click", (640, 360))]
    assert t3 == [("done", None)]

    secret_soap = "SECRET_SOAP_TEXT_DO_NOT_LOG"
    with caplog.at_level(logging.WARNING):
        bad_tokens = reader.feed(f"«invalid!{secret_soap}»")
    assert len(bad_tokens) == 1
    assert bad_tokens[0][0] == "bad"
    assert secret_soap not in str(bad_tokens[0][1])
    assert secret_soap not in caplog.text


def test_map_coords_back_with_dpi_scale() -> None:
    # Center of 1280x736 mapped back to 1920x1080 at 100% DPI
    x, y = map_coords_back(640, 368, orig_w=1920, orig_h=1080, model_w=1280, model_h=736, dpi_scale=1.0)
    assert x == 960
    assert y == 540

    # At 150% DPI scaling
    x2, y2 = map_coords_back(640, 368, orig_w=1920, orig_h=1080, model_w=1280, model_h=736, dpi_scale=1.5)
    assert x2 == 640
    assert y2 == 360

    # Clamped out-of-bounds
    cx, cy = map_coords_back(9999, -50, orig_w=1920, orig_h=1080, model_w=1280, model_h=736, dpi_scale=1.0)
    assert (cx, cy) == (1919, 0)


def test_safety_gate_risk_levels() -> None:
    gate = SafetyGate()
    bounds = (1280, 736)

    # LOW: single in-bounds click on approved SOAP field
    d_low = gate.authorize("soap_s", [("click", (200, 150)), ("done", None)], bounds)
    assert d_low.allowed is True
    assert d_low.risk_level == RiskLevel.LOW

    # HIGH: enter/ctrl+s rejected without confirm_fn
    d_high = gate.authorize("soap_s", [("click", (200, 150)), ("key", "enter")], bounds)
    assert d_high.allowed is False
    assert d_high.risk_level == RiskLevel.HIGH

    # HIGH confirmed passes
    gate_confirm = SafetyGate(confirm_fn=lambda _f, _r: True)
    d_conf = gate_confirm.authorize("soap_s", [("click", (200, 150)), ("hotkey", "ctrl+s")], bounds)
    assert d_conf.allowed is True

    # BLOCKED: system shortcut, out-of-bounds, bad token
    assert gate.authorize("soap_s", [("hotkey", "alt+f4")], bounds).risk_level == RiskLevel.BLOCKED
    assert gate.authorize("soap_s", [("click", (2000, 100))], bounds).risk_level == RiskLevel.BLOCKED
    assert gate.authorize("soap_s", [("bad", {"error": "x", "length": 1})], bounds).risk_level == RiskLevel.BLOCKED


def test_vlm_client_payload_and_compaction() -> None:
    captured: Dict[str, Any] = {}

    def fake_transport(payload: Dict[str, Any]) -> List[str]:
        captured.update(payload)
        return [
            f'data: {json.dumps({"choices": [{"delta": {"content": "«click!300,200»«done»"}}]})}',
            "data: [DONE]",
        ]

    client = VisualVLMClient(transport=fake_transport)
    history = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "old"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,OLD"}},
            ],
        }
    ]
    resp = client.locate_field(_make_png_bytes(1280, 736), target_label="主訴", history=history)

    assert resp.tokens == [("click", (300, 200)), ("done", None)]
    assert captured["repeat_penalty"] == 1.08
    assert captured["chat_template_kwargs"] == {"enable_thinking": False}
    assert captured["stream"] is True

    # Context compaction keeps only the latest screenshot
    compacted = compact_history(captured["messages"])
    image_msgs = [m for m in compacted if isinstance(m.get("content"), list)]
    assert len(image_msgs) == 1


def test_handler_patient_check_and_readback_gates() -> None:
    def fake_transport(_payload: Dict[str, Any]) -> List[str]:
        return [
            f'data: {json.dumps({"choices": [{"delta": {"content": "«click!300,200»«done»"}}]})}',
            "data: [DONE]",
        ]

    client = VisualVLMClient(transport=fake_transport)
    driver = _FakeInputDriver(readback_value="synthetic subjective")
    handler = VisualFallbackHandler(
        vlm_client=client,
        screenshot_fn=lambda _app: _make_png_bytes(1280, 736),
        input_driver=driver,
    )

    # §8.2 patient mismatch aborts BEFORE any click
    res_mismatch = handler.locate_and_fill(
        app_name="VisionHIS.exe",
        field_key="soap_s",
        target_label="主訴",
        target_text="synthetic subjective",
        patient_check_fn=lambda: False,
    )
    assert res_mismatch.verified is False
    assert res_mismatch.tier_used == "tier3_copy_card"
    assert res_mismatch.reason == "patient_mismatch"
    assert driver.clicks == []

    # Happy path with matching §8.4 readback
    res_ok = handler.locate_and_fill(
        app_name="VisionHIS.exe",
        field_key="soap_s",
        target_label="主訴",
        target_text="synthetic subjective",
        patient_check_fn=lambda: True,
    )
    assert res_ok.verified is True
    assert res_ok.tier_used == "tier2_5_visual_ril"
    assert res_ok.actual_value == "synthetic subjective"
    assert len(driver.clicks) == 1

    # §8.4 readback mismatch falls back to tier3_copy_card
    driver_bad = _FakeInputDriver(readback_value="wrong text")
    handler_bad = VisualFallbackHandler(
        vlm_client=client,
        screenshot_fn=lambda _app: _make_png_bytes(1280, 736),
        input_driver=driver_bad,
    )
    res_bad = handler_bad.locate_and_fill(
        app_name="VisionHIS.exe",
        field_key="soap_s",
        target_label="主訴",
        target_text="synthetic subjective",
        patient_check_fn=lambda: True,
    )
    assert res_bad.verified is False
    assert res_bad.tier_used == "tier3_copy_card"
    assert res_bad.reason == "readback_mismatch"


def test_automator_default_disabled_zero_trigger_and_tier2_5_opt_in() -> None:
    runner = _FakeRunner(refs=[])

    # Default: visual_fallback=None -> goes straight to tier3_copy_card
    auto_default = HISPushAutomator(runner=runner)
    out_default = auto_default.push_case_to_his(
        vendor_key="vision",
        app_name="VisionHIS.exe",
        case_payload={"soap_s": "synthetic S"},
        write_soap_only=True,
    )
    assert out_default["results"]["soap_s"]["tier_used"] == "tier3_copy_card"
    assert out_default["results"]["soap_s"]["verified"] is False

    # Opt-in: visual_fallback provided -> uses tier2_5_visual_ril
    def fake_transport(_payload: Dict[str, Any]) -> List[str]:
        return [
            f'data: {json.dumps({"choices": [{"delta": {"content": "«click!300,200»«done»"}}]})}',
            "data: [DONE]",
        ]

    driver = _FakeInputDriver(readback_value="synthetic S")
    vf = VisualFallbackHandler(
        vlm_client=VisualVLMClient(transport=fake_transport),
        screenshot_fn=lambda _app: _make_png_bytes(1280, 736),
        input_driver=driver,
    )
    auto_opt = HISPushAutomator(runner=runner, visual_fallback=vf)
    out_opt = auto_opt.push_case_to_his(
        vendor_key="vision",
        app_name="VisionHIS.exe",
        case_payload={"soap_s": "synthetic S"},
        write_soap_only=True,
        patient_check_fn=lambda: True,
    )
    assert out_opt["status"] == "success"
    assert out_opt["results"]["soap_s"]["tier_used"] == "tier2_5_visual_ril"
    assert out_opt["results"]["soap_s"]["verified"] is True
    assert out_opt["results"]["soap_s"]["actual_value"] == "synthetic S"
