"""VisualFallbackHandler enforcing 5 safety gates for Tier 2.5 HIS writeback."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable, Optional, Protocol

from elc_audit_engine.visual_fallback.safety_gate import SafetyGate
from elc_audit_engine.visual_fallback.vlm_client import VisualVLMClient, map_coords_back

logger = logging.getLogger(__name__)


class InputDriverProtocol(Protocol):
    def click_and_paste(self, x: int, y: int, text: str) -> None: ...
    def readback_focused_field(self) -> str: ...


@dataclass
class VisualFillResult:
    field_key: str
    verified: bool
    actual_value: str
    tier_used: str  # "tier2_5_visual_ril" or "tier3_copy_card"
    reason: str = ""
    mapped_coords: Optional[tuple[int, int]] = None


class VisualFallbackHandler:
    """Executes opt-in Tier 2.5 visual locate-and-fill with fail-closed safety gates."""

    def __init__(
        self,
        vlm_client: VisualVLMClient,
        screenshot_fn: Callable[[str], bytes],
        input_driver: InputDriverProtocol,
        safety_gate: Optional[SafetyGate] = None,
        dpi_scale: float = 1.0,
    ) -> None:
        self.vlm_client = vlm_client
        self.screenshot_fn = screenshot_fn
        self.input_driver = input_driver
        self.safety_gate = safety_gate or SafetyGate()
        self.dpi_scale = dpi_scale

    def locate_and_fill(
        self,
        app_name: str,
        field_key: str,
        target_label: str,
        target_text: str,
        patient_check_fn: Optional[Callable[[], bool]] = None,
    ) -> VisualFillResult:
        # Gate 1 (§8.2): Re-verify active patient BEFORE any visual click
        if patient_check_fn is not None:
            try:
                if not bool(patient_check_fn()):
                    logger.warning("Visual fallback aborted for %s: patient_mismatch", field_key)
                    return VisualFillResult(
                        field_key=field_key,
                        verified=False,
                        actual_value="",
                        tier_used="tier3_copy_card",
                        reason="patient_mismatch",
                    )
            except Exception:
                logger.warning("Visual fallback aborted for %s: patient_check_error", field_key)
                return VisualFillResult(
                    field_key=field_key,
                    verified=False,
                    actual_value="",
                    tier_used="tier3_copy_card",
                    reason="patient_mismatch",
                )

        # Gate 2: In-memory screenshot + VLM localization
        try:
            image_bytes = self.screenshot_fn(app_name)
            vlm_resp = self.vlm_client.locate_field(image_bytes, target_label=target_label)
        except Exception as exc:
            logger.warning("Visual fallback VLM step failed for %s: %s", field_key, type(exc).__name__)
            return VisualFillResult(
                field_key=field_key,
                verified=False,
                actual_value="",
                tier_used="tier3_copy_card",
                reason="vlm_error",
            )

        # Gate 3: SafetyGate authorization
        decision = self.safety_gate.authorize(
            field_key=field_key,
            tokens=vlm_resp.tokens,
            bounds=vlm_resp.model_size,
        )
        if not decision.allowed:
            logger.warning("Visual fallback blocked for %s: %s", field_key, decision.reason)
            return VisualFillResult(
                field_key=field_key,
                verified=False,
                actual_value="",
                tier_used="tier3_copy_card",
                reason=decision.reason,
            )

        click_tokens = [val for kind, val in vlm_resp.tokens if kind == "click"]
        if len(click_tokens) != 1:
            return VisualFillResult(
                field_key=field_key,
                verified=False,
                actual_value="",
                tier_used="tier3_copy_card",
                reason="invalid_click_count",
            )

        raw_x, raw_y = click_tokens[0]
        mapped_x, mapped_y = map_coords_back(
            raw_x,
            raw_y,
            orig_w=vlm_resp.orig_size[0],
            orig_h=vlm_resp.orig_size[1],
            model_w=vlm_resp.model_size[0],
            model_h=vlm_resp.model_size[1],
            dpi_scale=self.dpi_scale,
        )

        # Gate 4: Click and paste
        try:
            self.input_driver.click_and_paste(mapped_x, mapped_y, target_text)
        except Exception as exc:
            logger.warning("Visual fallback input failed for %s: %s", field_key, type(exc).__name__)
            return VisualFillResult(
                field_key=field_key,
                verified=False,
                actual_value="",
                tier_used="tier3_copy_card",
                reason="input_error",
                mapped_coords=(mapped_x, mapped_y),
            )

        # Gate 5 (§8.4): Readback verification of focused field
        try:
            actual = self.input_driver.readback_focused_field()
        except Exception as exc:
            logger.warning("Visual fallback readback failed for %s: %s", field_key, type(exc).__name__)
            return VisualFillResult(
                field_key=field_key,
                verified=False,
                actual_value="",
                tier_used="tier3_copy_card",
                reason="readback_error",
                mapped_coords=(mapped_x, mapped_y),
            )

        verified = actual.strip() == target_text.strip()
        if not verified:
            return VisualFillResult(
                field_key=field_key,
                verified=False,
                actual_value=actual,
                tier_used="tier3_copy_card",
                reason="readback_mismatch",
                mapped_coords=(mapped_x, mapped_y),
            )

        return VisualFillResult(
            field_key=field_key,
            verified=True,
            actual_value=actual,
            tier_used="tier2_5_visual_ril",
            reason="ok",
            mapped_coords=(mapped_x, mapped_y),
        )
