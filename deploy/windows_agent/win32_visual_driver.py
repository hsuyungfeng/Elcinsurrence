"""Win32 visual capture and input driver for opt-in Tier 2.5 HIS fallback.

Uses only Python standard library (ctypes) + Pillow (PIL.ImageGrab).
Security & Zero-PHI guarantees:
- Screenshots are captured strictly into in-memory io.BytesIO PNG buffers (never written to disk).
- Clipboard contents are saved before paste/readback and restored afterward.
- Raw SOAP text and readback strings are NEVER logged.
"""

from __future__ import annotations

import ctypes
import io
import logging
import struct
import sys
import time
import urllib.parse
from typing import Callable, Optional, Tuple

from elc_audit_engine.visual_fallback.handler import VisualFallbackHandler
from elc_audit_engine.visual_fallback.safety_gate import SafetyGate
from elc_audit_engine.visual_fallback.vlm_client import VisualVLMClient

logger = logging.getLogger("windows_agent.win32_visual_driver")

# Win32 constants
CF_TEXT = 1
CF_UNICODETEXT = 13
CF_LOCALE = 16
LCID_ZH_TW = 0x0404
GMEM_MOVEABLE = 0x0002
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
KEYEVENTF_KEYUP = 0x0002
VK_CONTROL = 0x11
VK_A = 0x41
VK_C = 0x43
VK_V = 0x56


def derive_vlm_base_url(server_url: str, explicit_vlm_url: str = "") -> str:
    """Derive http://<server-host>:8080/v1 from Elcinsurrence server_url when explicit URL is blank."""
    cleaned = (explicit_vlm_url or "").strip()
    if cleaned:
        return cleaned.rstrip("/")
    parsed = urllib.parse.urlparse((server_url or "").strip())
    host = parsed.hostname or "127.0.0.1"
    scheme = parsed.scheme if parsed.scheme in ("http", "https") else "http"
    return f"{scheme}://{host}:8080/v1"


def detect_windows_dpi_scale() -> float:
    """Detect Windows primary DPI scaling factor (e.g., 1.0, 1.25, 1.5); returns 1.0 on non-Windows."""
    if sys.platform != "win32":
        return 1.0
    try:
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        dpi = int(user32.GetDpiForSystem())
        if dpi > 0:
            return round(dpi / 96.0, 4)
    except Exception:
        pass
    return 1.0


class Win32WindowScreenshotter:
    """Captures the target HIS window (or primary screen fallback) into in-memory PNG bytes."""

    def __init__(
        self,
        grab_fn: Optional[Callable[[Optional[Tuple[int, int, int, int]]], object]] = None,
        window_rect_fn: Optional[Callable[[str], Optional[Tuple[int, int, int, int]]]] = None,
    ) -> None:
        self._grab_fn = grab_fn
        self._window_rect_fn = window_rect_fn
        self.last_origin: Tuple[int, int] = (0, 0)

    def _find_window_rect(self, app_name: str) -> Optional[Tuple[int, int, int, int]]:
        if self._window_rect_fn is not None:
            return self._window_rect_fn(app_name)
        if sys.platform != "win32":
            return None
        try:
            user32 = ctypes.windll.user32  # type: ignore[attr-defined]
            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            psapi = ctypes.windll.psapi  # type: ignore[attr-defined]
            kernel32.OpenProcess.argtypes = [ctypes.c_uint, ctypes.c_bool, ctypes.c_uint]
            kernel32.OpenProcess.restype = ctypes.c_void_p
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle.restype = ctypes.c_bool
            psapi.GetModuleBaseNameW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint]
            psapi.GetModuleBaseNameW.restype = ctypes.c_uint
            target_lower = (app_name or "").strip().lower()
            found: list[Tuple[int, int, int, int]] = []

            class RECT(ctypes.Structure):
                _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

            WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

            def _enum_cb(hwnd: int, _lparam: int) -> bool:
                if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                    return True
                pid = ctypes.c_ulong(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if not pid.value:
                    return True
                hproc = kernel32.OpenProcess(0x0410, False, pid.value)  # QUERY_INFORMATION | VM_READ
                if not hproc:
                    return True
                try:
                    buf = ctypes.create_unicode_buffer(260)
                    psapi.GetModuleBaseNameW(hproc, None, buf, 260)
                    exe = buf.value.lower()
                finally:
                    kernel32.CloseHandle(hproc)
                if target_lower and (exe == target_lower or target_lower in exe):
                    rect = RECT()
                    if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                        if rect.right > rect.left and rect.bottom > rect.top:
                            found.append((rect.left, rect.top, rect.right, rect.bottom))
                            return False
                return True

            user32.EnumWindows(WNDENUMPROC(_enum_cb), 0)
            return found[0] if found else None
        except Exception as exc:
            logger.debug("Window rect lookup fallback to full screen: %s", type(exc).__name__)
            return None

    def capture(self, app_name: str) -> bytes:
        bbox = self._find_window_rect(app_name)
        if bbox is not None:
            self.last_origin = (bbox[0], bbox[1])
        else:
            self.last_origin = (0, 0)

        if self._grab_fn is not None:
            img = self._grab_fn(bbox)
        else:
            from PIL import ImageGrab

            img = ImageGrab.grab(bbox=bbox)

        out = io.BytesIO()
        img.save(out, format="PNG")  # type: ignore[attr-defined]
        return out.getvalue()

    def capture_top_strip(self, app_name: str, crop_ratio: float = 0.22) -> bytes:
        """Capture only the top strip of the target HIS window into in-memory PNG bytes.

        Never falls back to full-screen capture to avoid photographing unrelated windows.
        """
        bbox = self._find_window_rect(app_name)
        if bbox is None:
            raise RuntimeError("HIS window not found")
        left, top, right, bottom = bbox
        height = bottom - top
        if right <= left or height <= 0:
            raise RuntimeError("HIS window not found")

        clamped_ratio = max(0.08, min(0.50, float(crop_ratio)))
        strip_bottom = top + max(1, int(height * clamped_ratio))
        strip_bbox = (left, top, right, strip_bottom)
        self.last_origin = (left, top)

        if self._grab_fn is not None:
            img = self._grab_fn(strip_bbox)
        else:
            from PIL import ImageGrab

            img = ImageGrab.grab(bbox=strip_bbox)

        out = io.BytesIO()
        img.save(out, format="PNG")  # type: ignore[attr-defined]
        return out.getvalue()


class Win32InputDriver:
    """Win32 ctypes click + clipboard paste + Ctrl+A/C readback with clipboard restoration."""

    def __init__(
        self,
        origin_getter: Optional[Callable[[], Tuple[int, int]]] = None,
        clipboard_get_fn: Optional[Callable[[], str]] = None,
        clipboard_set_fn: Optional[Callable[[str], None]] = None,
        click_fn: Optional[Callable[[int, int], None]] = None,
        hotkey_fn: Optional[Callable[[int, int], None]] = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self._origin_getter = origin_getter or (lambda: (0, 0))
        self._clipboard_get_fn = clipboard_get_fn
        self._clipboard_set_fn = clipboard_set_fn
        self._click_fn = click_fn
        self._hotkey_fn = hotkey_fn
        self._sleep_fn = sleep_fn

    @staticmethod
    def _configure_clipboard_api() -> Tuple[object, object]:
        """Configure 64-bit safe argtypes/restype for Win32 clipboard ctypes calls."""
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        user32.OpenClipboard.argtypes = [ctypes.c_void_p]
        user32.OpenClipboard.restype = ctypes.c_bool
        user32.CloseClipboard.argtypes = []
        user32.CloseClipboard.restype = ctypes.c_bool
        user32.EmptyClipboard.argtypes = []
        user32.EmptyClipboard.restype = ctypes.c_bool
        user32.GetClipboardData.argtypes = [ctypes.c_uint]
        user32.GetClipboardData.restype = ctypes.c_void_p
        user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
        user32.SetClipboardData.restype = ctypes.c_void_p
        kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalUnlock.restype = ctypes.c_bool
        return user32, kernel32

    def _get_clipboard(self) -> str:
        if self._clipboard_get_fn is not None:
            return self._clipboard_get_fn()
        if sys.platform != "win32":
            raise RuntimeError("Win32 clipboard unavailable on non-Windows platform")
        user32, kernel32 = self._configure_clipboard_api()
        if not user32.OpenClipboard(None):
            return ""
        try:
            handle = user32.GetClipboardData(CF_UNICODETEXT)
            if handle:
                ptr = kernel32.GlobalLock(handle)
                if ptr:
                    try:
                        return ctypes.wstring_at(ptr)
                    finally:
                        kernel32.GlobalUnlock(handle)
            ansi_handle = user32.GetClipboardData(CF_TEXT)
            if ansi_handle:
                ptr = kernel32.GlobalLock(ansi_handle)
                if ptr:
                    try:
                        return ctypes.string_at(ptr).decode("cp950", errors="replace")
                    finally:
                        kernel32.GlobalUnlock(ansi_handle)
            return ""
        finally:
            user32.CloseClipboard()

    def _set_clipboard(self, text: str) -> None:
        if self._clipboard_set_fn is not None:
            self._clipboard_set_fn(text)
            return
        if sys.platform != "win32":
            raise RuntimeError("Win32 clipboard unavailable on non-Windows platform")
        user32, kernel32 = self._configure_clipboard_api()
        # 舊版 Windows Edit 元件需要 CRLF (\r\n) 才能正常換行；將 CP950 缺字之破折號等轉為相容字元
        normalized = (
            text.replace("\r\n", "\n")
            .replace("\r", "\n")
            .replace("\u2014", "-")
            .replace("\u2013", "-")
            .replace("\n", "\r\n")
        )
        utf16_bytes = (normalized + "\x00").encode("utf-16-le")
        ansi_bytes = normalized.encode("cp950", errors="replace") + b"\x00"
        locale_bytes = struct.pack("<I", LCID_ZH_TW)

        def _alloc_and_set(fmt: int, data: bytes) -> None:
            hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
            if not hmem:
                raise RuntimeError("GlobalAlloc failed for clipboard")
            ptr = kernel32.GlobalLock(hmem)
            if not ptr:
                raise RuntimeError("GlobalLock failed for clipboard")
            try:
                ctypes.memmove(ptr, data, len(data))
            finally:
                kernel32.GlobalUnlock(hmem)
            user32.SetClipboardData(fmt, hmem)

        if not user32.OpenClipboard(None):
            raise RuntimeError("Failed to open Windows clipboard")
        try:
            user32.EmptyClipboard()
            # 同時寫入 Unicode + CP950 (Big5) + zh-TW Locale，讓展望 HIS 等非 Unicode 舊程式不亂碼
            _alloc_and_set(CF_UNICODETEXT, utf16_bytes)
            _alloc_and_set(CF_TEXT, ansi_bytes)
            _alloc_and_set(CF_LOCALE, locale_bytes)
        finally:
            user32.CloseClipboard()

    def _click_abs(self, abs_x: int, abs_y: int) -> None:
        if self._click_fn is not None:
            self._click_fn(abs_x, abs_y)
            return
        if sys.platform != "win32":
            raise RuntimeError("Win32 mouse click unavailable on non-Windows platform")
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        user32.SetCursorPos(int(abs_x), int(abs_y))
        user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)

    def _send_ctrl_key(self, vk_key: int) -> None:
        if self._hotkey_fn is not None:
            self._hotkey_fn(VK_CONTROL, vk_key)
            return
        if sys.platform != "win32":
            raise RuntimeError("Win32 keyboard input unavailable on non-Windows platform")
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        user32.keybd_event(VK_CONTROL, 0, 0, 0)
        user32.keybd_event(vk_key, 0, 0, 0)
        user32.keybd_event(vk_key, 0, KEYEVENTF_KEYUP, 0)
        user32.keybd_event(VK_CONTROL, 0, KEYEVENTF_KEYUP, 0)

    def click_and_paste(self, x: int, y: int, text: str) -> None:
        ox, oy = self._origin_getter()
        abs_x, abs_y = ox + int(x), oy + int(y)
        saved_clipboard = ""
        try:
            saved_clipboard = self._get_clipboard()
        except Exception:
            saved_clipboard = ""

        try:
            self._set_clipboard(text)
            self._click_abs(abs_x, abs_y)
            self._sleep_fn(0.20)
            self._send_ctrl_key(VK_A)
            self._sleep_fn(0.08)
            self._send_ctrl_key(VK_V)
            self._sleep_fn(0.15)
        finally:
            try:
                self._set_clipboard(saved_clipboard)
            except Exception:
                pass

    def readback_focused_field(self) -> str:
        saved_clipboard = ""
        try:
            saved_clipboard = self._get_clipboard()
        except Exception:
            saved_clipboard = ""

        try:
            self._set_clipboard("")
            self._send_ctrl_key(VK_A)
            self._sleep_fn(0.08)
            self._send_ctrl_key(VK_C)
            self._sleep_fn(0.15)
            return self._get_clipboard()
        finally:
            try:
                self._set_clipboard(saved_clipboard)
            except Exception:
                pass


def format_combined_soap(payload: dict) -> str:
    """Combine S/O/A/P fields into a single multi-line SOAP note for single-box HIS (e.g. Vision)."""
    soap = payload.get("soap") if isinstance(payload.get("soap"), dict) else {}
    parts = [
        ("S", soap.get("s") or soap.get("subjective") or payload.get("soap_s") or ""),
        ("O", soap.get("o") or soap.get("objective") or payload.get("soap_o") or ""),
        ("A", soap.get("a") or soap.get("assessment") or payload.get("soap_a") or ""),
        ("P", soap.get("p") or soap.get("plan") or payload.get("soap_p") or ""),
    ]
    blocks = []
    for label, text in parts:
        cleaned = str(text).strip()
        if cleaned:
            blocks.append(f"{label}:\n{cleaned}")
    if blocks:
        return "\n\n".join(blocks)
    fallback = payload.get("soap_text") or payload.get("text") or ""
    return str(fallback).strip()


def parse_combined_soap(text: str) -> dict[str, str]:
    """Parse single-box combined SOAP text back into {s, o, a, p} sections for backend persistence."""
    import re

    cleaned = (text or "").replace("\r\n", "\n").strip()
    if not cleaned:
        return {"s": "", "o": "", "a": "", "p": ""}

    sections: dict[str, list[str]] = {"s": [], "o": [], "a": [], "p": []}
    current_key: Optional[str] = None
    header_re = re.compile(r"^\s*([SOAPsoap])\s*[:：]\s*(.*)$")

    for line in cleaned.split("\n"):
        m = header_re.match(line)
        if m:
            current_key = m.group(1).lower()
            rest = m.group(2).strip()
            if rest:
                sections[current_key].append(rest)
        else:
            if current_key is None:
                current_key = "s"
            sections[current_key].append(line)

    return {k: "\n".join(v).strip() for k, v in sections.items()}


def build_win32_visual_fallback(
    server_url: str,
    vlm_base_url: str = "",
    vlm_model: str = "Qwen4-35B-A3B-UD-Q4_K_XL",
    dpi_scale: float = 0.0,
) -> VisualFallbackHandler:
    """Factory wiring Win32 capture/input + VisualVLMClient into VisualFallbackHandler."""
    resolved_url = derive_vlm_base_url(server_url, vlm_base_url)
    effective_dpi = dpi_scale if dpi_scale > 0 else detect_windows_dpi_scale()
    screenshotter = Win32WindowScreenshotter()
    input_driver = Win32InputDriver(origin_getter=lambda: screenshotter.last_origin)
    vlm_client = VisualVLMClient(base_url=resolved_url, model=vlm_model)
    return VisualFallbackHandler(
        vlm_client=vlm_client,
        screenshot_fn=screenshotter.capture,
        input_driver=input_driver,
        safety_gate=SafetyGate(),
        dpi_scale=effective_dpi,
    )
