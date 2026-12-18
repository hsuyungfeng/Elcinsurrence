"""Phase 41: Track 4→5 背景自動串接、Encounter Decision Bundle 與原子 extras_json 合併。

負責：
1. extract_care_plan_from_plan: 從 SOAP P 段抽取日後照護／追蹤計畫條目。
2. merge_cycle_extras: 以 BEGIN IMMEDIATE 交易原子合併 recording_cycles.extras_json。
3. is_auto_brain_enabled: 控制是否於草稿提交後自動觸發 Track 5 決策大腦。
4. run_cycle_decision_brain: 執行（或降級）Track 5 三引擎並持久化 Decision Bundle + 推播 SSE。
5. load_cycle_decision_bundle: 讀取既有 Decision Bundle 或回傳 pending 狀態。
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from elc_audit_engine.cycles.store import _now_iso, get_cycle
from elc_audit_engine.live_events import get_live_event_bus

logger = logging.getLogger("cycles.decision_bundle")

_TAIPEI_TZ = timezone(timedelta(hours=8))
_LIST_PREFIX_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)、])\s*")
_DEFAULT_CLINIC_ASSIST_ROOT = "/home/hsu/Desktop/ClinicAssist"


def _ensure_clinic_assist_on_path() -> Optional[Path]:
    """冪等將 ClinicAssist 與其 src/ 加入 sys.path 及 sys.modules['src'].__path__。

    不清除 sys.modules['src']，對既有模組零副作用；若 ca_src 不存在則回傳 None。
    """
    raw_root = str(os.environ.get("CLINIC_ASSIST_ROOT") or _DEFAULT_CLINIC_ASSIST_ROOT).strip()
    ca_root = Path(raw_root)
    ca_src = ca_root / "src"
    if not ca_src.is_dir():
        return None

    ca_root_str = str(ca_root)
    ca_src_str = str(ca_src)
    if ca_root_str not in sys.path:
        sys.path.insert(0, ca_root_str)
    if ca_src_str not in sys.path:
        sys.path.insert(0, ca_src_str)

    src_mod = sys.modules.get("src")
    if src_mod is not None and hasattr(src_mod, "__path__"):
        src_path = src_mod.__path__
        if ca_src_str not in src_path:
            src_path.append(ca_src_str)

    return ca_root


def extract_care_plan_from_plan(plan_text: str) -> List[str]:
    """由 SOAP P (Plan) 段拆解日後照護與追蹤重點條目。"""
    if not plan_text or not isinstance(plan_text, str):
        return []
    items: List[str] = []
    seen = set()
    for raw_line in plan_text.splitlines():
        line = _LIST_PREFIX_RE.sub("", raw_line).strip()
        if not line:
            continue
        # 若單行以分號分隔多個計畫，適度拆開
        for part in re.split(r"[;；]", line):
            cleaned = part.strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                items.append(cleaned)
    return items


def read_cycle_extras(store, cycle_id: str) -> Dict[str, Any]:
    """直接自 SQLite 讀取 recording_cycles.extras_json（因 get_cycle() 之 cycle_view 不含 extras_json）。"""
    conn = store._connect()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT extras_json FROM recording_cycles WHERE cycle_id = ?",
            (cycle_id,),
        )
        row = cur.fetchone()
        if row is None:
            return {}
        raw_extras = row["extras_json"] if isinstance(row, sqlite3.Row) else row[0]
        if not raw_extras:
            return {}
        try:
            parsed = json.loads(raw_extras)
            return parsed if isinstance(parsed, dict) else {}
        except (TypeError, ValueError):
            return {}
    finally:
        conn.close()


def merge_cycle_extras(store, cycle_id: str, patch: Dict[str, Any]) -> Dict[str, Any]:
    """以 BEGIN IMMEDIATE 交易原子 read-modify-write 更新 recording_cycles.extras_json。"""
    conn = store._connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.cursor()
        cur.execute(
            "SELECT extras_json FROM recording_cycles WHERE cycle_id = ?",
            (cycle_id,),
        )
        row = cur.fetchone()
        if row is None:
            conn.rollback()
            raise KeyError(f"recording_cycle not found: {cycle_id}")

        raw_extras = row["extras_json"] if isinstance(row, sqlite3.Row) else row[0]
        try:
            current: Dict[str, Any] = json.loads(raw_extras) if raw_extras else {}
            if not isinstance(current, dict):
                current = {}
        except (TypeError, ValueError):
            current = {}

        merged = {**current, **(patch or {})}
        cur.execute(
            "UPDATE recording_cycles SET extras_json = ?, updated_at = ? WHERE cycle_id = ?",
            (json.dumps(merged, ensure_ascii=False), _now_iso(), cycle_id),
        )
        conn.commit()
        return merged
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        conn.close()


def is_auto_brain_enabled(*, app_config: Optional[Dict[str, Any]] = None) -> bool:
    """判斷是否啟用 Track 4→5 自動決策大腦（生產預設 True，TESTING=True 預設 False）。"""
    env_val = os.environ.get("ELC_CYCLE_AUTO_BRAIN")
    if env_val is not None:
        return env_val.strip().lower() in {"1", "true", "yes", "on"}
    if app_config and app_config.get("TESTING"):
        return False
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    return True


def _resolve_visit_date(
    explicit_date: Optional[str],
    extras: Dict[str, Any],
    created_at: Optional[str],
) -> str:
    if explicit_date and str(explicit_date).strip():
        return str(explicit_date).strip()[:10]
    ext_date = extras.get("visit_date")
    if ext_date and str(ext_date).strip():
        return str(ext_date).strip()[:10]
    if created_at:
        try:
            dt = datetime.fromisoformat(str(created_at).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(_TAIPEI_TZ).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return datetime.now(_TAIPEI_TZ).strftime("%Y-%m-%d")


def _is_valid_patient_key(patient_key: Optional[str]) -> bool:
    if not patient_key or not isinstance(patient_key, str):
        return False
    pk = patient_key.strip()
    if not pk or pk.startswith("case_auto_"):
        return False
    return True


def _default_engine_runner(
    *,
    db_path: str,
    patient_key: str,
    visit_date: str,
    icd10_codes: List[str],
    soap: Dict[str, Any],
    clinic_id: str,
) -> Dict[str, Any]:
    """動態匯入並依序呼叫 ClinicAssist Track 5 三引擎。"""
    _ensure_clinic_assist_on_path()
    from src.clinic_assist.clinical_snapshot import build_clinical_snapshot
    from src.clinic_assist.handoff_engine import generate_handoff_sheet
    from src.clinic_assist.rationality_auditor import audit_prescription_rationality
    from src.clinic_assist.selfpay_analyzer import (
        recommend_clinical_selfpay_companion,
    )

    conn = sqlite3.connect(str(db_path), timeout=3.0)
    conn.row_factory = sqlite3.Row
    try:
        snapshot = build_clinical_snapshot(
            conn=conn,
            patient_key=patient_key,
            visit_date=visit_date,
            diagnoses=list(icd10_codes or []),
            soap=dict(soap or {}),
        )
        rationality_result = audit_prescription_rationality(
            conn=conn,
            snapshot=snapshot,
            clinic_id=clinic_id,
        )
        handoff_sheet = generate_handoff_sheet(
            conn=conn,
            snapshot=snapshot,
            clinic_id=clinic_id,
        )
        selfpay_result = recommend_clinical_selfpay_companion(
            conn=conn,
            clinic_id=clinic_id,
            rationality_result=rationality_result,
            handoff_sheet=handoff_sheet,
        )
        return {
            "rationality": rationality_result,
            "handoff": handoff_sheet,
            "selfpay": selfpay_result,
        }
    finally:
        conn.close()


def _extract_audit_light(rationality: Any) -> Optional[str]:
    if isinstance(rationality, dict):
        return rationality.get("overall_light") or rationality.get("light")
    return None


def _extract_selfpay_count(selfpay: Any) -> int:
    if isinstance(selfpay, dict):
        recs = selfpay.get("recommendations") or selfpay.get("items") or []
        if isinstance(recs, list):
            return len(recs)
    if isinstance(selfpay, list):
        return len(selfpay)
    return 0


def run_cycle_decision_brain(
    store,
    cycle_id: str,
    *,
    soap: Dict[str, Any],
    icd10_codes: Optional[List[str]] = None,
    patient_key: Optional[str] = None,
    visit_date: Optional[str] = None,
    deployment_mode: str = "his_overlay",
    actor: str = "system_brain",
    clinic_id: str = "default",
    engine_runner: Optional[Callable[..., Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """執行 Track 4→5 決策大腦（含缺失降級與故障隔離），寫入 extras_json 並推播 brain_ready。"""
    cycle = get_cycle(store, cycle_id)
    if not cycle:
        raise KeyError(f"recording_cycle not found: {cycle_id}")

    extras = read_cycle_extras(store, cycle_id)

    resolved_pk = (
        patient_key.strip()
        if isinstance(patient_key, str) and patient_key.strip()
        else extras.get("patient_key")
    )
    resolved_date = _resolve_visit_date(visit_date, extras, cycle.get("created_at"))
    care_plan = extract_care_plan_from_plan(str((soap or {}).get("p") or ""))
    codes = list(icd10_codes or [])

    bundle: Dict[str, Any] = {
        "cycle_id": cycle_id,
        "draft_id": cycle.get("draft_id"),
        "deployment_mode": deployment_mode,
        "visit_date": resolved_date,
        "icd10_codes": codes,
        "extracted_care_plan": care_plan,
        "updated_at": _now_iso(),
        "actor": actor,
    }

    if not _is_valid_patient_key(resolved_pk):
        bundle["brain_status"] = "degraded"
        bundle["error_code"] = "PATIENT_KEY_MISSING"
        bundle["rationality"] = None
        bundle["handoff"] = None
        bundle["selfpay"] = None
    else:
        bundle["patient_key"] = resolved_pk
        runner = engine_runner or _default_engine_runner
        try:
            res = runner(
                db_path=str(store.db_path),
                patient_key=resolved_pk,
                visit_date=resolved_date,
                icd10_codes=codes,
                soap=soap or {},
                clinic_id=clinic_id,
            )
            bundle["brain_status"] = "ready"
            bundle["error_code"] = None
            bundle["rationality"] = res.get("rationality")
            bundle["handoff"] = res.get("handoff")
            bundle["selfpay"] = res.get("selfpay")
            try:
                from elc_audit_engine.patient_archives import (
                    get_default_archive_store,
                    push_archive_async,
                )

                archive_store = get_default_archive_store()
                saved = archive_store.save_version(
                    patient_key=resolved_pk,
                    visit_date=resolved_date,
                    clinic_id=clinic_id,
                    cycle_id=cycle_id,
                    doctor_id=extras.get("doctor_id") or actor,
                    source="auto_brain",
                    soap=soap or {},
                    icd10_codes=codes,
                    extracted_care_plan=care_plan,
                    rationality=bundle["rationality"],
                    handoff=bundle["handoff"],
                    selfpay=bundle["selfpay"],
                )
                bundle["archive"] = {
                    "archive_id": saved["archive_id"],
                    "version": saved["version"],
                    "version_count": saved["version_count"],
                    "consolidation_state": saved["consolidation_state"],
                    "sha256": saved["sha256"],
                }
                push_archive_async(saved["daily_record"], base_dir=archive_store.base_dir)
            except Exception as archive_exc:
                logger.warning(
                    "Auto patient archive failed for cycle_id=%s err=%s",
                    cycle_id,
                    type(archive_exc).__name__,
                )
        except ImportError:
            logger.warning(
                "ClinicAssist unavailable for cycle_id=%s", cycle_id
            )
            bundle["brain_status"] = "degraded"
            bundle["error_code"] = "CLINIC_ASSIST_UNAVAILABLE"
            bundle["rationality"] = None
            bundle["handoff"] = None
            bundle["selfpay"] = None
        except Exception as exc:
            logger.warning(
                "Decision brain error for cycle_id=%s err=%s",
                cycle_id,
                type(exc).__name__,
            )
            bundle["brain_status"] = "degraded"
            bundle["error_code"] = "BRAIN_ENGINE_ERROR"
            bundle["rationality"] = None
            bundle["handoff"] = None
            bundle["selfpay"] = None

    patch: Dict[str, Any] = {"decision_bundle": bundle}
    if _is_valid_patient_key(resolved_pk):
        patch["patient_key"] = resolved_pk
    patch["visit_date"] = resolved_date

    merge_cycle_extras(store, cycle_id, patch)

    get_live_event_bus().publish(
        "brain_ready",
        {
            "cycle_id": cycle_id,
            "draft_id": cycle.get("draft_id"),
            "machine_id": cycle.get("machine_id"),
            "room_id": cycle.get("room_id"),
            "state": cycle.get("state"),
            "brain_status": bundle["brain_status"],
            "audit_light": _extract_audit_light(bundle.get("rationality")),
            "handoff_ready": bundle.get("handoff") is not None,
            "selfpay_count": _extract_selfpay_count(bundle.get("selfpay")),
            "archive_version": (bundle.get("archive") or {}).get("version"),
            "archive_state": (bundle.get("archive") or {}).get("consolidation_state"),
            "visit_date": resolved_date,
        },
        machine_id=cycle.get("machine_id"),
    )

    return bundle


def load_cycle_decision_bundle(store, cycle_id: str) -> Optional[Dict[str, Any]]:
    """讀取已儲存之 Decision Bundle；若僅有草稿尚無 Bundle，回傳現有 SOAP 與 brain_status='pending'。"""
    cycle = get_cycle(store, cycle_id)
    if not cycle:
        return None

    extras = read_cycle_extras(store, cycle_id)

    draft_id = cycle.get("draft_id")
    draft = store.get_soap_draft(draft_id) if draft_id else None
    if isinstance(draft, dict):
        soap = draft.get("soap")
        content_hash = draft.get("content_hash")
    elif draft is not None:
        soap = getattr(draft, "soap", None)
        content_hash = getattr(draft, "content_hash", None)
    else:
        soap = None
        content_hash = None

    stored_bundle = extras.get("decision_bundle")
    if isinstance(stored_bundle, dict):
        result = dict(stored_bundle)
        if soap is not None:
            result.setdefault("soap", soap)
        if content_hash:
            result.setdefault("content_hash", content_hash)
        return result

    return {
        "cycle_id": cycle_id,
        "draft_id": draft_id,
        "state": cycle.get("state"),
        "brain_status": "pending",
        "soap": soap,
        "content_hash": content_hash,
        "extracted_care_plan": extract_care_plan_from_plan(
            str((soap or {}).get("p") or "")
        ),
        "rationality": None,
        "handoff": None,
        "selfpay": None,
    }
