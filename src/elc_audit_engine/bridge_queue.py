"""雲端與地端 Local Agent 橋接任務佇列（Phase 21-03，Phase 22-01 可靠性強化）。

任務（Job）以 CaseStore 的 kind='bridge' 紀錄保存（持久化、與案件庫同一交易來源），狀態機：

    PENDING ──claim──▶ SENDING ──SUCCESS（終態）
       ▲                  │
       │                  ├── 回報 FAILED，且 retry_count < max_retries ──▶ PENDING（重新排隊）
       │                  ├── 回報 FAILED，且 retry_count >= max_retries ──▶ FAILED_PERMANENT（終態）
       └── 租約逾時回收 ───┘（同上規則：未超過上限回 PENDING，超過上限為 FAILED_PERMANENT）

Phase 22-01 強化重點：
- 待送清單改在 SQL 層以 `json_extract(payload_json, '$.status')` 篩選與分頁，不再掃描最舊的
  1000 筆（P1-1）。歷史紀錄再多，較新的 PENDING 任務也不會被靜默丟棄。
- 進入 SENDING 時記錄 `lease_started_at` 與 `lease_timeout_sec`（預設 900 秒）。租約逾時的
  任務於下次輪詢時自動回收，讓重啟後的地端 Agent 能重新認領（P1-2）。
- `retry_count` 與 `max_retries`（預設 3）限制重試次數，超過上限即永久失敗，不再重複派發。
- 所有狀態變更皆為 Compare-And-Swap：比對 status 與 lease_started_at 未被改動才寫入，
  競態下只有一方成功，另一方收到 `BridgeConflictError`（對應 HTTP 409）（P1-2）。

本模組不呼叫健保 DLL；實際傳輸與簽章由地端 Agent 負責。
"""

from __future__ import annotations

import logging
import re
from typing import Any
import uuid
from datetime import UTC, datetime, timedelta

from elc_audit_engine.case_store import DuplicateCaseError, _UNSET_MACHINE

logger = logging.getLogger(__name__)

_JOB_ID_RE = re.compile(r"^[0-9a-f]{32}$")

BRIDGE_KIND = "bridge"

# 健保作業種類代號（電子抽審.md §四）與跨引擎擴展代碼。
S_TYPE_CODES: dict[str, str] = {
    "15": "費用抽審 XML 批次上傳",
    "00": "專業審查病歷影像",
    "07": "醫療費用電子申復資料",
    "09": "申復預檢",
    "HIS_PUSH": "HIS 門診病歷自動回填 (agent-desktop)",
    "WB_EXTRACT_MED": "健保雲端藥歷預讀 (WebBrain)",
    "WB_UI_VERIFY": "工作台端到端自動化驗證 (WebBrain)",
}

STATUS_PENDING = "PENDING"
STATUS_SENDING = "SENDING"
STATUS_SUCCESS = "SUCCESS"
STATUS_FAILED = "FAILED"
# 重試次數用盡後的終態；不再出現在待送清單中。
STATUS_FAILED_PERMANENT = "FAILED_PERMANENT"
# WR-09：HIS 已寫入但讀回驗證不符（結果未知）。終態、不自動重送，避免重複寫入同一 HIS 紀錄，
# 須由人工於 HIS 核對後處理。
STATUS_NEEDS_REVIEW = "NEEDS_REVIEW"

# 租約預設 15 分鐘；超過即視為地端 Agent 已當機，任務可被回收重派。
DEFAULT_LEASE_TIMEOUT_SEC = 900
# 單一任務最多嘗試次數（含首次）上限的預設值，超過即永久失敗。
DEFAULT_MAX_RETRIES = 3

# 地端 Agent 可主動回報的轉換；PENDING→SENDING 為認領，SENDING→PENDING 僅能由系統回收。
_TRANSITIONS: dict[str, frozenset[str]] = {
    STATUS_PENDING: frozenset({STATUS_SENDING}),
    STATUS_SENDING: frozenset({STATUS_SUCCESS, STATUS_FAILED, STATUS_NEEDS_REVIEW}),
}

_NHI_STATUS_RE = re.compile(r"^[A-Z]\d{2}$")


class BridgeValidationError(ValueError):
    """任務參數不合規（作業代號、目標、NHI_Query 格式）→ 422。"""


class BridgeConflictError(ValueError):
    """狀態轉換不被允許，或 CAS 比對失敗（併發改動）→ 409。"""


def download_path(s_type_code: str, target_id: str) -> str:
    """地端 Agent 取得待送內容的 API 路徑（相對於本服務）。"""
    if s_type_code == "15":
        return "/api/sampling/export-batch-xml"
    if s_type_code == "00":
        return f"/api/sampling/cases/{target_id}/export-package"
    # 07 申復 XML 與 09 申復預檢共用同一份申復批次檔（預檢不改內容，僅於回報時區分）
    return "/api/appeal/export-batch-xml"


def _utc_now() -> datetime:
    return datetime.now(UTC)


def enqueue_job(
    store,
    *,
    s_type_code: str,
    target_id: str,
    actor: str | None = None,
    max_retries: int = DEFAULT_MAX_RETRIES,
    extra_payload: dict | None = None,
    job_id: str | None = None,
) -> dict:
    """建立待送任務。作業代號必須為 S_TYPE_CODES 之一；target_id 不得為空；max_retries 至少為 1。"""
    if s_type_code not in S_TYPE_CODES:
        raise BridgeValidationError(f"未知的作業代號：{s_type_code!r}（允許：{sorted(S_TYPE_CODES)}）")
    target = str(target_id or "").strip()
    if not target:
        raise BridgeValidationError("target_id 不得為空")
    if max_retries < 1:
        raise BridgeValidationError("max_retries 至少為 1")
    if job_id is not None:
        if not _JOB_ID_RE.match(job_id):
            raise BridgeValidationError(f"不合法的 job_id 格式：{job_id!r}（須為 32 位十六進位小寫字串）")
        eff_job_id = job_id
    else:
        eff_job_id = uuid.uuid4().hex
    payload = {
        "job_id": eff_job_id,
        "s_type_code": s_type_code,
        "s_type_name": S_TYPE_CODES[s_type_code],
        "target_id": target,
        "status": STATUS_PENDING,
        "local_id": None,
        "nhi_id": None,
        "nhi_status": None,
        "download_path": download_path(s_type_code, target),
        "retry_count": 0,
        "max_retries": max_retries,
        "lease_started_at": None,
        "lease_timeout_sec": None,
        "last_error": None,
        "extra_payload": extra_payload or {},
    }
    store.create(case_id=eff_job_id, kind=BRIDGE_KIND, payload=payload, actor=actor)
    return payload


def ensure_job(
    store,
    *,
    job_id: str,
    s_type_code: str,
    target_id: str,
    actor: str | None = None,
    max_retries: int = DEFAULT_MAX_RETRIES,
    extra_payload: dict | None = None,
) -> dict:
    """確保指定 job_id 的任務存在（冪等）；若已存在則直接回傳既有任務。"""
    try:
        return get_job(store, job_id)
    except Exception:
        pass

    try:
        return enqueue_job(
            store,
            job_id=job_id,
            s_type_code=s_type_code,
            target_id=target_id,
            actor=actor,
            max_retries=max_retries,
            extra_payload=extra_payload,
        )
    except DuplicateCaseError:
        return get_job(store, job_id)


def get_job(store, job_id: str) -> dict:
    """讀取任務；非橋接紀錄一律視為查無（由呼叫端轉 404）。"""
    record = store.get(job_id)
    if record.kind != BRIDGE_KIND:
        raise LookupError(job_id)
    return dict(record.payload or {})


def _lease_expired(job: dict, now: datetime) -> bool:
    """SENDING 任務的租約是否已逾時。缺少 lease_started_at（舊資料）視為無法證明仍在傳送，故回收。"""
    started_raw = job.get("lease_started_at")
    if not started_raw:
        return True
    started = datetime.fromisoformat(started_raw)
    timeout = int(job.get("lease_timeout_sec") or DEFAULT_LEASE_TIMEOUT_SEC)
    return now >= started + timedelta(seconds=timeout)


def _requeue_or_fail(job: dict, *, reason: str) -> dict:
    """失敗或逾時的共用規則：遞增 retry_count，未達上限回 PENDING，達上限為 FAILED_PERMANENT。"""
    retries = int(job.get("retry_count") or 0) + 1
    max_retries = int(job.get("max_retries") or DEFAULT_MAX_RETRIES)
    status = STATUS_FAILED_PERMANENT if retries >= max_retries else STATUS_PENDING
    return {
        **job,
        "status": status,
        "retry_count": retries,
        "lease_started_at": None,
        "lease_timeout_sec": None,
        "last_error": reason,
    }


def _compare_and_swap(store, job_id: str, expected: dict, new_payload: dict) -> bool:
    """以 status 與 lease_started_at 作為期望值寫入；任一被併發改動即回傳 False。

    lease_started_at 一併比對，避免「舊的地端 Agent 在租約被回收後才回報」覆寫新的認領。
    """
    return store.cas_update_payload(
        job_id,
        new_payload,
        expect={
            "status": expected["status"],
            "lease_started_at": expected.get("lease_started_at"),
        },
    )


def reclaim_expired(store, *, now: datetime | None = None) -> int:
    """回收租約逾時的 SENDING 任務；回傳成功處理的筆數。

    WR-09：租約逾時代表地端 Agent 在寫入 HIS 途中可能已當機，寫入是否完成無法得知。
    因此不再重新排隊（會造成重複寫入），改為 NEEDS_REVIEW 終態，並同步將對應草稿標為 needs_review。
    每筆以 CAS 寫入，併發的其他回收或回報若已改動任務則略過，不會重複計數。
    """
    now = now or _utc_now()
    handled = 0
    for record in store.list_bridge_jobs(status=STATUS_SENDING, limit=10_000):
        job = dict(record.payload or {})
        if not _lease_expired(job, now):
            continue
        new_payload = {
            **job,
            "status": STATUS_NEEDS_REVIEW,
            "lease_started_at": None,
            "lease_timeout_sec": None,
            "last_error": "租約逾時，HIS 寫入結果未知，需人工核對，系統不會自動重送",
        }
        if _compare_and_swap(store, job["job_id"], job, new_payload):
            handled += 1
            _mark_draft_needs_review(store, job)
    return handled


def _mark_draft_needs_review(store, job: dict) -> None:
    """HIS_PUSH 任務轉入 NEEDS_REVIEW 時，同步草稿狀態（失敗僅記錄，不影響任務終態）。"""
    draft_id = (job.get("extra_payload") or {}).get("draft_id")
    if not draft_id or job.get("s_type_code") != "HIS_PUSH":
        return
    try:
        draft = store.get_soap_draft(draft_id)
        if draft.state != "needs_review":
            store.update_soap_draft_state(draft_id, "needs_review", reason="lease_expired")
    except Exception as exc:  # 草稿同步失敗不得回滾任務終態；人工核對時仍會看到 NEEDS_REVIEW
        logger.error("草稿 needs_review 同步失敗 draft_id=%s: %s", draft_id, type(exc).__name__)


def list_pending(
    store,
    *,
    s_type_code: str | None = None,
    limit: int = 100,
    now: datetime | None = None,
    machine_id: Any = _UNSET_MACHINE,
) -> list[dict]:
    """待送任務（依建立時間升冪）。先回收逾時租約，再於 SQL 層篩選。代號不合規拋 BridgeValidationError。"""
    if s_type_code is not None and s_type_code not in S_TYPE_CODES:
        raise BridgeValidationError(f"未知的作業代號：{s_type_code!r}")
    reclaim_expired(store, now=now)
    records = store.list_bridge_jobs(
        status=STATUS_PENDING,
        s_type_code=s_type_code,
        limit=limit,
        machine_id=machine_id,
    )
    return [dict(record.payload or {}) for record in records]


def report_status(
    store,
    job_id: str,
    *,
    status: str,
    local_id: str | None = None,
    nhi_id: str | None = None,
    nhi_status: str | None = None,
    actor: str | None = None,
    expected_status: str | None = None,
    now: datetime | None = None,
    machine_id: str | None = None,
) -> dict:
    """地端 Agent 回報狀態。

    - `expected_status`：可選。地端 Agent 若預期任務目前狀態，不符即回 409，避免依據過時資料回報。
    - 狀態轉換不合法、或 CAS 比對失敗（併發改動）皆拋 BridgeConflictError。
    - 回報 FAILED 會依 retry_count／max_retries 決定重新排隊或永久失敗。
    """
    job = get_job(store, job_id)
    expected_machine = (job.get("extra_payload") or {}).get("machine_id")
    if expected_machine:
        if not machine_id or machine_id != expected_machine:
            raise BridgeConflictError(f"任務綁定機器 {expected_machine}，與回報機器 {machine_id} 不符")
    current = job["status"]
    if expected_status is not None and expected_status != current:
        raise BridgeConflictError(
            f"任務目前為 {current}，與預期的 {expected_status} 不符，請重新讀取後再回報"
        )
    if status not in _TRANSITIONS.get(current, frozenset()):
        raise BridgeConflictError(f"任務狀態不可由 {current} 轉為 {status}")
    if nhi_status is not None and not _NHI_STATUS_RE.match(nhi_status):
        raise BridgeValidationError("nhi_status（NHI_Query 狀態）格式須為一個大寫英文字母加兩位數字，如 A12")

    now = now or _utc_now()
    if status == STATUS_SENDING:
        updated = {
            **job,
            "status": STATUS_SENDING,
            "lease_started_at": now.isoformat(),
            "lease_timeout_sec": DEFAULT_LEASE_TIMEOUT_SEC,
        }
    elif status == STATUS_FAILED:
        updated = _requeue_or_fail(
            job, reason=f"地端回報失敗（NHI_Query={nhi_status or '未提供'}）"
        )
    elif status == STATUS_NEEDS_REVIEW:
        updated = {
            **job,
            "status": STATUS_NEEDS_REVIEW,
            "lease_started_at": None,
            "lease_timeout_sec": None,
            "last_error": "HIS 已寫入但讀回驗證不符，需人工核對，系統不會自動重送",
        }
    else:
        updated = {
            **job,
            "status": STATUS_SUCCESS,
            "lease_started_at": None,
            "lease_timeout_sec": None,
        }
    updated.update(
        {
            "local_id": local_id or job.get("local_id"),
            "nhi_id": nhi_id or job.get("nhi_id"),
            "nhi_status": nhi_status or job.get("nhi_status"),
        }
    )

    if not _compare_and_swap(store, job_id, job, updated):
        raise BridgeConflictError("任務已被其他程序更新，請重新讀取後再回報")

    extra = updated.get("extra_payload") or {}
    consult_id = extra.get("consult_id") if isinstance(extra, dict) else None
    final_status = updated.get("status")
    if (
        updated.get("s_type_code") == "HIS_PUSH"
        and consult_id
        and final_status in (STATUS_SUCCESS, STATUS_FAILED_PERMANENT, STATUS_NEEDS_REVIEW)
    ):
        import os
        import sys
        from pathlib import Path

        ca_root = Path(os.environ.get("CLINIC_ASSIST_ROOT", "/home/hsu/Desktop/ClinicAssist"))
        if (ca_root / "src" / "clinic_assist" / "consult_repo.py").exists():
            if str(ca_root) not in sys.path:
                sys.path.insert(0, str(ca_root))
            from src.clinic_assist.consult_repo import sync_consult_from_bridge_status  # type: ignore[import-not-found]

            sync_consult_from_bridge_status(store.db_path, str(consult_id), str(final_status))

    return updated


__all__ = [
    "BRIDGE_KIND",
    "DEFAULT_LEASE_TIMEOUT_SEC",
    "DEFAULT_MAX_RETRIES",
    "STATUS_FAILED",
    "STATUS_FAILED_PERMANENT",
    "STATUS_NEEDS_REVIEW",
    "STATUS_PENDING",
    "STATUS_SENDING",
    "STATUS_SUCCESS",
    "S_TYPE_CODES",
    "BridgeConflictError",
    "BridgeValidationError",
    "enqueue_job",
    "get_job",
    "list_pending",
    "reclaim_expired",
    "report_status",
]
