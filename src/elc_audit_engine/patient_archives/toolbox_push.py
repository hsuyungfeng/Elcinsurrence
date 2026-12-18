"""Automatic push & offline-resilient outbox for sending patient archives to Doctor Toolbox cloud/API."""

from __future__ import annotations

import json
import logging
import os
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .schema import now_taipei_iso

logger = logging.getLogger("patient_archives.toolbox_push")

_OUTBOX_LOCK = threading.RLock()


def get_toolbox_archive_url() -> str:
    return str(os.environ.get("ELC_DOCTOR_TOOLBOX_ARCHIVE_URL") or "").strip()


def get_toolbox_api_key() -> str:
    return str(os.environ.get("ELC_DOCTOR_TOOLBOX_API_KEY") or "").strip()


def get_toolbox_timeout_sec() -> float:
    raw = str(os.environ.get("ELC_DOCTOR_TOOLBOX_PUSH_TIMEOUT_SEC") or "10").strip()
    try:
        return max(1.0, float(raw))
    except ValueError:
        return 10.0


def _outbox_path(base_dir: Path) -> Path:
    return base_dir / "_toolbox_outbox.jsonl"


def _load_outbox(base_dir: Path) -> List[Dict[str, Any]]:
    path = _outbox_path(base_dir)
    if not path.is_file():
        return []
    entries: List[Dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                entries.append(obj)
        except ValueError:
            continue
    return entries


def _write_outbox(base_dir: Path, entries: List[Dict[str, Any]]) -> None:
    path = _outbox_path(base_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".jsonl.tmp")
    content = "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries)
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)


def _enqueue_outbox(base_dir: Path, payload: Dict[str, Any], error_reason: str) -> None:
    """以 patient_key + visit_date 去重寫入本機待補送佇列（離線不遺失）。"""
    key = (payload.get("patient_key"), payload.get("visit_date"))
    with _OUTBOX_LOCK:
        existing = _load_outbox(base_dir)
        filtered = [
            e for e in existing
            if (e.get("patient_key"), e.get("visit_date")) != key
        ]
        filtered.append(
            {
                "patient_key": payload.get("patient_key"),
                "visit_date": payload.get("visit_date"),
                "sha256": payload.get("sha256"),
                "consolidation_state": payload.get("consolidation_state"),
                "queued_at": now_taipei_iso(),
                "last_error": error_reason,
                "payload": payload,
            }
        )
        _write_outbox(base_dir, filtered)


def _http_post_json(url: str, payload: Dict[str, Any], *, api_key: str, timeout: float) -> int:
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return int(getattr(resp, "status", 200))


def build_toolbox_push_payload(daily_record: Dict[str, Any]) -> Dict[str, Any]:
    """組裝送往 Doctor Toolbox 雲端／API 的純結構化 JSON 封包（不含 raw md）。"""
    meta = daily_record.get("meta") or {}
    return {
        "schema_version": meta.get("schema_version", "1.0"),
        "patient_key": meta.get("patient_key"),
        "crm_chart_no": meta.get("crm_chart_no"),
        "clinic_id": meta.get("clinic_id") or "default",
        "visit_date": meta.get("visit_date"),
        "consolidation_state": meta.get("consolidation_state"),
        "version_count": len(meta.get("source_versions") or []) or meta.get("version") or 1,
        "sha256": meta.get("sha256"),
        "pushed_at": now_taipei_iso(),
        "daily_archive": daily_record,
    }


def push_archive_to_doctor_toolbox(
    daily_record: Dict[str, Any],
    *,
    base_dir: Optional[Path] = None,
    url: Optional[str] = None,
    api_key: Optional[str] = None,
    timeout: Optional[float] = None,
    post_fn: Optional[Callable[[str, Dict[str, Any], str, float], int]] = None,
) -> Dict[str, Any]:
    """將當日病患歸檔 JSON 自動推送至 Doctor Toolbox 雲端／API；離線時寫入本機 outbox 待補送。"""
    target_url = str(url if url is not None else get_toolbox_archive_url()).strip()
    if not target_url:
        return {"status": "skipped", "reason": "url_not_configured"}

    key = str(api_key if api_key is not None else get_toolbox_api_key()).strip()
    eff_timeout = float(timeout if timeout is not None else get_toolbox_timeout_sec())
    payload = build_toolbox_push_payload(daily_record)

    try:
        if post_fn is not None:
            status_code = int(post_fn(target_url, payload, key, eff_timeout))
        else:
            status_code = _http_post_json(target_url, payload, api_key=key, timeout=eff_timeout)
        if 200 <= status_code < 300:
            return {
                "status": "pushed",
                "http_status": status_code,
                "patient_key": payload["patient_key"],
                "visit_date": payload["visit_date"],
                "sha256": payload["sha256"],
            }
        err_msg = f"HTTP_{status_code}"
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        err_msg = type(exc).__name__

    logger.warning(
        "Doctor Toolbox push deferred to outbox: patient_key=%s visit_date=%s err=%s",
        payload.get("patient_key"),
        payload.get("visit_date"),
        err_msg,
    )
    if base_dir is not None:
        _enqueue_outbox(base_dir, payload, err_msg)
    return {
        "status": "queued",
        "reason": err_msg,
        "patient_key": payload["patient_key"],
        "visit_date": payload["visit_date"],
    }


def push_archive_async(daily_record: Dict[str, Any], *, base_dir: Optional[Path] = None) -> None:
    """背景非同步推送至 Doctor Toolbox（不阻塞看診與 SSE）。"""
    if not get_toolbox_archive_url():
        return
    t = threading.Thread(
        target=push_archive_to_doctor_toolbox,
        args=(daily_record,),
        kwargs={"base_dir": base_dir},
        name="doctor-toolbox-archive-push",
        daemon=True,
    )
    t.start()


def flush_toolbox_outbox(
    base_dir: Path,
    *,
    url: Optional[str] = None,
    api_key: Optional[str] = None,
    timeout: Optional[float] = None,
    post_fn: Optional[Callable[[str, Dict[str, Any], str, float], int]] = None,
) -> Dict[str, Any]:
    """補送所有暫存於本機 outbox 之 Doctor Toolbox 歸檔封包。"""
    target_url = str(url if url is not None else get_toolbox_archive_url()).strip()
    if not target_url:
        return {"status": "skipped", "reason": "url_not_configured", "pushed": 0, "remaining": 0}

    key = str(api_key if api_key is not None else get_toolbox_api_key()).strip()
    eff_timeout = float(timeout if timeout is not None else get_toolbox_timeout_sec())

    with _OUTBOX_LOCK:
        pending = _load_outbox(base_dir)
        if not pending:
            return {"status": "ok", "pushed": 0, "remaining": 0}

        remaining: List[Dict[str, Any]] = []
        pushed = 0
        for item in pending:
            payload = item.get("payload") or {}
            try:
                if post_fn is not None:
                    code = int(post_fn(target_url, payload, key, eff_timeout))
                else:
                    code = _http_post_json(target_url, payload, api_key=key, timeout=eff_timeout)
                if 200 <= code < 300:
                    pushed += 1
                    continue
                item["last_error"] = f"HTTP_{code}"
            except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
                item["last_error"] = type(exc).__name__
            remaining.append(item)

        _write_outbox(base_dir, remaining)

    return {"status": "ok", "pushed": pushed, "remaining": len(remaining)}
