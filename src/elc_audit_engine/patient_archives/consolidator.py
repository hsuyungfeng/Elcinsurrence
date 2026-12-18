"""Daily multi-version merger & nightly local-LLM consolidator (1 daily official file per patient)."""

from __future__ import annotations

import argparse
import json
import logging
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .renderer import render_archive_markdown
from .schema import (
    SCHEMA_VERSION,
    compute_sha256,
    now_taipei_iso,
    pick_highest_light,
    today_taipei_str,
)

logger = logging.getLogger("patient_archives.consolidator")

_DEFAULT_LOCAL_LLM_URL = "http://127.0.0.1:8080/v1/chat/completions"


def _dedupe_str(items: List[str]) -> List[str]:
    seen = set()
    out: List[str] = []
    for it in items:
        s = str(it or "").strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def _dedupe_dicts(items: List[Dict[str, Any]], key_fields: tuple[str, ...]) -> List[Dict[str, Any]]:
    seen = set()
    out: List[Dict[str, Any]] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        sig = tuple(str(it.get(k) or "").strip() for k in key_fields)
        if sig not in seen:
            seen.add(sig)
            out.append(it)
    return out


def merge_daily_versions(
    versions: List[Dict[str, Any]],
    *,
    consolidation_state: str = "live_merged",
    nightly_synthesis: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """依「人是整體的」原則將同日多個版本（跨醫師／跨診次）整併為單一當日綜合歸檔檔。"""
    if not versions:
        raise ValueError("versions 不得為空")

    ordered = sorted(
        versions,
        key=lambda v: (
            int((v.get("meta") or {}).get("version") or 0),
            str((v.get("meta") or {}).get("created_at") or ""),
        ),
    )
    first_meta = ordered[0].get("meta") or {}
    last_meta = ordered[-1].get("meta") or {}
    ts = now_taipei_iso()

    icd10_all: List[str] = []
    orders_all: List[str] = []
    care_plan_all: List[str] = []
    findings_all: List[Dict[str, Any]] = []
    decisions_all: List[Dict[str, Any]] = []
    lights_all: List[str] = []

    summaries: List[str] = []
    med_changes_all: List[str] = []
    future_plan_all: List[str] = []
    checklist_all: List[str] = []
    red_flags_all: List[str] = []

    catalog_all: List[Dict[str, Any]] = []
    lit_all: List[Dict[str, Any]] = []
    feedback_all: List[Dict[str, Any]] = []
    nhi_baselines: List[str] = []

    source_versions: List[Dict[str, Any]] = []
    doctors = set()
    crm_chart_no = None
    last_audit_id = None
    last_handoff_id = None
    his_writeback_state = "none"
    crm_preschedule_status = "none"
    handoff_accepted = False
    latest_soap = {"s": "", "o": "", "a": "", "p": ""}

    for v in ordered:
        m = v.get("meta") or {}
        ctx = v.get("clinical_context") or {}
        adv = v.get("current_treatment_advice") or {}
        ho = v.get("followup_handoff") or {}
        sp = v.get("selfpay_nhi_complement") or {}

        if m.get("crm_chart_no"):
            crm_chart_no = m["crm_chart_no"]
        doc = str(m.get("doctor_id") or "").strip()
        if doc:
            doctors.add(doc)

        source_versions.append(
            {
                "version": int(m.get("version") or len(source_versions) + 1),
                "version_id": m.get("version_id"),
                "cycle_id": m.get("cycle_id"),
                "doctor_id": doc or None,
                "source": m.get("source"),
                "created_at": m.get("created_at"),
            }
        )

        icd10_all.extend(ctx.get("icd10_codes") or [])
        orders_all.extend(ctx.get("proposed_orders") or [])
        care_plan_all.extend(ctx.get("extracted_care_plan") or [])
        soap_s = ctx.get("soap_summary") or {}
        for k in ("s", "o", "a", "p"):
            if soap_s.get(k):
                latest_soap[k] = str(soap_s[k]).strip()

        if adv.get("audit_id"):
            last_audit_id = adv["audit_id"]
        lights_all.append(adv.get("overall_light") or "UNKNOWN")
        findings_all.extend(adv.get("findings") or [])
        decisions_all.extend(adv.get("physician_decisions") or [])

        if ho.get("handoff_id"):
            last_handoff_id = ho["handoff_id"]
        if ho.get("summary"):
            prefix = f"[{doc}] " if doc and len(ordered) > 1 else ""
            summaries.append(f"{prefix}{str(ho['summary']).strip()}")
        med_changes_all.extend(ho.get("medication_changes") or [])
        future_plan_all.extend(ho.get("future_plan") or [])
        checklist_all.extend(ho.get("next_visit_checklist") or [])
        red_flags_all.extend(ho.get("red_flags") or [])
        if ho.get("his_writeback_state") and ho["his_writeback_state"] != "none":
            his_writeback_state = ho["his_writeback_state"]
        if ho.get("crm_preschedule_status") and ho["crm_preschedule_status"] != "none":
            crm_preschedule_status = ho["crm_preschedule_status"]
        if ho.get("accepted"):
            handoff_accepted = True

        if sp.get("nhi_baseline_summary"):
            nhi_baselines.append(str(sp["nhi_baseline_summary"]).strip())
        catalog_all.extend(sp.get("clinic_catalog") or [])
        lit_all.extend(sp.get("literature_non_formulary") or [])
        feedback_all.extend(sp.get("feedback_records") or [])

    merged_light = pick_highest_light(lights_all)
    merged_findings = _dedupe_dicts(findings_all, ("severity", "code", "title", "message"))
    merged_decisions = _dedupe_dicts(decisions_all, ("audit_id", "decision", "override_reason", "doctor_id"))
    merged_catalog = _dedupe_dicts(catalog_all, ("item_key", "name"))
    merged_lit = _dedupe_dicts(lit_all, ("item_key", "name"))[:2]
    merged_feedback = _dedupe_dicts(feedback_all, ("item_key", "accepted", "source_ref_id"))

    merged_record: Dict[str, Any] = {
        "meta": {
            "schema_version": SCHEMA_VERSION,
            "patient_key": first_meta.get("patient_key"),
            "crm_chart_no": crm_chart_no,
            "clinic_id": last_meta.get("clinic_id") or first_meta.get("clinic_id") or "default",
            "visit_date": first_meta.get("visit_date"),
            "consolidation_state": consolidation_state,
            "version": len(source_versions),
            "version_id": f"daily_{first_meta.get('visit_date')}",
            "cycle_id": last_meta.get("cycle_id"),
            "doctor_id": last_meta.get("doctor_id"),
            "source": "nightly_consolidator" if consolidation_state == "nightly_finalized" else "live_merger",
            "created_at": first_meta.get("created_at") or ts,
            "updated_at": ts,
            "source_versions": source_versions,
        },
        "clinical_context": {
            "icd10_codes": _dedupe_str(icd10_all),
            "soap_summary": latest_soap,
            "proposed_orders": _dedupe_str(orders_all),
            "extracted_care_plan": _dedupe_str(care_plan_all),
        },
        "current_treatment_advice": {
            "audit_id": last_audit_id,
            "overall_light": merged_light,
            "findings": merged_findings,
            "physician_decisions": merged_decisions,
        },
        "followup_handoff": {
            "handoff_id": last_handoff_id,
            "summary": "；".join(_dedupe_str(summaries)),
            "medication_changes": _dedupe_str(med_changes_all),
            "future_plan": _dedupe_str(future_plan_all),
            "next_visit_checklist": _dedupe_str(checklist_all),
            "red_flags": _dedupe_str(red_flags_all),
            "his_writeback_state": his_writeback_state,
            "crm_preschedule_status": crm_preschedule_status,
            "accepted": handoff_accepted,
        },
        "selfpay_nhi_complement": {
            "nhi_baseline_summary": "；".join(_dedupe_str(nhi_baselines)),
            "clinic_catalog": merged_catalog,
            "literature_non_formulary": merged_lit,
            "feedback_records": merged_feedback,
        },
        "analytics": {
            "audit_light": merged_light,
            "finding_count": len(merged_findings),
            "accepted_audit_count": sum(1 for d in merged_decisions if d.get("decision") == "accepted"),
            "override_count": sum(1 for d in merged_decisions if d.get("decision") == "overridden"),
            "selfpay_recommended_count": len(merged_catalog) + len(merged_lit),
            "selfpay_accepted_count": sum(1 for fb in merged_feedback if fb.get("accepted") is True),
            "doctor_count": len(doctors),
            "version_count": len(source_versions),
        },
        "nightly_synthesis": nightly_synthesis,
    }

    merged_record["meta"]["sha256"] = compute_sha256(merged_record)
    return merged_record


def _build_rule_fallback_summary(merged_record: Dict[str, Any]) -> str:
    ctx = merged_record.get("clinical_context") or {}
    adv = merged_record.get("current_treatment_advice") or {}
    ho = merged_record.get("followup_handoff") or {}
    sp = merged_record.get("selfpay_nhi_complement") or {}
    ana = merged_record.get("analytics") or {}

    parts = [
        f"本日共彙整 {ana.get('version_count', 1)} 筆臨床分析紀錄（最高風險燈號：{adv.get('overall_light', 'UNKNOWN')}）。",
    ]
    if ctx.get("icd10_codes"):
        parts.append(f"主要診斷碼：{', '.join(ctx['icd10_codes'])}。")
    if ho.get("summary"):
        parts.append(f"交班重點：{ho['summary'][:180]}")
    if ho.get("next_visit_checklist"):
        parts.append(f"下次追蹤：{'; '.join(ho['next_visit_checklist'][:3])}。")
    catalog_names = [c.get("name") for c in (sp.get("clinic_catalog") or []) if c.get("name")]
    if catalog_names:
        parts.append(f"自費互補方向：{', '.join(catalog_names[:3])}。")
    return "\n".join(f"- {p}" for p in parts)


def synthesize_with_local_llm(
    merged_record: Dict[str, Any],
    versions: List[Dict[str, Any]],
    *,
    base_url: Optional[str] = None,
    model: Optional[str] = None,
    timeout: float = 20.0,
) -> Dict[str, Any]:
    """使用常駐本地小模型對當日多版本進行簡潔全人歸納；失敗時自動降級純規則摘要。"""
    ts = now_taipei_iso()
    url = str(base_url or os.environ.get("ELC_LOCAL_LLM_URL") or _DEFAULT_LOCAL_LLM_URL).strip()
    model_name = str(model or os.environ.get("ELC_ARCHIVE_LLM_MODEL") or "local-model").strip()

    prompt_payload = {
        "visit_date": (merged_record.get("meta") or {}).get("visit_date"),
        "version_count": len(versions),
        "icd10_codes": (merged_record.get("clinical_context") or {}).get("icd10_codes", []),
        "overall_light": (merged_record.get("current_treatment_advice") or {}).get("overall_light"),
        "findings": (merged_record.get("current_treatment_advice") or {}).get("findings", [])[:6],
        "handoff_summary": (merged_record.get("followup_handoff") or {}).get("summary", ""),
        "future_plan": (merged_record.get("followup_handoff") or {}).get("future_plan", [])[:6],
        "red_flags": (merged_record.get("followup_handoff") or {}).get("red_flags", [])[:4],
        "selfpay_catalog": [
            c.get("name") for c in ((merged_record.get("selfpay_nhi_complement") or {}).get("clinic_catalog") or [])
        ][:4],
    }

    req_body = {
        "model": model_name,
        "messages": [
            {
                "role": "system",
                "content": (
                    "你是台灣門診臨床病歷歸檔助手。請將同一位病患當日多個版本／不同醫師的分析結果，"
                    "以「人是整體的」觀點，用繁體中文歸納為 3 至 5 點極簡要點（總字數 180 字內）："
                    "涵蓋目前處置重點、後續追蹤計畫與健保／自費互補方向。嚴禁輸出任何個資或編造未出現的診斷。"
                ),
            },
            {
                "role": "user",
                "content": json.dumps(prompt_payload, ensure_ascii=False),
            },
        ],
        "temperature": 0.3,
        "top_p": 0.85,
        "repetition_penalty": 1.08,
        "max_tokens": 300,
    }

    try:
        req = urllib.request.Request(
            url,
            data=json.dumps(req_body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
        content = (
            ((raw.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        ).strip()
        if content:
            return {
                "mode": "llm",
                "model": raw.get("model") or model_name,
                "summary": content,
                "synthesized_at": ts,
            }
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError) as exc:
        logger.warning("Local LLM nightly synthesis unavailable, fallback to rules: %s", type(exc).__name__)

    return {
        "mode": "rule_fallback",
        "model": None,
        "summary": _build_rule_fallback_summary(merged_record),
        "synthesized_at": ts,
    }


def consolidate_date(
    store,
    visit_date: Optional[str] = None,
    *,
    use_llm: bool = True,
    llm_fn: Optional[Callable[[Dict[str, Any], List[Dict[str, Any]]], Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """夜間批次彙整指定日期所有病患的多版本為每人每日唯一正式檔（JSON + MD）。"""
    target_date = visit_date or today_taipei_str()
    processed: List[Dict[str, Any]] = []
    skipped = 0

    for patient_key in store.list_patients():
        versions = store.list_daily_versions(patient_key, target_date)
        if not versions:
            skipped += 1
            continue

        preliminary = merge_daily_versions(versions, consolidation_state="nightly_finalized")
        if use_llm:
            synth = (llm_fn or synthesize_with_local_llm)(preliminary, versions)
        else:
            synth = {
                "mode": "rule_fallback",
                "model": None,
                "summary": _build_rule_fallback_summary(preliminary),
                "synthesized_at": now_taipei_iso(),
            }

        finalized = merge_daily_versions(
            versions,
            consolidation_state="nightly_finalized",
            nightly_synthesis=synth,
        )
        md_text = render_archive_markdown(finalized)
        result = store.write_daily_official(patient_key, target_date, finalized, md_text)

        from .toolbox_push import push_archive_to_doctor_toolbox

        push_res = push_archive_to_doctor_toolbox(finalized, base_dir=store.base_dir)
        processed.append(
            {
                "patient_key": patient_key,
                "visit_date": target_date,
                "version_count": len(versions),
                "synthesis_mode": synth.get("mode"),
                "sha256": result["sha256"],
                "toolbox_push_status": push_res.get("status"),
            }
        )

    from .toolbox_push import flush_toolbox_outbox

    outbox_res = flush_toolbox_outbox(store.base_dir)
    return {
        "status": "ok",
        "visit_date": target_date,
        "processed_count": len(processed),
        "skipped_count": skipped,
        "processed": processed,
        "toolbox_outbox_flush": outbox_res,
    }


def main(argv: Optional[List[str]] = None) -> int:
    from .store import PatientArchiveStore

    parser = argparse.ArgumentParser(description="夜間整併病患當日多版本臨床歸檔（JSON + MD）")
    parser.add_argument("--date", default=None, help="指定就醫日期 YYYY-MM-DD（預設台北時間今日）")
    parser.add_argument("--base-dir", default=None, help="歸檔根目錄（預設 data/patient_archives）")
    parser.add_argument("--no-llm", action="store_true", help="停用本地 LLM，僅使用純規則整併")
    args = parser.parse_args(argv)

    store = PatientArchiveStore(Path(args.base_dir) if args.base_dir else None)
    report = consolidate_date(store, args.date, use_llm=not args.no_llm)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
