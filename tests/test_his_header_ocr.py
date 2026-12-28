"""Unit tests for HIS header OCR, CycleIdentityCache, BarController callbacks, and config."""

from __future__ import annotations

import io
import json
import logging
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from PIL import Image

from deploy.windows_agent.config import AgentSettings, load_settings, save_settings
from deploy.windows_agent.his_header_ocr import (
    CycleIdentityCache,
    extract_patient_identity_from_png,
    parse_header_json,
)
from deploy.windows_agent.traffic_bar.controller import BarController
from deploy.windows_agent.traffic_bar.server_client import ServerRejected
from deploy.windows_agent.win32_visual_driver import Win32WindowScreenshotter


def _make_png_bytes(width: int = 200, height: int = 60) -> bytes:
    img = Image.new("RGB", (width, height), color=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class TestCaptureTopStrip:
    def test_raises_when_window_not_found_never_calls_grab(self) -> None:
        grab_mock = MagicMock()
        shot = Win32WindowScreenshotter(
            grab_fn=grab_mock,
            window_rect_fn=lambda _app: None,
        )
        with pytest.raises(RuntimeError, match="HIS window not found"):
            shot.capture_top_strip("VisionHIS.exe")
        grab_mock.assert_not_called()

    def test_clamps_crop_ratio_and_returns_png(self) -> None:
        seen_bboxes: list[tuple[int, int, int, int]] = []

        def _grab(bbox):
            seen_bboxes.append(bbox)
            return Image.new("RGB", (100, 40), color=(240, 240, 240))

        shot = Win32WindowScreenshotter(
            grab_fn=_grab,
            window_rect_fn=lambda _app: (10, 20, 1010, 1020),  # height=1000
        )

        # Low clamp -> 0.08
        png_low = shot.capture_top_strip("VisionHIS.exe", crop_ratio=0.01)
        assert png_low.startswith(b"\x89PNG")
        assert seen_bboxes[-1] == (10, 20, 1010, 100)  # 20 + 80

        # High clamp -> 0.50
        png_high = shot.capture_top_strip("VisionHIS.exe", crop_ratio=0.95)
        assert png_high.startswith(b"\x89PNG")
        assert seen_bboxes[-1] == (10, 20, 1010, 520)  # 20 + 500
        assert shot.last_origin == (10, 20)


class TestParseHeaderJson:
    def test_valid_json_and_code_fence(self) -> None:
        raw = '```json\n{"name": "王小明", "national_id": "A123456789", "dob": "1990-01-02"}\n```'
        res = parse_header_json(raw)
        assert res == {"name": "王小明", "national_id": "A123456789", "dob": "1990-01-02"}

    def test_null_and_invalid_strings(self) -> None:
        assert parse_header_json("not json") == {"name": None, "national_id": None, "dob": None}
        raw = '{"name": "null", "national_id": "  ", "dob": "079/01/02"}'
        assert parse_header_json(raw) == {"name": None, "national_id": None, "dob": "079/01/02"}


class TestExtractPatientIdentity:
    def test_success_sends_expected_params_and_logs_no_phi(self, caplog) -> None:
        captured_req = {}

        class _FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self) -> bytes:
                return json.dumps(
                    {
                        "choices": [
                            {
                                "message": {
                                    "content": '{"name": "測試病患", "national_id": "A123456789", "dob": null}'
                                }
                            }
                        ]
                    }
                ).encode("utf-8")

        def _fake_urlopen(req, timeout=0):
            captured_req["url"] = req.full_url
            captured_req["timeout"] = timeout
            captured_req["body"] = json.loads(req.data.decode("utf-8"))
            return _FakeResp()

        with caplog.at_level(logging.INFO, logger="windows_agent.his_header_ocr"):
            with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
                res = extract_patient_identity_from_png(
                    _make_png_bytes(),
                    vlm_base_url="http://127.0.0.1:8080/v1",
                    model="Qwen4-35B-A3B-UD-Q4_K_XL",
                )

        assert res == {"name": "測試病患", "national_id": "A123456789", "dob": None}
        assert captured_req["url"] == "http://127.0.0.1:8080/v1/chat/completions"
        assert captured_req["timeout"] == 8.0
        body = captured_req["body"]
        assert body["repeat_penalty"] == 1.08
        assert body["temperature"] == 0.0
        assert body["max_tokens"] == 128
        assert body["chat_template_kwargs"] == {"enable_thinking": False}
        assert "測試病患" not in caplog.text
        assert "A123456789" not in caplog.text
        assert "fields_count=2" in caplog.text

    def test_exception_logs_only_type_name(self, caplog) -> None:
        with caplog.at_level(logging.WARNING, logger="windows_agent.his_header_ocr"):
            with patch(
                "urllib.request.urlopen",
                side_effect=TimeoutError("SECRET_PHI_SHOULD_NOT_APPEAR"),
            ):
                res = extract_patient_identity_from_png(
                    _make_png_bytes(),
                    vlm_base_url="http://127.0.0.1:8080/v1",
                )
        assert res is None
        assert "TimeoutError" in caplog.text
        assert "SECRET_PHI_SHOULD_NOT_APPEAR" not in caplog.text


class TestCycleIdentityCache:
    def test_generation_guard_prevents_stale_write(self) -> None:
        cache = CycleIdentityCache()
        cache.set_active_cycle("cycle-A")
        # Patient B starts before A's slow VLM finishes
        cache.set_active_cycle("cycle-B")
        assert cache.store_if_active("cycle-A", {"name": "甲", "national_id": "A111111111", "dob": None}) is False
        assert cache.pop("cycle-A") is None

        assert cache.store_if_active("cycle-B", {"name": "乙", "national_id": "B222222222", "dob": None}) is True
        popped = cache.pop("cycle-B")
        assert popped == {"name": "乙", "national_id": "B222222222", "dob": None}
        # Consumed once
        assert cache.pop("cycle-B") is None

    def test_clear_specific_cycle(self) -> None:
        cache = CycleIdentityCache()
        cache.set_active_cycle("cycle-1")
        cache.store_if_active("cycle-1", {"name": "甲", "national_id": "A111111111", "dob": None})
        cache.clear("cycle-1")
        assert cache.pop("cycle-1") is None
        assert cache.store_if_active("cycle-1", {"name": "甲", "national_id": "A111111111", "dob": None}) is False


class TestBarControllerCallbacks:
    def test_on_red_new_and_existing_cycle_triggers_started_and_yellow_triggers_ended(self) -> None:
        started: list[str] = []
        ended: list[str] = []

        sv = MagicMock()
        sv.start.return_value = {"state": "RECORDING", "cycle_id": "c-1"}
        sv.archived.return_value = {"ok": True}

        srv = MagicMock()
        srv.create_cycle.return_value = {"cycle_id": "c-1", "state": "RECORDING"}
        srv.archive.return_value = (200, {"status": "archived"})

        settings = AgentSettings(machine_id="m-1")
        ctrl = BarController(
            sv_client=sv,
            server_client=srv,
            settings=settings,
            open_confirm_window=lambda _cid: None,
            auto_recover=False,
            on_cycle_started=started.append,
            on_cycle_ended=ended.append,
        )

        assert ctrl.on_red() is True
        assert started == ["c-1"]

        # Force state to allow yellow archive
        ctrl.current_cycle["state"] = "CONFIRMED"
        assert ctrl.on_yellow() is True
        assert ended == ["c-1"]

        # 409 active_cycle_exists branch
        ctrl.sv_status = {"state": "IDLE"}
        srv.create_cycle.side_effect = ServerRejected(
            409, "exists", {"error": "active_cycle_exists", "active_cycle_id": "c-2"}
        )
        srv.get_cycle.return_value = {"cycle_id": "c-2", "state": "RECORDING"}
        assert ctrl.on_red() is True
        assert started == ["c-1", "c-2"]


class TestConfigSerialization:
    def test_save_and_load_both_paths(self, tmp_path: Path, monkeypatch) -> None:
        cfg_path = tmp_path / "config.json"
        settings = AgentSettings(
            enable_his_header_ocr=True,
            his_header_crop_ratio=0.30,
        )
        save_settings(cfg_path, settings)

        # Path 1: existing config file
        loaded = load_settings(cfg_path)
        assert loaded.enable_his_header_ocr is True
        assert loaded.his_header_crop_ratio == pytest.approx(0.30)

        # Path 2: template bootstrap when config file does not exist
        tpl_path = tmp_path / "config.template.json"
        tpl_path.write_text(
            json.dumps({"enable_his_header_ocr": True, "his_header_crop_ratio": 0.25}),
            encoding="utf-8",
        )
        monkeypatch.setattr(
            "deploy.windows_agent.config.bundled_template_path",
            lambda: tpl_path,
        )
        boot_path = tmp_path / "new_config.json"
        boot_loaded = load_settings(boot_path)
        assert boot_loaded.enable_his_header_ocr is True
        assert boot_loaded.his_header_crop_ratio == pytest.approx(0.25)
