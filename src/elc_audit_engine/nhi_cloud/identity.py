"""病患識別正規化、HMAC-SHA256 盲索引與隔離式金鑰載入。

設計原則：
- Zero PHI：日誌與回傳摘要絕不輸出明文姓名、身分證字號、生日。
- 金鑰隔離：HMAC 金鑰與 Extension Token 存放於 ~/.config/elc_audit_engine/nhi_cloud.secrets.json
  (目錄 0700、檔案 0600) 或環境變數，絕不置於 data/db/ 或 repo 內。
"""

from __future__ import annotations

import datetime
import hashlib
import hmac
import json
import os
import re
import secrets
import unicodedata
from pathlib import Path
from typing import Any, Dict, Optional

_TW_NATIONAL_ID_RE = re.compile(r"^[A-Z][1289]\d{8}$")
_TW_RESIDENT_ID_RE = re.compile(r"^[A-Z]{2}\d{8}$")
_WS_RE = re.compile(r"\s+")
_DATE_SPLIT_RE = re.compile(r"^(\d{2,4})[-/.](\d{1,2})[-/.](\d{1,2})$")
_DATE_DIGITS_8_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})$")
_DATE_DIGITS_7_RE = re.compile(r"^(\d{3})(\d{2})(\d{2})$")
_DATE_DIGITS_6_RE = re.compile(r"^(\d{2})(\d{2})(\d{2})$")

DEFAULT_SECRETS_PATH = Path.home() / ".config" / "elc_audit_engine" / "nhi_cloud.secrets.json"


def normalize_name(raw: Optional[str]) -> str:
    """Unicode NFKC 正規化並移除所有全形／半形空白。"""
    if not raw or not isinstance(raw, str):
        return ""
    text = unicodedata.normalize("NFKC", raw)
    return _WS_RE.sub("", text).strip()


def normalize_national_id(raw: Optional[str]) -> str:
    """正規化並驗證台灣身分證字號或舊／新式居留證號。不合法則回傳空字串。"""
    if not raw or not isinstance(raw, str):
        return ""
    text = unicodedata.normalize("NFKC", raw)
    cleaned = _WS_RE.sub("", text).upper()
    if _TW_NATIONAL_ID_RE.match(cleaned) or _TW_RESIDENT_ID_RE.match(cleaned):
        return cleaned
    return ""


def normalize_dob(raw: Optional[str]) -> Optional[str]:
    """正規化出生年月日為 YYYY-MM-DD（支援民國年與西元年）。

    規則：
    - 4 位數年份（1900 <= y <= 2100）視為西元年。
    - 2 或 3 位數年份（1 <= y <= 200）視為民國年，一律 y + 1911 轉西元年。
    - 支援 '-', '/', '.' 分隔或純數字 YYYYMMDD / YYYMMDD / YYMMDD。
    - 以 datetime.date 驗證合法日曆日期；不合法回傳 None。
    """
    if not raw or not isinstance(raw, str):
        return None
    text = unicodedata.normalize("NFKC", raw).strip()
    text = text.replace("年", "-").replace("月", "-").replace("日", "")
    text = _WS_RE.sub("", text)
    if text.startswith("民國"):
        text = text[2:]

    y_str = m_str = d_str = None
    m = _DATE_SPLIT_RE.match(text)
    if m:
        y_str, m_str, d_str = m.groups()
    elif _DATE_DIGITS_8_RE.match(text):
        y_str, m_str, d_str = _DATE_DIGITS_8_RE.match(text).groups()  # type: ignore[union-attr]
    elif _DATE_DIGITS_7_RE.match(text):
        y_str, m_str, d_str = _DATE_DIGITS_7_RE.match(text).groups()  # type: ignore[union-attr]
    elif _DATE_DIGITS_6_RE.match(text):
        y_str, m_str, d_str = _DATE_DIGITS_6_RE.match(text).groups()  # type: ignore[union-attr]
    else:
        return None

    year = int(y_str)
    month = int(m_str)
    day = int(d_str)

    if len(y_str) == 4:
        if not (1900 <= year <= 2100):
            return None
    elif len(y_str) in (2, 3):
        if not (1 <= year <= 200):
            return None
        year += 1911
    else:
        return None

    try:
        dt = datetime.date(year, month, day)
    except ValueError:
        return None
    return dt.isoformat()


def load_or_create_secrets(secrets_path: Optional[Path] = None) -> Dict[str, str]:
    """載入或建立隔離式 HMAC 金鑰與 Extension Token。

    優先順序：
    1. 環境變數 ELC_NHI_CLOUD_HMAC_KEY 與 ELC_NHI_CLOUD_EXTENSION_TOKEN
    2. ~/.config/elc_audit_engine/nhi_cloud.secrets.json (0600)
    """
    env_hmac = os.environ.get("ELC_NHI_CLOUD_HMAC_KEY", "").strip()
    env_token = os.environ.get("ELC_NHI_CLOUD_EXTENSION_TOKEN", "").strip()
    if env_hmac and env_token:
        return {"hmac_key": env_hmac, "extension_token": env_token}

    path = Path(secrets_path) if secrets_path else DEFAULT_SECRETS_PATH
    data: Dict[str, Any] = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = {}

    hmac_key = env_hmac or str(data.get("hmac_key") or "").strip()
    extension_token = env_token or str(data.get("extension_token") or "").strip()
    changed = False
    if not hmac_key:
        hmac_key = secrets.token_hex(32)
        changed = True
    if not extension_token:
        extension_token = secrets.token_urlsafe(32)
        changed = True

    if changed and (not env_hmac or not env_token):
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
        payload = {"hmac_key": hmac_key, "extension_token": extension_token}
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    return {"hmac_key": hmac_key, "extension_token": extension_token}


def _hmac_field(prefix: str, value: str, hmac_key: str) -> str:
    if not value:
        return ""
    msg = f"{prefix}:{value}".encode("utf-8")
    return hmac.new(hmac_key.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def compute_identity_hmacs(
    name: Optional[str],
    national_id: Optional[str],
    dob: Optional[str],
    hmac_key: str,
) -> Dict[str, str]:
    """對正規化後的非空欄位計算帶 domain prefix 的 HMAC-SHA256 盲索引。"""
    n_name = normalize_name(name)
    n_id = normalize_national_id(national_id)
    n_dob = normalize_dob(dob) or ""
    return {
        "name_hmac": _hmac_field("name", n_name, hmac_key),
        "id_hmac": _hmac_field("id", n_id, hmac_key),
        "dob_hmac": _hmac_field("dob", n_dob, hmac_key),
    }


def mask_display(
    name: Optional[str],
    national_id: Optional[str],
    dob: Optional[str],
) -> str:
    """產出無完整個資之遮罩顯示標籤，例如：王○明｜A123***789｜1980-05-**。"""
    n_name = normalize_name(name)
    if len(n_name) >= 3:
        m_name = f"{n_name[0]}{'○' * (len(n_name) - 2)}{n_name[-1]}"
    elif len(n_name) == 2:
        m_name = f"{n_name[0]}○"
    elif len(n_name) == 1:
        m_name = "○"
    else:
        m_name = "未提供"

    n_id = normalize_national_id(national_id)
    if len(n_id) >= 10:
        m_id = f"{n_id[:4]}***{n_id[-3:]}"
    else:
        m_id = "未提供"

    n_dob = normalize_dob(dob)
    if n_dob:
        m_dob = f"{n_dob[:7]}-**"
    else:
        m_dob = "未提供"

    return f"{m_name}｜{m_id}｜{m_dob}"
