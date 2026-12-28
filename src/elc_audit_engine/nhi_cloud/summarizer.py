"""健保雲端病歷 1 年疾病摘要產生器（單一背景 Worker 佇列 ＋ 本機 8080 LLM ＋ 規則降級）。

僅使用 Python 標準庫 urllib，零新增第三方依賴。
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, Optional, Tuple

logger = logging.getLogger("elc_audit_engine.nhi_cloud.summarizer")

DEFAULT_LLM_BASE_URL = "http://127.0.0.1:8080"
FALLBACK_MODEL_NAME = "Qwen4-35B"

_SYSTEM_PROMPT = (
    "你是台灣診所臨床輔助摘要助手。請根據提供的近一年健保雲端病歷資料，"
    "以繁體中文產出四段結構化摘要，語氣精簡專業、直接可供醫師看診掃讀：\n"
    "1. 近一年主要慢性病與就醫脈絡\n"
    "2. 關鍵異常檢驗與檢查趨勢\n"
    "3. 跨院用藥重點與重複／交互作用提醒\n"
    "4. 本次看診注意要點\n"
    "請勿輸出任何病患姓名、身分證字號或出生年月日。"
)


def _resolve_model_name(base_url: str, timeout: float = 3.0) -> str:
    env_model = os.environ.get("ELC_LOCAL_LLM_MODEL", "").strip()
    if env_model:
        return env_model
    url = f"{base_url.rstrip('/')}/v1/models"
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        items = data.get("data") or []
        if items and isinstance(items[0], dict) and items[0].get("id"):
            return str(items[0]["id"])
    except Exception:
        pass
    return FALLBACK_MODEL_NAME


def _build_rule_fallback_summary(records: Dict[str, Any]) -> str:
    """當本機 8080 LLM 離線或逾時時，產出規則式繁中四段摘要。"""
    diagnoses = records.get("diagnoses") or records.get("diagnosis") or []
    meds = records.get("medications") or records.get("meds") or []
    labs = records.get("labs") or records.get("lab_results") or []
    visits = records.get("visits") or []

    def _fmt_list(items: Any, limit: int = 8) -> str:
        if isinstance(items, str):
            return items.strip() or "（無資料）"
        if not isinstance(items, list) or not items:
            return "（無資料）"
        parts = []
        for it in items[:limit]:
            if isinstance(it, dict):
                parts.append(str(it.get("name") or it.get("item") or it.get("code") or json.dumps(it, ensure_ascii=False)))
            else:
                parts.append(str(it))
        return "、".join(parts)

    visit_note = f"近一年就醫紀錄 {len(visits)} 筆。" if isinstance(visits, list) and visits else "尚無詳細就醫次數資料。"
    return (
        "（離線規則式摘要：本機 8080 LLM 暫不可用）\n"
        f"1. 近一年主要慢性病與就醫脈絡：{visit_note} 主要診斷：{_fmt_list(diagnoses)}\n"
        f"2. 關鍵異常檢驗與檢查趨勢：{_fmt_list(labs)}\n"
        f"3. 跨院用藥重點與重複／交互作用提醒：{_fmt_list(meds)}\n"
        "4. 本次看診注意要點：建議確認近期用藥遵從性與異常檢驗追蹤項目。"
    )


def summarize_cloud_emr(
    records: Dict[str, Any],
    *,
    base_url: Optional[str] = None,
    timeout: float = 30.0,
) -> Tuple[str, str, str]:
    """呼叫本機 8080 LLM 產出 1 年疾病摘要；失敗自動降級規則摘要。

    回傳：(summary_text, summary_source, summary_status)
    - 成功：("...", "local_llm", "ready")
    - 降級：("...", "fallback_rule", "fallback")
    """
    llm_base = (base_url or os.environ.get("ELC_LOCAL_LLM_BASE_URL") or DEFAULT_LLM_BASE_URL).rstrip("/")
    model = _resolve_model_name(llm_base)
    user_content = json.dumps(records or {}, ensure_ascii=False)[:12000]

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": f"近一年雲端病歷結構化資料：\n{user_content}"},
        ],
        "temperature": 0.2,
        "top_p": 0.85,
        "repeat_penalty": 1.08,
        "max_tokens": 900,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    req = urllib.request.Request(
        f"{llm_base}/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        choices = data.get("choices") or []
        text = ""
        if choices and isinstance(choices[0], dict):
            msg = choices[0].get("message") or {}
            text = str(msg.get("content") or "").strip()
        if text:
            return text, "local_llm", "ready"
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        logger.warning("local LLM summarize fallback triggered: %s", type(exc).__name__)
    except Exception as exc:
        logger.warning("local LLM summarize unexpected fallback: %s", type(exc).__name__)

    return _build_rule_fallback_summary(records or {}), "fallback_rule", "fallback"


class NhiCloudSummaryWorker:
    """單一背景 worker 佇列（max_workers=1），避免多台電腦同時掛號搶佔本機 8080。"""

    def __init__(
        self,
        store: Any,
        summarizer: Callable[[Dict[str, Any]], Tuple[str, str, str]] = summarize_cloud_emr,
    ) -> None:
        self.store = store
        self.summarizer = summarizer
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="nhi-cloud-summary")

    def enqueue(self, snapshot_id: str, records: Dict[str, Any]) -> None:
        self._executor.submit(self._run_one, snapshot_id, records)

    def _run_one(self, snapshot_id: str, records: Dict[str, Any]) -> None:
        try:
            text, source, status = self.summarizer(records)
            self.store.update_summary(
                snapshot_id,
                summary_text=text,
                summary_source=source,
                summary_status=status,
            )
            logger.info("nhi_cloud summary done snapshot_id=%s source=%s status=%s", snapshot_id, source, status)
        except Exception as exc:
            logger.warning("nhi_cloud summary failed snapshot_id=%s err=%s", snapshot_id, type(exc).__name__)
            self.store.update_summary(
                snapshot_id,
                summary_text="摘要產生失敗，請稍後重試。",
                summary_source="fallback_rule",
                summary_status="failed",
            )

    def shutdown(self, wait: bool = False) -> None:
        self._executor.shutdown(wait=wait)
