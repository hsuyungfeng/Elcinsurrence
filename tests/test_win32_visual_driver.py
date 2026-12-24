"""Unit tests for Win32 visual fallback driver, settings persistence, and PyInstaller wiring."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

from PIL import Image

from deploy.windows_agent.agent import AgentConfig, WindowsAgent
from deploy.windows_agent.config import AgentSettings, load_settings, save_settings
from deploy.windows_agent.win32_visual_driver import (
    VK_A,
    VK_C,
    VK_CONTROL,
    VK_V,
    Win32InputDriver,
    Win32WindowScreenshotter,
    build_win32_visual_fallback,
    derive_vlm_base_url,
)


def test_derive_vlm_base_url_from_server_url() -> None:
    assert derive_vlm_base_url("http://192.168.68.105:5000") == "http://192.168.68.105:8080/v1"
    assert derive_vlm_base_url("http://192.168.68.105:5000/api") == "http://192.168.68.105:8080/v1"
    assert (
        derive_vlm_base_url("http://192.168.68.105:5000", "http://10.0.0.2:8080/v1/")
        == "http://10.0.0.2:8080/v1"
    )


def test_agent_settings_visual_fallback_roundtrip(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.json"
    # 舊版設定檔缺少 visual fallback 欄位時應維持預設關閉
    cfg_path.write_text(
        json.dumps({"vendor_key": "vision", "facility_code": "F01", "room_id": "R01"}),
        encoding="utf-8",
    )
    loaded_legacy = load_settings(cfg_path)
    assert loaded_legacy.enable_visual_fallback is False
    assert loaded_legacy.vlm_base_url == ""
    assert loaded_legacy.vlm_model == "Qwen4-35B-A3B-UD-Q4_K_XL"
    assert loaded_legacy.dpi_scale == 0.0

    updated = AgentSettings(
        vendor_key="vision",
        facility_code="F01",
        room_id="R01",
        enable_visual_fallback=True,
        vlm_base_url="http://192.168.68.105:8080/v1",
        vlm_model="Qwen4-35B-A3B-UD-Q4_K_XL",
        dpi_scale=1.25,
    )
    save_settings(cfg_path, updated)
    reloaded = load_settings(cfg_path)
    assert reloaded.enable_visual_fallback is True
    assert reloaded.vlm_base_url == "http://192.168.68.105:8080/v1"
    assert reloaded.vlm_model == "Qwen4-35B-A3B-UD-Q4_K_XL"
    assert reloaded.dpi_scale == 1.25


def test_win32_screenshotter_in_memory_and_origin(tmp_path: Path) -> None:
    captured_bboxes: list[object] = []

    def fake_grab(bbox):
        captured_bboxes.append(bbox)
        return Image.new("RGB", (320, 200), color=(240, 240, 240))

    shotter = Win32WindowScreenshotter(
        grab_fn=fake_grab,
        window_rect_fn=lambda app: (100, 50, 420, 250) if app == "VisionHIS.exe" else None,
    )

    png_bytes = shotter.capture("VisionHIS.exe")
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    assert shotter.last_origin == (100, 50)
    assert captured_bboxes[-1] == (100, 50, 420, 250)

    # 找不到視窗時退回全螢幕原點 (0, 0)
    png_full = shotter.capture("UnknownApp.exe")
    assert png_full.startswith(b"\x89PNG\r\n\x1a\n")
    assert shotter.last_origin == (0, 0)
    assert captured_bboxes[-1] is None
    assert list(tmp_path.iterdir()) == []


def test_win32_input_driver_click_paste_and_readback_restores_clipboard() -> None:
    clipboard_state = {"value": "original_clip"}
    clicks: list[tuple[int, int]] = []
    hotkeys: list[tuple[int, int]] = []
    pasted_history: list[str] = []

    def fake_get() -> str:
        return clipboard_state["value"]

    def fake_set(val: str) -> None:
        clipboard_state["value"] = val

    def fake_click(x: int, y: int) -> None:
        clicks.append((x, y))

    def fake_hotkey(mod: int, key: int) -> None:
        hotkeys.append((mod, key))
        if (mod, key) == (VK_CONTROL, VK_V):
            pasted_history.append(clipboard_state["value"])
        elif (mod, key) == (VK_CONTROL, VK_C):
            clipboard_state["value"] = pasted_history[-1] if pasted_history else ""

    driver = Win32InputDriver(
        origin_getter=lambda: (100, 50),
        clipboard_get_fn=fake_get,
        clipboard_set_fn=fake_set,
        click_fn=fake_click,
        hotkey_fn=fake_hotkey,
        sleep_fn=lambda _s: None,
    )

    driver.click_and_paste(25, 40, "SYNTHETIC_SOAP_TEXT")
    assert clicks == [(125, 90)]
    assert pasted_history == ["SYNTHETIC_SOAP_TEXT"]
    assert clipboard_state["value"] == "original_clip"
    assert (VK_CONTROL, VK_A) in hotkeys
    assert (VK_CONTROL, VK_V) in hotkeys

    readback = driver.readback_focused_field()
    assert readback == "SYNTHETIC_SOAP_TEXT"
    assert clipboard_state["value"] == "original_clip"
    assert (VK_CONTROL, VK_C) in hotkeys


def test_windows_agent_accepts_visual_fallback() -> None:
    cfg = AgentConfig(
        server_url="http://127.0.0.1:5000",
        agent_id="test-agent-1",
        vendor_key="vision",
    )
    dummy_fb = MagicMock()

    agent_with_fb = WindowsAgent(
        config=cfg,
        allow_uncalibrated=True,
        visual_fallback=dummy_fb,
    )
    assert agent_with_fb.automator.visual_fallback is dummy_fb

    agent_default = WindowsAgent(config=cfg, allow_uncalibrated=True)
    assert agent_default.automator.visual_fallback is None


def test_build_win32_visual_fallback_factory() -> None:
    handler = build_win32_visual_fallback(
        server_url="http://192.168.68.105:5000",
        vlm_base_url="",
        vlm_model="Qwen4-35B-A3B-UD-Q4_K_XL",
        dpi_scale=1.5,
    )
    assert handler.vlm_client.base_url == "http://192.168.68.105:8080/v1"
    assert handler.vlm_client.model == "Qwen4-35B-A3B-UD-Q4_K_XL"
    assert handler.dpi_scale == 1.5


def test_elc_agent_spec_contains_visual_fallback_hiddenimports() -> None:
    spec_path = (
        Path(__file__).resolve().parent.parent / "deploy" / "windows_agent" / "ElcAgent.spec"
    )
    content = spec_path.read_text(encoding="utf-8")
    for expected in (
        "elc_audit_engine.visual_fallback",
        "elc_audit_engine.visual_fallback.ril_parser",
        "elc_audit_engine.visual_fallback.safety_gate",
        "elc_audit_engine.visual_fallback.vlm_client",
        "elc_audit_engine.visual_fallback.handler",
        "deploy.windows_agent.win32_visual_driver",
        "PIL.ImageGrab",
    ):
        assert expected in content, f"Missing hiddenimport in ElcAgent.spec: {expected}"


def test_pick_selector_coord_fallback_when_uia_empty() -> None:
    from deploy.windows_agent.pick_control import pick_selector

    # 預設關閉（保持既有 UIA 行為）
    assert pick_selector(lambda _app: [], "wha.exe", lambda: (320, 480)) is None
    # 開啟視覺座標 fallback 時回傳 Win32 滑鼠座標
    sel = pick_selector(
        lambda _app: [],
        "wha.exe",
        lambda: (320, 480),
        allow_coord_fallback=True,
    )
    assert sel == {"mode": "visual_coord", "x": 320, "y": 480}


def test_single_soap_box_wizard_completes_in_one_click(tmp_path: Path) -> None:
    from deploy.windows_agent.calibration_wizard import CalibrationWizard, PROBE_TEXT
    from elc_audit_engine.his_calibration import CalibrationStore, is_ready

    store = CalibrationStore(base_dir=tmp_path)
    wizard = CalibrationWizard(
        vendor_key="vision",
        app_name="wha.exe",
        runner_snapshot_fn=lambda _app: [],
        store=store,
        machine_id="test-machine-1",
        actor_id="operator",
        single_soap_box=True,
    )
    wizard.start()
    assert wizard.current() is not None
    assert wizard.current().section == "S"

    # 只需點一次大框即可直接進入 is_done
    wizard.correct({"mode": "visual_coord", "x": 500, "y": 350})
    assert wizard.is_done is True
    assert wizard.readback_test(lambda s: s) is True
    saved_path = wizard.finalize()
    assert saved_path.exists()

    loaded = store.load("vision", "test-machine-1")
    assert loaded is not None
    assert is_ready(loaded) is True
    s_item = next(it for it in loaded.items if it.section == "S")
    assert s_item.confirmed == {"mode": "visual_coord", "x": 500, "y": 350, "single_box": True}
    assert PROBE_TEXT == "CALIBRATION-PROBE"


def test_format_combined_soap() -> None:
    from deploy.windows_agent.win32_visual_driver import format_combined_soap

    text = format_combined_soap({
        "soap": {
            "s": "Synthetic cough 3 days",
            "o": "BT 36.8C",
            "a": "URI",
            "p": "Supportive care",
        }
    })
    assert text == (
        "S:\nSynthetic cough 3 days\n\n"
        "O:\nBT 36.8C\n\n"
        "A:\nURI\n\n"
        "P:\nSupportive care"
    )

    from deploy.windows_agent.win32_visual_driver import parse_combined_soap

    parsed = parse_combined_soap(text)
    assert parsed == {
        "s": "Synthetic cough 3 days",
        "o": "BT 36.8C",
        "a": "URI",
        "p": "Supportive care",
    }
    assert parse_combined_soap("Free-form single paragraph note")["s"] == "Free-form single paragraph note"


