#!/usr/bin/env python3
"""Synthetic Zero-PHI PoC for lightweight visual RIL field localization.

Supports:
  --mock            Offline mode with mock SSE responses (never touches GPU/8080).
  --cases N         Number of synthetic form cases to evaluate (1..5, default 5).
  --skip-gpu-check  Bypass harness_guard.py --check-gpu in live mode (NOT recommended).
"""

from __future__ import annotations

import argparse
import io
import json
import math
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Tuple

from PIL import Image, ImageDraw

from elc_audit_engine.visual_fallback.vlm_client import (
    DEFAULT_TARGET_SIZE,
    VisualVLMClient,
    map_coords_back,
)

# 100% synthetic virtual HIS form boxes (x0, y0, x1, y1) at 1280x736
SYNTHETIC_CASES: List[Tuple[str, str, Tuple[int, int, int, int]]] = [
    ("soap_s", "主訴(S)", (180, 110, 1120, 210)),
    ("soap_o", "客觀檢查(O)", (180, 240, 1120, 340)),
    ("soap_a", "臨床評估(A)", (180, 370, 1120, 470)),
    ("soap_p", "治療計畫(P)", (180, 500, 1120, 600)),
    ("close_dialog", "關閉提示", (540, 630, 740, 690)),
]


def render_synthetic_form(highlight_label: str) -> bytes:
    """Render a synthetic HIS-like form purely in memory (Zero PHI)."""
    img = Image.new("RGB", DEFAULT_TARGET_SIZE, color=(245, 247, 250))
    draw = ImageDraw.Draw(img)
    draw.rectangle([24, 18, 1256, 72], fill=(37, 99, 235))
    draw.text((44, 38), f"Synthetic HIS Form - Target: {highlight_label}", fill=(255, 255, 255))

    for _key, label, (x0, y0, x1, y1) in SYNTHETIC_CASES:
        outline = (22, 163, 74) if label == highlight_label else (148, 163, 184)
        fill = (255, 255, 255) if _key != "close_dialog" else (226, 232, 240)
        draw.rectangle([x0, y0, x1, y1], fill=fill, outline=outline, width=2)
        draw.text((40, y0 + 38), label, fill=(30, 41, 59))

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _check_gpu_safety() -> bool:
    guard = Path.home() / "Desktop" / "scripts" / "harness_guard.py"
    if not guard.exists():
        print("[poc_visual_ril] ERROR: harness_guard.py not found", file=sys.stderr)
        return False
    res = subprocess.run(
        [sys.executable, str(guard), "--check-gpu"],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        print("[poc_visual_ril] BLOCKED: GPU 220W safety check failed!", file=sys.stderr)
        print(res.stdout or res.stderr, file=sys.stderr)
        return False
    return True


def _make_mock_transport(center: Tuple[int, int], width: int = 1280, height: int = 736):
    nx = int(round(center[0] * 1000 / width))
    ny = int(round(center[1] * 1000 / height))

    def transport(_payload: Dict) -> List[str]:
        return [
            f'data: {json.dumps({"choices": [{"delta": {"content": f"«click!{nx}"}}]})}',
            f'data: {json.dumps({"choices": [{"delta": {"content": f",{ny}»«done»"}}]})}',
            "data: [DONE]",
        ]

    return transport


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Synthetic Zero-PHI Visual RIL PoC")
    parser.add_argument("--mock", action="store_true", help="Run offline with mock SSE transport")
    parser.add_argument("--cases", type=int, default=5, help="Number of synthetic cases (1..5)")
    parser.add_argument("--base-url", default="http://127.0.0.1:8080/v1")
    parser.add_argument("--model", default="Qwen4-35B-A3B-UD-Q4_K_XL")
    parser.add_argument("--skip-gpu-check", action="store_true")
    args = parser.parse_args(argv)

    if not args.mock and not args.skip_gpu_check:
        if not _check_gpu_safety():
            return 2

    cases = SYNTHETIC_CASES[: max(1, min(args.cases, len(SYNTHETIC_CASES)))]
    hits = 0

    for key, label, (x0, y0, x1, y1) in cases:
        cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
        img_bytes = render_synthetic_form(label)
        client = VisualVLMClient(
            base_url=args.base_url,
            model=args.model,
            transport=_make_mock_transport((cx, cy)) if args.mock else None,
        )
        resp = client.locate_field(img_bytes, target_label=label)
        clicks = [val for kind, val in resp.tokens if kind == "click"]
        if clicks:
            mx, my = map_coords_back(
                clicks[0][0],
                clicks[0][1],
                orig_w=resp.orig_size[0],
                orig_h=resp.orig_size[1],
                model_w=resp.model_size[0],
                model_h=resp.model_size[1],
            )
            hit = (x0 <= mx <= x1) and (y0 <= my <= y1)
            err_px = math.hypot(mx - cx, my - cy)
        else:
            mx, my, hit, err_px = -1, -1, False, -1.0

        if hit:
            hits += 1
        print(
            f"[case={key}] hit={hit} pred=({mx},{my}) target=({cx},{cy}) "
            f"err_px={err_px:.1f} ttft_ms={resp.ttft_ms:.1f} total_ms={resp.total_ms:.1f} "
            f"raw={resp.raw_text}"
        )

    print(f"[poc_visual_ril] mode={'mock' if args.mock else 'live'} hits={hits}/{len(cases)}")
    return 0 if hits == len(cases) else 1


if __name__ == "__main__":
    raise SystemExit(main())
