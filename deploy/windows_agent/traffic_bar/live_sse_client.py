"""純標準庫 Zero-PHI SSE 訂閱客戶端（Phase 42 Workstream B1）。"""

from __future__ import annotations

import json
import logging
import threading
from typing import Any, Callable, Dict, Iterable, Iterator, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

logger = logging.getLogger(__name__)


def parse_sse_lines(
    lines: Iterable[str | bytes],
) -> Iterator[Tuple[str, Dict[str, Any], Optional[int]]]:
    """解析 SSE 串流行，產出 (event_type, payload_dict, retry_ms)。

    遇到壞 JSON 或無法解析的資料列時安全略過，不崩潰、不印原始內容。
    """
    event_type = "message"
    data_lines: list[str] = []
    retry_ms: Optional[int] = None

    def _flush() -> Optional[Tuple[str, Dict[str, Any], Optional[int]]]:
        nonlocal event_type, data_lines, retry_ms
        if not data_lines:
            event_type = "message"
            retry_ms = None
            return None
        raw_data = "\n".join(data_lines)
        cur_event = event_type or "message"
        cur_retry = retry_ms
        event_type = "message"
        data_lines = []
        retry_ms = None
        try:
            parsed = json.loads(raw_data)
            if isinstance(parsed, dict):
                return (cur_event, parsed, cur_retry)
        except Exception:
            logger.debug("SSE payload JSON parse skipped")
        return None

    for raw_line in lines:
        if isinstance(raw_line, bytes):
            line = raw_line.decode("utf-8", errors="replace")
        else:
            line = raw_line
        line = line.rstrip("\r\n")

        if line == "":
            item = _flush()
            if item is not None:
                yield item
            continue

        if line.startswith(":"):
            continue

        if line.startswith("event:"):
            event_type = line[len("event:"):].strip() or "message"
        elif line.startswith("data:"):
            data_lines.append(line[len("data:"):].lstrip(" "))
        elif line.startswith("retry:"):
            val = line[len("retry:"):].strip()
            try:
                retry_ms = int(val)
            except ValueError:
                pass

    item = _flush()
    if item is not None:
        yield item


class LiveSSEClient:
    """背景執行緒訂閱 /api/live/events 的純標準庫 SSE 客戶端。"""

    def __init__(
        self,
        base_url: str,
        machine_id: str,
        on_event: Callable[[str, Dict[str, Any]], Any],
        *,
        mode: str = "live",
        read_timeout: float = 35.0,
        initial_backoff: float = 3.0,
        max_backoff: float = 60.0,
        stream_opener: Optional[Callable[[Request, float], Any]] = None,
        sleeper: Optional[Callable[[float], None]] = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.machine_id = machine_id
        self.on_event = on_event
        self.mode = mode
        self.read_timeout = max(30.0, float(read_timeout))
        self.initial_backoff = float(initial_backoff)
        self.max_backoff = float(max_backoff)
        self._stream_opener = stream_opener or self._default_opener
        self._sleeper = sleeper
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    @staticmethod
    def _default_opener(req: Request, timeout: float) -> Any:
        return urlopen(req, timeout=timeout)

    def build_url(self) -> str:
        return (
            f"{self.base_url}/api/live/events"
            f"?machine_id={quote(self.machine_id)}&mode={quote(self.mode)}"
        )

    def build_request(self) -> Request:
        return Request(
            self.build_url(),
            headers={
                "Accept": "text/event-stream",
                "Cache-Control": "no-cache",
                "User-Agent": "ElcTrafficBar/1.0",
            },
            method="GET",
        )

    def _sleep(self, seconds: float) -> None:
        if self._sleeper is not None:
            self._sleeper(seconds)
        else:
            self._stop_event.wait(seconds)

    def run_once(self) -> Tuple[bool, Optional[float]]:
        """執行單次 SSE 連線讀取，回傳 (是否需重連, 建議等待秒數)。"""
        req = self.build_request()
        try:
            with self._stream_opener(req, self.read_timeout) as resp:
                for event_type, payload, retry_ms in parse_sse_lines(resp):
                    if self._stop_event.is_set():
                        return (False, None)
                    try:
                        self.on_event(event_type, payload)
                    except Exception:
                        logger.debug("SSE on_event callback error")
                    if event_type == "reconnect":
                        wait_s = (retry_ms / 1000.0) if retry_ms else self.initial_backoff
                        return (True, wait_s)
            return (True, None)
        except HTTPError as exc:
            if exc.code == 503:
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                try:
                    wait_s = float(retry_after) if retry_after is not None else self.initial_backoff
                except ValueError:
                    wait_s = self.initial_backoff
                return (True, max(0.0, wait_s))
            return (True, None)
        except (URLError, TimeoutError, OSError):
            return (True, None)

    def run_loop(self) -> None:
        """持續訂閱直到 stop_event 被設定，斷線時執行指數退避。"""
        backoff = self.initial_backoff
        while not self._stop_event.is_set():
            should_reconnect, suggested_wait = self.run_once()
            if not should_reconnect or self._stop_event.is_set():
                break
            if suggested_wait is not None:
                wait_s = suggested_wait
                backoff = self.initial_backoff
            else:
                wait_s = backoff
                backoff = min(self.max_backoff, backoff * 2.0)
            self._sleep(wait_s)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self.run_loop,
            name="elc-live-sse",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)
