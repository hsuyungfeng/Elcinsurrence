"""Lightweight in-memory visual RIL fallback package (Tier 2.5)."""

from elc_audit_engine.visual_fallback.handler import (
    InputDriverProtocol,
    VisualFallbackHandler,
    VisualFillResult,
)
from elc_audit_engine.visual_fallback.ril_parser import RILReader, RILToken
from elc_audit_engine.visual_fallback.safety_gate import (
    APPROVED_SOAP_FIELDS,
    GateDecision,
    RiskLevel,
    SafetyGate,
)
from elc_audit_engine.visual_fallback.vlm_client import (
    DEFAULT_TARGET_SIZE,
    VisualVLMClient,
    VLMResponse,
    compact_history,
    map_coords_back,
    resize_image_in_memory,
)

__all__ = [
    "APPROVED_SOAP_FIELDS",
    "DEFAULT_TARGET_SIZE",
    "GateDecision",
    "InputDriverProtocol",
    "RILReader",
    "RILToken",
    "RiskLevel",
    "SafetyGate",
    "VisualFallbackHandler",
    "VisualFillResult",
    "VisualVLMClient",
    "VLMResponse",
    "compact_history",
    "map_coords_back",
    "resize_image_in_memory",
]
