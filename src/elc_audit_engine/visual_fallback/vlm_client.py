"""In-memory VLM client using stdlib urllib SSE streaming + Pillow resizing.

Zero new dependencies. Never writes screenshots to disk and never logs raw
SOAP content or image payloads.
"""

from __future__ import annotations

import base64
import io
import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from PIL import Image

from elc_audit_engine.visual_fallback.ril_parser import RILReader, RILToken

DEFAULT_TARGET_SIZE = (1280, 736)  # 32-multiple aligned resolution


def resize_image_in_memory(
    image_bytes: bytes,
    target_size: Tuple[int, int] = DEFAULT_TARGET_SIZE,
) -> Tuple[str, Tuple[int, int]]:
    """Resize PNG/JPEG bytes in memory to target_size and return (data_url, (orig_w, orig_h))."""
    with Image.open(io.BytesIO(image_bytes)) as img:
        orig_w, orig_h = img.size
        rgb = img.convert("RGB")
        resized = rgb.resize(target_size, Image.Resampling.LANCZOS)
        out = io.BytesIO()
        resized.save(out, format="PNG")
        b64 = base64.b64encode(out.getvalue()).decode("ascii")
    return f"data:image/png;base64,{b64}", (orig_w, orig_h)


def map_coords_back(
    x: int,
    y: int,
    orig_w: int,
    orig_h: int,
    model_w: int = DEFAULT_TARGET_SIZE[0],
    model_h: int = DEFAULT_TARGET_SIZE[1],
    dpi_scale: float = 1.0,
) -> Tuple[int, int]:
    """Map coordinates from model resolution back to physical/logical screen coords with DPI scaling."""
    if model_w <= 0 or model_h <= 0 or orig_w <= 0 or orig_h <= 0:
        return (0, 0)
    scale = dpi_scale if dpi_scale > 0 else 1.0
    mapped_x = int(round((x / model_w) * orig_w / scale))
    mapped_y = int(round((y / model_h) * orig_h / scale))

    max_x = max(0, int(round(orig_w / scale)) - 1)
    max_y = max(0, int(round(orig_h / scale)) - 1)
    return (max(0, min(mapped_x, max_x)), max(0, min(mapped_y, max_y)))


def compact_history(
    history: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Context compaction: keep only the latest 1 screenshot message, summarize older ones without PHI."""
    image_indices = [
        i
        for i, msg in enumerate(history)
        if isinstance(msg.get("content"), list)
        and any(part.get("type") == "image_url" for part in msg["content"] if isinstance(part, dict))
    ]
    if len(image_indices) <= 1:
        return list(history)

    keep_idx = image_indices[-1]
    compacted: List[Dict[str, Any]] = []
    for i, msg in enumerate(history):
        if i in image_indices and i != keep_idx:
            compacted.append(
                {
                    "role": msg.get("role", "user"),
                    "content": "[previous screenshot compacted]",
                }
            )
        else:
            compacted.append(msg)
    return compacted


@dataclass
class VLMResponse:
    tokens: List[RILToken]
    raw_text: str
    ttft_ms: float
    total_ms: float
    orig_size: Tuple[int, int]
    model_size: Tuple[int, int]


class VisualVLMClient:
    """Calls OpenAI-compatible llama-server /v1/chat/completions with SSE streaming."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8080/v1",
        model: str = "Qwen4-35B-A3B-UD-Q4_K_XL",
        timeout: float = 15.0,
        target_size: Tuple[int, int] = DEFAULT_TARGET_SIZE,
        coord_space: Tuple[int, int] = (1000, 1000),
        transport: Optional[Callable[[Dict[str, Any]], List[str]]] = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout
        self.target_size = target_size
        self.coord_space = coord_space
        self._transport = transport

    def build_payload(
        self,
        data_url: str,
        prompt: str,
        history: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        messages = compact_history(list(history or []))
        messages.append(
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            }
        )
        messages = compact_history(messages)

        return {
            "model": self.model,
            "messages": messages,
            "temperature": 0.1,
            "top_p": 0.85,
            "repeat_penalty": 1.08,
            "max_tokens": 128,
            "stream": True,
            "chat_template_kwargs": {"enable_thinking": False},
        }

    def _stream_sse_lines(self, payload: Dict[str, Any]) -> List[str]:
        if self._transport is not None:
            return self._transport(payload)

        url = f"{self.base_url}/chat/completions"
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
            },
            method="POST",
        )
        lines: List[str] = []
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            for raw_line in resp:
                lines.append(raw_line.decode("utf-8", errors="replace").strip())
        return lines

    def locate_field(
        self,
        image_bytes: bytes,
        target_label: str,
        history: Optional[List[Dict[str, Any]]] = None,
    ) -> VLMResponse:
        data_url, orig_size = resize_image_in_memory(image_bytes, self.target_size)
        prompt = (
            f"Locate the center of the input box or button labeled '{target_label}' in this screenshot "
            "(click inside the input box itself, not on its left-side label text). "
            f"Use {self.coord_space[0]}x{self.coord_space[1]} normalized coordinates (0-{self.coord_space[0]}). "
            "Respond strictly with RIL tokens: «click!x,y»«done»"
        )
        payload = self.build_payload(data_url=data_url, prompt=prompt, history=history)

        start = time.perf_counter()
        ttft_ms: Optional[float] = None
        raw_parts: List[str] = []
        reader = RILReader()
        tokens: List[RILToken] = []

        for line in self._stream_sse_lines(payload):
            if not line or not line.startswith("data:"):
                continue
            body = line[5:].strip()
            if body == "[DONE]":
                break
            try:
                chunk_obj = json.loads(body)
            except json.JSONDecodeError:
                continue
            choices = chunk_obj.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}
            content = delta.get("content") or ""
            if content:
                if ttft_ms is None:
                    ttft_ms = (time.perf_counter() - start) * 1000.0
                raw_parts.append(content)
                tokens.extend(reader.feed(content))

        tokens.extend(reader.flush())
        total_ms = (time.perf_counter() - start) * 1000.0

        return VLMResponse(
            tokens=tokens,
            raw_text="".join(raw_parts),
            ttft_ms=ttft_ms if ttft_ms is not None else total_ms,
            total_ms=total_ms,
            orig_size=orig_size,
            model_size=self.coord_space,
        )
