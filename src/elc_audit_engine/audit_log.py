"""存取審計日誌（Phase 9-01：誰在何時存取了什麼端點，零 PHI）。

**禁止記錄的欄位**（一律拋 `AuditFieldError`，絕不靜默剔除）：

- SOAP 全文（`soap`／`soap_text`）
- 病歷號（`record_no`）
- 患者姓名（`patient_name`）
- 身分證號（`id_number`）
- 出生日期（`birth_date`）

理由：審計的目的是「誰在何時存取了哪個端點、結果狀態碼為何」——這是
**存取行為**的紀錄，不是病歷內容的複製。若日誌本身夾帶 PHI，日誌檔案
就成了一個新的洩漏面，與既有 PHI 防護原則（D2／P0-3：個資不出本機、
輸出檔案一律走白名單檢查）背道而馳。

企圖寫入禁止欄位或超長字串時**明確拋錯**而非靜默剔除欄位：靜默剔除會
讓呼叫端誤以為記錄已完整寫入，這與本專案「系統故障必須與業務結論可
區分」的同源原則相符——記錄失敗（含「內容不合規」）必須是呼叫端可見
的錯誤，而不是一個看似成功、實際上少了東西的日誌列。
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from config.settings import AUDIT_LOG_PATH

_logger = logging.getLogger(__name__)

#: 禁止出現在 `detail` 鍵中的欄位——皆為 PHI 或近似 PHI 的識別資訊。
_FORBIDDEN_KEYS = frozenset(
    {"soap", "soap_text", "record_no", "patient_name", "id_number", "birth_date"}
)

#: `detail` 內字串值長度上限。長字串是 PHI 夾帶的主要途徑（例如整段
#: SOAP 文字塞進一個非禁止鍵名裡）；審計只需要識別碼層級的資料，
#: 正常值（醫令代碼、caller_id 等）都遠短於此門檻。
_MAX_DETAIL_STR_LEN = 100


#: 舊式外來人口居留證號（2 英 + 8 數）僅於明確病患路徑前綴下觸發，避開健保藥品代碼。
_PATIENT_PATH_PREFIX_SEG_RE = re.compile(
    r"(/api/(?:vault|clinic-assist/handoffs/patient|soap/cases)/)([^/?&\s\"']+)"
)
_PATIENT_PATH_OLD_ARC_RE = re.compile(
    r"(/api/(?:vault|clinic-assist/handoffs/patient|soap/cases)/)"
    r"([A-Za-z][A-Da-d]\d{8})(?![A-Za-z0-9])"
)
#: 全域通用：台灣國民身分證字號與新式外來人口統一證號（第 2 碼為 1/2/8/9）。
_ROC_ID_RE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z][1289]\d{8}(?![A-Za-z0-9])")
_ASCII_ALNUM_PCT_RE = re.compile(r"%([0-9A-Fa-f]{2})")
_SEGMENT_SPLIT_RE = re.compile(r"([/?&=\s\"']+)")
_REDACTED_TOKEN_RE = re.compile(r"redacted:[0-9a-f]{12}")

_FALLBACK_PROCESS_SECRET: bytes | None = None


class AuditFieldError(ValueError):
    """企圖寫入禁止欄位或超長字串到審計日誌時拋出。"""


def _decode_ascii_alnum_pct(text: str) -> str:
    """僅將 ASCII 英數字（0-9, A-Z, a-z）之百分號編碼還原於暫存字串供比對。"""

    def _repl(match: re.Match[str]) -> str:
        ch = chr(int(match.group(1), 16))
        if ch.isascii() and ch.isalnum():
            return ch
        return match.group(0)

    return _ASCII_ALNUM_PCT_RE.sub(_repl, text)


def _get_redaction_secret() -> bytes:
    """取得 keyed HMAC-SHA256 脫敏金鑰（優先序：環境變數 > 金鑰檔 > 行程隨機金鑰）。"""
    global _FALLBACK_PROCESS_SECRET

    env_secret = os.environ.get("ELC_AUDIT_REDACTION_SECRET", "")
    if env_secret:
        return env_secret.encode("utf-8")

    key_file_env = os.environ.get("ELC_AUDIT_REDACTION_KEY_FILE", "").strip()
    key_path = (
        Path(key_file_env)
        if key_file_env
        else (Path.home() / ".config" / "elc-audit-engine" / "audit-redaction.key")
    )

    try:
        if key_path.is_file():
            content = key_path.read_text(encoding="utf-8").strip()
            if content:
                return content.encode("utf-8")

        key_path.parent.mkdir(parents=True, exist_ok=True)
        raw_key = secrets.token_hex(32)
        fd, tmp_name = tempfile.mkstemp(
            prefix=".audit-redaction-", suffix=".tmp", dir=str(key_path.parent)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(raw_key + "\n")
            os.chmod(tmp_name, 0o600)
            os.replace(tmp_name, key_path)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise
        return raw_key.encode("utf-8")
    except OSError as exc:
        if _FALLBACK_PROCESS_SECRET is None:
            _FALLBACK_PROCESS_SECRET = secrets.token_bytes(32)
            _logger.warning(
                "無法讀寫審計脫敏金鑰檔（%s），降級為行程內隨機金鑰：%s",
                key_path,
                exc,
            )
        return _FALLBACK_PROCESS_SECRET


def _redact_id_token(token: str, secret: bytes | None = None) -> str:
    """以 keyed HMAC-SHA256 將識別碼轉為不可逆且同案可關聯之 redacted:<12hex>。"""
    key = secret if secret is not None else _get_redaction_secret()
    digest = hmac.new(
        key,
        b"elc-audit-id-v1:" + token.upper().encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()[:12]
    return f"redacted:{digest}"


def sanitize_audit_text(text: str) -> str:
    """對審計／日誌文字執行 ROC ID 脫敏，避開健保藥品代碼與無關百分號段。"""
    if not text:
        return text

    secret = _get_redaction_secret()

    def _replace_patient_old_arc(match: re.Match[str]) -> str:
        prefix, seg = match.group(1), match.group(2)
        decoded_seg = _decode_ascii_alnum_pct(seg)
        candidate = prefix + decoded_seg
        if _PATIENT_PATH_OLD_ARC_RE.match(candidate):
            return _PATIENT_PATH_OLD_ARC_RE.sub(
                lambda m: m.group(1) + _redact_id_token(m.group(2), secret),
                candidate,
                count=1,
            )
        return match.group(0)

    intermediate = _PATIENT_PATH_PREFIX_SEG_RE.sub(_replace_patient_old_arc, text)

    parts = _SEGMENT_SPLIT_RE.split(intermediate)
    out_parts: list[str] = []
    for idx, part in enumerate(parts):
        if idx % 2 == 1 or not part:
            out_parts.append(part)
            continue
        decoded = _decode_ascii_alnum_pct(part)
        if _ROC_ID_RE.search(decoded):
            out_parts.append(
                _ROC_ID_RE.sub(lambda m: _redact_id_token(m.group(0), secret), decoded)
            )
        else:
            out_parts.append(part)
    return "".join(out_parts)


def sanitize_audit_path(path: str) -> str:
    """對 HTTP 請求路徑執行 ROC ID 脫敏。"""
    return sanitize_audit_text(path)


def record_access(
    *,
    caller_id: str,
    method: str,
    path: str,
    status: int,
    detail: dict | None = None,
    log_path: str | None = None,
) -> str:
    """寫入一列存取審計紀錄（JSON Lines，附加寫入，UTC 時間戳）。

    Args:
        caller_id: 呼叫方識別（來自 `auth.resolve_caller`，或
            `"anonymous"` 表示未認證/豁免端點）。
        method: HTTP 方法（如 `GET`／`POST`）。
        path: 請求路徑。
        status: HTTP 回應狀態碼。
        detail: 額外的識別碼層級資訊（如醫令代碼）；**不得**含
            `_FORBIDDEN_KEYS` 中任一鍵，字串值長度不得超過
            `_MAX_DETAIL_STR_LEN`。
        log_path: 覆寫預設寫入路徑（測試用）；None 時用
            `config.settings.AUDIT_LOG_PATH`。

    Returns:
        寫入的那一列 JSON 字串（不含結尾換行），供測試與呼叫端斷言。

    Raises:
        AuditFieldError: `detail` 含禁止欄位或字串值過長。
        OSError: 寫檔失敗（目錄不可建立、權限不足等）；記錄 application
            log 後重新拋出，呼叫端自行決定是否阻斷（不吞例外，
            避免審計失敗卻無痕）。
    """
    detail = detail or {}
    for key, value in detail.items():
        if key in _FORBIDDEN_KEYS:
            raise AuditFieldError(
                f"審計日誌禁止記錄欄位 {key!r}（PHI 或近似 PHI，見模組 docstring 白名單原則）"
            )
        if isinstance(value, str) and len(value) > _MAX_DETAIL_STR_LEN:
            raise AuditFieldError(
                f"審計日誌欄位 {key!r} 字串長度 {len(value)} 超過上限 "
                f"{_MAX_DETAIL_STR_LEN}（長字串是 PHI 夾帶的主要途徑）"
            )

    safe_detail = {
        k: (sanitize_audit_text(v) if isinstance(v, str) else v)
        for k, v in detail.items()
    }
    entry = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "caller_id": caller_id,
        "method": method,
        "path": sanitize_audit_path(path),
        "status": status,
        "detail": safe_detail,
    }
    line = json.dumps(entry, ensure_ascii=False)

    target = log_path if log_path is not None else AUDIT_LOG_PATH
    try:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError as exc:
        _logger.error("寫入審計日誌失敗（path=%s）：%s", target, exc)
        raise

    return line


def read_entries(log_path: str) -> list[dict]:
    """讀回 JSON Lines 審計日誌，逐列解析為 dict。

    Args:
        log_path: 日誌檔路徑。

    Returns:
        依寫入順序排列的 dict 列表；檔案不存在時回傳空 list。
    """
    if not os.path.isfile(log_path):
        return []
    entries: list[dict] = []
    with open(log_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            entries.append(json.loads(line))
    return entries


def sanitize_log_file(log_path: str | Path) -> dict[str, int | str]:
    """串流式、冪等、原子替換日誌檔中的明文 ROC ID（零 PHI 輸出）。"""
    p = Path(log_path)
    if not p.is_file():
        raise FileNotFoundError(f"日誌檔不存在：{p}")

    orig_mode = os.stat(p).st_mode & 0o777
    lines_total = 0
    lines_redacted = 0
    tokens_redacted = 0

    fd, tmp_name = tempfile.mkstemp(prefix=f".{p.name}.", suffix=".tmp", dir=str(p.parent))
    try:
        with open(p, encoding="utf-8") as src, os.fdopen(fd, "w", encoding="utf-8") as dst:
            for raw_line in src:
                lines_total += 1
                if raw_line.endswith("\r\n"):
                    body, eol = raw_line[:-2], "\r\n"
                elif raw_line.endswith("\n"):
                    body, eol = raw_line[:-1], "\n"
                else:
                    body, eol = raw_line, ""

                stripped = body.lstrip()
                new_body: str
                if stripped.startswith("{"):
                    try:
                        obj = json.loads(body)
                    except json.JSONDecodeError:
                        obj = None
                    if isinstance(obj, dict):
                        if isinstance(obj.get("path"), str):
                            obj["path"] = sanitize_audit_path(obj["path"])
                        if isinstance(obj.get("detail"), dict):
                            obj["detail"] = {
                                k: (sanitize_audit_text(v) if isinstance(v, str) else v)
                                for k, v in obj["detail"].items()
                            }
                        new_body = sanitize_audit_text(json.dumps(obj, ensure_ascii=False))
                    else:
                        new_body = sanitize_audit_text(body)
                else:
                    new_body = sanitize_audit_text(body)

                if new_body != body:
                    lines_redacted += 1
                    before_cnt = len(_REDACTED_TOKEN_RE.findall(body))
                    after_cnt = len(_REDACTED_TOKEN_RE.findall(new_body))
                    tokens_redacted += max(0, after_cnt - before_cnt)

                dst.write(new_body + eol)

        os.chmod(tmp_name, orig_mode)
        os.replace(tmp_name, p)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise

    return {
        "path": str(p),
        "lines_total": lines_total,
        "lines_redacted": lines_redacted,
        "tokens_redacted": tokens_redacted,
    }


def main(argv: list[str] | None = None) -> int:
    """審計日誌維護 CLI 入口（僅輸出統計摘要，嚴禁輸出 PHI 明文）。"""
    parser = argparse.ArgumentParser(
        prog="python -m elc_audit_engine.audit_log",
        description="審計與存取日誌維護工具（Phase 44）",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    p_san = sub.add_parser("sanitize-file", help="原地原子脫敏既有日誌檔")
    p_san.add_argument("paths", nargs="+", help="日誌檔路徑列表")

    args = parser.parse_args(argv)
    if args.command == "sanitize-file":
        results = [sanitize_log_file(path) for path in args.paths]
        print(json.dumps(results, ensure_ascii=False))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
