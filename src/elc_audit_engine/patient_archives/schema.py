"""Unified JSON schema and Zero-PHI validation helpers for patient clinical archives."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

SCHEMA_VERSION = "1.0"
_TAIPEI_TZ = timezone(timedelta(hours=8))
_PATIENT_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_LIGHT_RANK = {"RED": 3, "YELLOW": 2, "GREEN": 1, "UNKNOWN": 0}


def now_taipei_iso() -> str:
    """回傳台北時區 ISO-8601 時間字串。"""
    return datetime.now(_TAIPEI_TZ).isoformat(timespec="seconds")


def today_taipei_str() -> str:
    """回傳台北時區今日日期 YYYY-MM-DD。"""
    return datetime.now(_TAIPEI_TZ).strftime("%Y-%m-%d")


def sanitize_patient_key(patient_key: Any) -> str:
    """驗證並正規化去識別化病患識別碼（防止路徑穿越與非法佔位符）。"""
    pk = str(patient_key or "").strip()
    if not pk or pk.startswith("case_auto_"):
        raise ValueError("patient_key 不得為空或自動佔位碼")
    if ".." in pk or "/" in pk or "\\" in pk or not _PATIENT_KEY_RE.match(pk):
        raise ValueError(f"不合法的 patient_key 格式: {pk!r}")
    return pk


def validate_visit_date(visit_date: Any) -> str:
    """驗證就醫日期為 YYYY-MM-DD。"""
    ds = str(visit_date or "").strip()[:10]
    if not _DATE_RE.match(ds):
        raise ValueError(f"不合法的 visit_date 格式（須為 YYYY-MM-DD）: {visit_date!r}")
    datetime.strptime(ds, "%Y-%m-%d")
    return ds


def normalize_light(raw: Any) -> str:
    """將各模組燈號正規化為 GREEN / YELLOW / RED / UNKNOWN。"""
    val = str(raw or "").strip().upper()
    if val in {"RED", "HIGH", "ERROR", "CRITICAL"}:
        return "RED"
    if val in {"YELLOW", "WARN", "WARNING", "MEDIUM"}:
        return "YELLOW"
    if val in {"GREEN", "LOW", "OK", "PASS", "PASSED"}:
        return "GREEN"
    return "UNKNOWN"


def pick_highest_light(lights: List[Any]) -> str:
    """回傳燈號清單中風險最高者。"""
    best = "UNKNOWN"
    best_rank = 0
    for item in lights:
        norm = normalize_light(item)
        rank = _LIGHT_RANK.get(norm, 0)
        if rank > best_rank:
            best = norm
            best_rank = rank
    return best


def _to_str_list(val: Any) -> List[str]:
    if val is None:
        return []
    if isinstance(val, str):
        return [s.strip() for s in val.splitlines() if s.strip()]
    if isinstance(val, list):
        out: List[str] = []
        for item in val:
            if isinstance(item, str):
                s = item.strip()
                if s:
                    out.append(s)
            elif isinstance(item, dict):
                text = (
                    item.get("text")
                    or item.get("summary")
                    or item.get("title")
                    or item.get("name")
                    or item.get("message")
                )
                if text:
                    out.append(str(text).strip())
        return out
    return [str(val).strip()] if str(val).strip() else []


def _dedupe_str_list(items: List[str]) -> List[str]:
    seen = set()
    out: List[str] = []
    for item in items:
        key = item.strip()
        if key and key not in seen:
            seen.add(key)
            out.append(key)
    return out


def compute_sha256(record: Dict[str, Any]) -> str:
    """計算歸檔物件之穩定 SHA-256（忽略 meta.sha256 本身）。"""
    cloned = json.loads(json.dumps(record, ensure_ascii=False))
    if isinstance(cloned.get("meta"), dict):
        cloned["meta"].pop("sha256", None)
    canonical = json.dumps(cloned, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _normalize_findings(rationality: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if not isinstance(rationality, dict):
        return []
    raw_findings = rationality.get("findings") or rationality.get("rule_findings") or []
    if not isinstance(raw_findings, list):
        return []
    out: List[Dict[str, Any]] = []
    for f in raw_findings:
        if isinstance(f, dict):
            out.append(
                {
                    "severity": normalize_light(f.get("severity")),
                    "code": str(f.get("code") or f.get("rule_id") or "").strip(),
                    "title": str(f.get("title") or f.get("rule_name") or f.get("code") or "檢核項目").strip(),
                    "message": str(f.get("message") or f.get("reason") or "").strip(),
                    "suggestion": str(f.get("suggestion") or f.get("action") or "").strip(),
                }
            )
        elif isinstance(f, str) and f.strip():
            out.append(
                {
                    "severity": "YELLOW",
                    "code": "",
                    "title": "檢核提醒",
                    "message": f.strip(),
                    "suggestion": "",
                }
            )
    return out


def _normalize_selfpay(selfpay: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not isinstance(selfpay, dict):
        return {"clinic_catalog": [], "literature_non_formulary": []}
    catalog_raw = (
        selfpay.get("clinic_catalog")
        or selfpay.get("catalog_recommendations")
        or selfpay.get("recommendations")
        or []
    )
    lit_raw = (
        selfpay.get("literature_non_formulary")
        or selfpay.get("literature_recommendations")
        or []
    )

    def _norm_items(items: Any) -> List[Dict[str, Any]]:
        if not isinstance(items, list):
            return []
        res: List[Dict[str, Any]] = []
        for it in items:
            if isinstance(it, dict):
                res.append(
                    {
                        "item_key": str(it.get("item_key") or it.get("item_code") or it.get("name") or "").strip(),
                        "name": str(it.get("name") or it.get("title") or it.get("item_key") or "").strip(),
                        "rationale": str(it.get("rationale") or it.get("reason") or it.get("description") or "").strip(),
                        "timing": str(it.get("timing") or it.get("when_to_discuss") or "").strip(),
                    }
                )
            elif isinstance(it, str) and it.strip():
                res.append({"item_key": it.strip(), "name": it.strip(), "rationale": "", "timing": ""})
        return res

    return {
        "clinic_catalog": _norm_items(catalog_raw),
        "literature_non_formulary": _norm_items(lit_raw)[:2],
    }


def build_version_record(
    *,
    patient_key: str,
    visit_date: str,
    version: int,
    version_id: str,
    clinic_id: str = "default",
    crm_chart_no: Optional[str] = None,
    cycle_id: Optional[str] = None,
    doctor_id: Optional[str] = None,
    source: str = "auto_brain",
    soap: Optional[Dict[str, Any]] = None,
    icd10_codes: Optional[List[str]] = None,
    proposed_orders: Optional[List[Any]] = None,
    extracted_care_plan: Optional[List[str]] = None,
    rationality: Optional[Dict[str, Any]] = None,
    handoff: Optional[Dict[str, Any]] = None,
    selfpay: Optional[Dict[str, Any]] = None,
    physician_decisions: Optional[List[Dict[str, Any]]] = None,
    selfpay_feedback: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """組裝單一版本之標準化病患臨床歸檔 JSON 結構。"""
    pk = sanitize_patient_key(patient_key)
    vdate = validate_visit_date(visit_date)
    ts = now_taipei_iso()

    rat = rationality if isinstance(rationality, dict) else {}
    ho = handoff if isinstance(handoff, dict) else {}
    sp = _normalize_selfpay(selfpay)
    soap_dict = soap if isinstance(soap, dict) else {}

    light = normalize_light(rat.get("overall_light") or rat.get("overall_status") or rat.get("light") or rat.get("status"))
    findings = _normalize_findings(rat)

    decisions = list(physician_decisions or [])
    if rat.get("decision") in {"accepted", "overridden"} and not decisions:
        decisions.append(
            {
                "audit_id": rat.get("audit_id"),
                "decision": rat.get("decision"),
                "override_reason": str(rat.get("override_reason") or "").strip(),
                "doctor_id": doctor_id or "",
                "recorded_at": ts,
            }
        )

    fb_list = list(selfpay_feedback or [])

    orders_norm: List[str] = []
    for o in list(proposed_orders or []):
        if isinstance(o, dict):
            code = str(o.get("code") or o.get("order_code") or "").strip()
            name = str(o.get("name") or o.get("order_name") or "").strip()
            label = f"{code} {name}".strip() if code else name
            if label:
                orders_norm.append(label)
        elif str(o).strip():
            orders_norm.append(str(o).strip())

    ho_summary = str(ho.get("summary") or ho.get("summary_text") or ho.get("handoff_text") or "").strip()
    ho_med_changes = _dedupe_str_list(_to_str_list(ho.get("medication_changes") or ho.get("today_procedures")))
    ho_future_plan = _dedupe_str_list(_to_str_list(ho.get("future_plan") or extracted_care_plan))
    ho_checklist = _dedupe_str_list(_to_str_list(ho.get("next_visit_checklist") or ho.get("follow_up_items")))
    ho_red_flags = _dedupe_str_list(_to_str_list(ho.get("red_flags") or ho.get("red_flag_warnings")))

    nhi_baseline = str(
        (selfpay.get("nhi_baseline_summary") if isinstance(selfpay, dict) else "")
        or soap_dict.get("p")
        or ""
    ).strip()

    accepted_audit_count = sum(1 for d in decisions if d.get("decision") == "accepted")
    override_count = sum(1 for d in decisions if d.get("decision") == "overridden")
    selfpay_rec_count = len(sp["clinic_catalog"]) + len(sp["literature_non_formulary"])
    selfpay_acc_count = sum(1 for fb in fb_list if fb.get("accepted") is True)

    record: Dict[str, Any] = {
        "meta": {
            "schema_version": SCHEMA_VERSION,
            "patient_key": pk,
            "crm_chart_no": str(crm_chart_no or "").strip() or None,
            "clinic_id": str(clinic_id or "default").strip(),
            "visit_date": vdate,
            "consolidation_state": "version_snapshot",
            "version": int(version),
            "version_id": version_id,
            "cycle_id": str(cycle_id or "").strip() or None,
            "doctor_id": str(doctor_id or "").strip() or None,
            "source": source,
            "created_at": ts,
            "updated_at": ts,
            "source_versions": [
                {
                    "version": int(version),
                    "version_id": version_id,
                    "cycle_id": str(cycle_id or "").strip() or None,
                    "doctor_id": str(doctor_id or "").strip() or None,
                    "source": source,
                    "created_at": ts,
                }
            ],
        },
        "clinical_context": {
            "icd10_codes": _dedupe_str_list([str(c).strip() for c in list(icd10_codes or []) if str(c).strip()]),
            "soap_summary": {
                "s": str(soap_dict.get("s") or "").strip(),
                "o": str(soap_dict.get("o") or "").strip(),
                "a": str(soap_dict.get("a") or "").strip(),
                "p": str(soap_dict.get("p") or "").strip(),
            },
            "proposed_orders": _dedupe_str_list(orders_norm),
            "extracted_care_plan": _dedupe_str_list(_to_str_list(extracted_care_plan)),
        },
        "current_treatment_advice": {
            "audit_id": rat.get("audit_id"),
            "overall_light": light,
            "findings": findings,
            "physician_decisions": decisions,
        },
        "followup_handoff": {
            "handoff_id": ho.get("handoff_id"),
            "summary": ho_summary,
            "medication_changes": ho_med_changes,
            "future_plan": ho_future_plan,
            "next_visit_checklist": ho_checklist,
            "red_flags": ho_red_flags,
            "his_writeback_state": str(ho.get("his_writeback_state") or "none"),
            "crm_preschedule_status": str(ho.get("crm_preschedule_status") or "none"),
            "accepted": bool(ho.get("accepted", False)),
        },
        "selfpay_nhi_complement": {
            "nhi_baseline_summary": nhi_baseline,
            "clinic_catalog": sp["clinic_catalog"],
            "literature_non_formulary": sp["literature_non_formulary"],
            "feedback_records": fb_list,
        },
        "analytics": {
            "audit_light": light,
            "finding_count": len(findings),
            "accepted_audit_count": accepted_audit_count,
            "override_count": override_count,
            "selfpay_recommended_count": selfpay_rec_count,
            "selfpay_accepted_count": selfpay_acc_count,
            "doctor_count": 1 if (doctor_id and str(doctor_id).strip()) else 0,
            "version_count": 1,
        },
        "nightly_synthesis": None,
    }

    record["meta"]["sha256"] = compute_sha256(record)
    return record
