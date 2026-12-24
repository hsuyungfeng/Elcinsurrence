"""Risk-tiered SafetyGate for visual RIL fallback actions.

Risk levels:
- LOW: Single approved SOAP field (soap_s/o/a/p) click (in-bounds) + clipboard paste
  (no Enter, no Ctrl+S, no action button). Allowed unattended.
- HIGH: Enter/Return/Ctrl+S, button clicks, or arbitrary multi-step sequences.
  Requires explicit confirm_fn returning True; otherwise fail-closed.
- BLOCKED: System shortcuts (alt+f4, win+*, ctrl+alt+del), out-of-bounds coordinates,
  or malformed RIL tokens. Always rejected.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Callable, List, Optional, Tuple

from elc_audit_engine.visual_fallback.ril_parser import RILToken

APPROVED_SOAP_FIELDS = frozenset({"soap_s", "soap_o", "soap_a", "soap_p"})

BLOCKED_HOTKEYS = frozenset(
    {
        "alt+f4",
        "ctrl+alt+del",
        "ctrl+alt+delete",
        "ctrl+shift+esc",
    }
)

HIGH_RISK_KEYS = frozenset({"enter", "return"})
HIGH_RISK_HOTKEYS = frozenset({"ctrl+s", "ctrl+enter"})


class RiskLevel(str, Enum):
    LOW = "LOW"
    HIGH = "HIGH"
    BLOCKED = "BLOCKED"


@dataclass(frozen=True)
class GateDecision:
    allowed: bool
    risk_level: RiskLevel
    reason: str


class SafetyGate:
    """Authorizes visual fallback actions before any mouse/keyboard input is sent."""

    def __init__(
        self,
        confirm_fn: Optional[Callable[[str, RiskLevel], bool]] = None,
    ) -> None:
        self.confirm_fn = confirm_fn

    def classify(
        self,
        field_key: str,
        tokens: List[RILToken],
        bounds: Tuple[int, int],
        is_action_button: bool = False,
    ) -> RiskLevel:
        width, height = bounds

        if not tokens:
            return RiskLevel.BLOCKED

        click_count = 0
        has_high_risk = is_action_button

        for kind, value in tokens:
            if kind == "bad":
                return RiskLevel.BLOCKED

            if kind == "click":
                x, y = value
                if x < 0 or y < 0 or x >= width or y >= height:
                    return RiskLevel.BLOCKED
                click_count += 1

            elif kind == "key":
                if value in HIGH_RISK_KEYS:
                    has_high_risk = True

            elif kind == "hotkey":
                hk = str(value).lower()
                if hk in BLOCKED_HOTKEYS or hk.startswith("win+"):
                    return RiskLevel.BLOCKED
                if hk in HIGH_RISK_HOTKEYS:
                    has_high_risk = True

            elif kind == "type":
                # Raw typing outside approved SOAP paste is treated as HIGH risk
                has_high_risk = True

        # Only single in-bounds click (optionally followed by done) on an approved SOAP field is LOW
        allowed_kinds = {k for k, _ in tokens}
        if (
            not has_high_risk
            and field_key in APPROVED_SOAP_FIELDS
            and click_count == 1
            and allowed_kinds.issubset({"click", "done"})
        ):
            return RiskLevel.LOW

        return RiskLevel.HIGH

    def authorize(
        self,
        field_key: str,
        tokens: List[RILToken],
        bounds: Tuple[int, int],
        is_action_button: bool = False,
    ) -> GateDecision:
        risk = self.classify(
            field_key=field_key,
            tokens=tokens,
            bounds=bounds,
            is_action_button=is_action_button,
        )

        if risk == RiskLevel.BLOCKED:
            return GateDecision(
                allowed=False,
                risk_level=RiskLevel.BLOCKED,
                reason="blocked_unsafe_or_invalid_action",
            )

        if risk == RiskLevel.LOW:
            return GateDecision(
                allowed=True,
                risk_level=RiskLevel.LOW,
                reason="approved_soap_field_click_and_paste",
            )

        # HIGH risk requires explicit confirmation callback (fail-closed)
        if self.confirm_fn is not None:
            try:
                if bool(self.confirm_fn(field_key, risk)):
                    return GateDecision(
                        allowed=True,
                        risk_level=RiskLevel.HIGH,
                        reason="high_risk_confirmed",
                    )
            except Exception:
                return GateDecision(
                    allowed=False,
                    risk_level=RiskLevel.HIGH,
                    reason="confirm_callback_error",
                )

        return GateDecision(
            allowed=False,
            risk_level=RiskLevel.HIGH,
            reason="high_risk_unconfirmed",
        )
