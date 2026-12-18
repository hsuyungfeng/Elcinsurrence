"""Phase 41: Zero-PHI 行程內執行緒安全 SSE Event Bus.

提供即時看診循環狀態推播（soap_ready, brain_ready, his_writeback_queued 等），
強制白名單欄位過濾以確保 Zero-PHI，並限制最大訂閱數以保護 Gunicorn gthread 執行緒池。
"""

from __future__ import annotations

import os
import queue
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Dict, Iterator, List, Optional

ALLOWED_SSE_FIELDS = frozenset(
    {
        "event_type",
        "ts",
        "cycle_id",
        "draft_id",
        "machine_id",
        "room_id",
        "state",
        "brain_status",
        "audit_light",
        "handoff_ready",
        "selfpay_count",
        "job_id",
        "writeback_status",
        "toolbox_stage",
        "record_scope",
        "archive_version",
        "archive_state",
        "visit_date",
    }
)


class TooManySubscribersError(RuntimeError):
    """SSE 訂閱數已達上限（對應 HTTP 503）。"""


@dataclass
class _Subscriber:
    sub_id: int
    machine_id: Optional[str]
    q: "queue.Queue[Dict[str, Any]]"


def _default_max_subscribers() -> int:
    raw = os.environ.get("ELC_MAX_SSE_SUBSCRIBERS", "4").strip()
    try:
        val = int(raw)
        return max(1, val)
    except ValueError:
        return 4


class LiveEventBus:
    """執行緒安全的行程內 SSE 事件匯流排。"""

    def __init__(self, max_subscribers: Optional[int] = None) -> None:
        self._lock = threading.Lock()
        self._subscribers: Dict[int, _Subscriber] = {}
        self._next_id = 1
        self._max_subscribers = max_subscribers

    @property
    def max_subscribers(self) -> int:
        if self._max_subscribers is not None:
            return self._max_subscribers
        return _default_max_subscribers()

    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)

    def reset(self) -> None:
        """清空所有訂閱者（僅供單元測試隔離使用）。"""
        with self._lock:
            self._subscribers.clear()
            self._next_id = 1

    @contextmanager
    def subscribe(
        self, machine_id: Optional[str] = None
    ) -> Iterator["queue.Queue[Dict[str, Any]]"]:
        """註冊 SSE 訂閱者，確保離開時（含 GeneratorExit）釋放名額。"""
        q: "queue.Queue[Dict[str, Any]]" = queue.Queue(maxsize=64)
        with self._lock:
            if len(self._subscribers) >= self.max_subscribers:
                raise TooManySubscribersError(
                    f"SSE subscribers limit reached ({self.max_subscribers})"
                )
            sub_id = self._next_id
            self._next_id += 1
            self._subscribers[sub_id] = _Subscriber(
                sub_id=sub_id,
                machine_id=machine_id or None,
                q=q,
            )
        try:
            yield q
        finally:
            with self._lock:
                self._subscribers.pop(sub_id, None)

    def publish(
        self,
        event_type: str,
        payload: Optional[Dict[str, Any]] = None,
        *,
        machine_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """過濾非白名單欄位後推播事件至符合條件的訂閱者。"""
        raw: Dict[str, Any] = dict(payload or {})
        raw["event_type"] = event_type
        if "ts" not in raw or raw["ts"] is None:
            raw["ts"] = int(time.time())
        if machine_id is not None and "machine_id" not in raw:
            raw["machine_id"] = machine_id

        safe_event: Dict[str, Any] = {
            k: v for k, v in raw.items() if k in ALLOWED_SSE_FIELDS
        }
        target_machine = safe_event.get("machine_id")

        with self._lock:
            subs: List[_Subscriber] = list(self._subscribers.values())

        for sub in subs:
            if sub.machine_id and target_machine and sub.machine_id != target_machine:
                continue
            if sub.machine_id and not target_machine:
                continue
            try:
                sub.q.put_nowait(safe_event)
            except queue.Full:
                # 慢速消費者不阻塞發布者；丟棄最舊一筆再試一次
                try:
                    sub.q.get_nowait()
                    sub.q.put_nowait(safe_event)
                except (queue.Empty, queue.Full):
                    pass

        return safe_event


_BUS_SINGLETON: Optional[LiveEventBus] = None
_BUS_LOCK = threading.Lock()


def get_live_event_bus() -> LiveEventBus:
    """取得全域單例 LiveEventBus。"""
    global _BUS_SINGLETON
    if _BUS_SINGLETON is None:
        with _BUS_LOCK:
            if _BUS_SINGLETON is None:
                _BUS_SINGLETON = LiveEventBus()
    return _BUS_SINGLETON
