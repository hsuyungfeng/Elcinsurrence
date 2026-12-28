"""HIS header strip OCR via local multimodal LLM (Zero-PHI, in-memory only).

Security guarantees:
- Accepts raw PNG bytes from memory; never reads or writes image files on disk.
- Logs contain ONLY non-PHI telemetry: fields_count, elapsed_ms, and exception class name.
- Raw VLM text, extracted patient fields, and exception messages are NEVER logged.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import threading
import time
import urllib.request
from typing import Any, Dict, Optional

logger = logging.getLogger("windows_agent.his_header_ocr")

_DEFAULT_TIMEOUT = 8.0
_DEFAULT_MODEL = "Qwen4-35B-A3B-UD-Q4_K_XL"
_SYSTEM_PROMPT = (
    "你是台灣醫療系統畫面文字辨識工具。"
    "請從這張 HIS 病患標頭截圖中，擷取病患姓名、身分證字號、生日。"
    "請只輸出純 JSON 物件，不要加任何說明或 Markdown 標記。"
    '格式：{"name": "...或null", "national_id": "...或null", "dob": "...或null"}'
)
_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)


def _clean_field(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() in {"null", "none", "n/a"}:
        return None
    return text


def parse_header_json(raw_text: str) -> Dict[str, Optional[str]]:
    """Strictly parse JSON {"name": ..., "national_id": ..., "dob": ...} from VLM output."""
    empty: Dict[str, Optional[str]] = {"name": None, "national_id": None, "dob": None}
    if not isinstance(raw_text, str):
        return empty

    cleaned = raw_text.strip()
    if not cleaned:
        return empty

    fence_match = _CODE_FENCE_RE.search(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    data: Any = None
    try:
        data = json.loads(cleaned)
    except Exception:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            try:
                data = json.loads(cleaned[start : end + 1])
            except Exception:
                return empty
        else:
            return empty

    if not isinstance(data, dict):
        return empty

    return {
        "name": _clean_field(data.get("name")),
        "national_id": _clean_field(data.get("national_id")),
        "dob": _clean_field(data.get("dob")),
    }


def extract_patient_identity_from_png(
    png_bytes: bytes,
    *,
    vlm_base_url: str,
    model: str = _DEFAULT_MODEL,
    timeout: float = _DEFAULT_TIMEOUT,
) -> Optional[Dict[str, Optional[str]]]:
    """Call local OpenAI-compatible multimodal LLM to extract patient identity from PNG bytes.

    Returns a dict with keys {name, national_id, dob} if at least 2 fields are present, else None.
    """
    if not png_bytes or not (vlm_base_url or "").strip():
        return None

    started = time.monotonic()
    b64_image = base64.b64encode(png_bytes).decode("ascii")
    endpoint = f"{vlm_base_url.strip().rstrip('/')}/chat/completions"
    payload = {
        "model": (model or _DEFAULT_MODEL).strip(),
        "temperature": 0.0,
        "max_tokens": 128,
        "repeat_penalty": 1.08,
        "chat_template_kwargs": {"enable_thinking": False},
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": "請辨識圖片中的病患姓名、身分證字號與生日，僅回傳 JSON。",
                    },
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{b64_image}"},
                    },
                ],
            },
        ],
    }

    body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=body_bytes,
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=float(timeout)) as resp:
            resp_data = json.loads(resp.read().decode("utf-8"))
        choices = resp_data.get("choices") or []
        content = ""
        if choices and isinstance(choices[0], dict):
            msg = choices[0].get("message") or {}
            content = msg.get("content") or ""
        parsed = parse_header_json(content)
        fields_count = sum(1 for v in parsed.values() if v)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        logger.info("his_header_ocr completed fields_count=%d elapsed_ms=%d", fields_count, elapsed_ms)
        if fields_count < 2:
            return None
        return parsed
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        logger.warning(
            "his_header_ocr failed error_type=%s elapsed_ms=%d",
            type(exc).__name__,
            elapsed_ms,
        )
        return None


class CycleIdentityCache:
    """Thread-safe identity cache guarded by active_cycle_id generation token."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active_cycle_id: Optional[str] = None
        self._items: Dict[str, Dict[str, Optional[str]]] = {}

    def set_active_cycle(self, cycle_id: str) -> None:
        """Declare active cycle and discard all stale cached identities."""
        with self._lock:
            self._items.clear()
            self._active_cycle_id = cycle_id

    def store_if_active(
        self,
        cycle_id: str,
        identity: Optional[Dict[str, Optional[str]]],
    ) -> bool:
        """Store identity only if cycle_id matches the current active_cycle_id."""
        with self._lock:
            if not cycle_id or cycle_id != self._active_cycle_id:
                return False
            if not isinstance(identity, dict):
                return False
            self._items[cycle_id] = {
                "name": _clean_field(identity.get("name")),
                "national_id": _clean_field(identity.get("national_id")),
                "dob": _clean_field(identity.get("dob")),
            }
            return True

    def pop(self, cycle_id: str) -> Optional[Dict[str, Optional[str]]]:
        """Consume and remove cached identity for cycle_id."""
        with self._lock:
            return self._items.pop(cycle_id, None)

    def clear(self, cycle_id: Optional[str] = None) -> None:
        """Clear cache for a specific cycle or all cycles."""
        with self._lock:
            if cycle_id is None:
                self._items.clear()
                self._active_cycle_id = None
            else:
                self._items.pop(cycle_id, None)
                if self._active_cycle_id == cycle_id:
                    self._active_cycle_id = None
