"""Streaming RIL (Reduced Instruction Language) parser for lightweight visual fallback.

Zero external dependencies. Never logs or returns raw malformed text to prevent
SOAP / PHI leakage into logs.
"""

from __future__ import annotations

import logging
import re
from typing import Any, List, Tuple

logger = logging.getLogger(__name__)

OPEN_GUILLEMET = "«"
CLOSE_GUILLEMET = "»"

_CLICK_RE = re.compile(r"^click!(-?\d+),(-?\d+)$")
_TYPE_RE = re.compile(r'^type!"([\s\S]*)"$')
_KEY_RE = re.compile(r"^key!([a-zA-Z0-9_+-]+)$")
_HOTKEY_RE = re.compile(r"^hotkey!([a-zA-Z0-9_+]+)$")

RILToken = Tuple[str, Any]


def _parse_single_token(body: str) -> RILToken:
    stripped = body.strip()
    if stripped == "done":
        return ("done", None)

    m = _CLICK_RE.match(stripped)
    if m:
        return ("click", (int(m.group(1)), int(m.group(2))))

    m = _TYPE_RE.match(stripped)
    if m:
        return ("type", m.group(1))

    m = _KEY_RE.match(stripped)
    if m:
        return ("key", m.group(1).lower())

    m = _HOTKEY_RE.match(stripped)
    if m:
        return ("hotkey", m.group(1).lower())

    # Zero-PHI: never include raw token content in error metadata or logs
    logger.warning("RIL parse error: invalid token (length=%d)", len(body))
    return ("bad", {"error": "invalid_ril_syntax", "length": len(body)})


class RILReader:
    """Streaming state-machine reader for «...» RIL instruction tokens."""

    def __init__(self) -> None:
        self._buffer: str = ""

    def feed(self, chunk: str) -> List[RILToken]:
        """Feed a streaming text chunk and return all completed RIL tokens."""
        if not chunk:
            return []
        self._buffer += chunk
        tokens: List[RILToken] = []

        while True:
            start = self._buffer.find(OPEN_GUILLEMET)
            if start == -1:
                # Discard stray text without logging it (Zero-PHI)
                if self._buffer.strip():
                    self._buffer = ""
                break

            end = self._buffer.find(CLOSE_GUILLEMET, start + 1)
            if end == -1:
                # Incomplete token; keep from opening guillemet onward
                self._buffer = self._buffer[start:]
                break

            body = self._buffer[start + 1 : end]
            self._buffer = self._buffer[end + 1 :]
            tokens.append(_parse_single_token(body))

        return tokens

    def flush(self) -> List[RILToken]:
        """Flush remaining buffer at end of stream; unclosed tokens become bad."""
        if not self._buffer:
            return []
        rem = self._buffer
        self._buffer = ""
        if OPEN_GUILLEMET in rem:
            logger.warning("RIL parse error: unclosed token (length=%d)", len(rem))
            return [("bad", {"error": "unclosed_ril_token", "length": len(rem)})]
        return []
