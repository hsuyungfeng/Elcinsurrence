"""ClinicAssist Phase 10 Clinical Decision Brain API blueprint for Elcinsurrence."""

from __future__ import annotations

import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

from flask import Blueprint, jsonify, request

from ..context import case_store

bp = Blueprint("clinic_assist", __name__)


def _get_clinic_assist_root() -> Path:
    env_root = os.environ.get("CLINIC_ASSIST_ROOT", "").strip()
    if env_root:
        return Path(env_root)
    return Path("/home/hsu/Desktop/ClinicAssist")


@bp.route("/api/clinic-assist/rationality/audit", methods=["POST"])
def clinic_assist_rationality_audit():
    """組裝 ClinicalSnapshot 並執行處方合理性最終檢驗。"""
    data = request.get_json(silent=True) or {}
    patient_key = str(data.get("patient_key") or "").strip()
    visit_date = str(data.get("visit_date") or "").strip()
    if not patient_key or not visit_date:
        return jsonify({"status": "error", "message": "patient_key and visit_date are required"}), 400

    ca_root = str(_get_clinic_assist_root())
    if ca_root not in sys.path:
        sys.path.insert(0, ca_root)
    from src.clinic_assist.clinic_config import get_default_clinic_id
    from src.clinic_assist.clinical_snapshot import build_clinical_snapshot
    from src.clinic_assist.rationality_auditor import audit_prescription_rationality

    clinic_id = str(data.get("clinic_id") or get_default_clinic_id())
    conn = sqlite3.connect(str(case_store().db_path), timeout=3.0)
    conn.row_factory = sqlite3.Row
    try:
        snapshot = build_clinical_snapshot(
            conn=conn,
            patient_key=patient_key,
            visit_date=visit_date,
            intake_id=data.get("intake_id"),
            consult_id=data.get("consult_id"),
            diagnoses=data.get("diagnoses"),
            proposed_orders=data.get("proposed_orders"),
            soap=data.get("soap"),
        )
        result = audit_prescription_rationality(
            conn=conn,
            snapshot=snapshot,
            clinic_id=clinic_id,
            consult_id=data.get("consult_id"),
            intake_id=data.get("intake_id"),
        )
    finally:
        conn.close()
    return jsonify({"status": "ok", "result": result}), 200


@bp.route("/api/clinic-assist/rationality/<audit_id>/decision", methods=["POST"])
def clinic_assist_rationality_decision(audit_id: str):
    """記錄醫師採納或覆寫理由並寫入學習事件。"""
    data = request.get_json(silent=True) or {}
    decision = str(data.get("decision") or "").strip()
    if decision not in {"accepted", "overridden"}:
        return jsonify({"status": "error", "message": "decision must be accepted or overridden"}), 400

    ca_root = str(_get_clinic_assist_root())
    if ca_root not in sys.path:
        sys.path.insert(0, ca_root)
    from src.clinic_assist.clinic_config import get_default_clinic_id
    from src.clinic_assist.rationality_auditor import record_rationality_decision

    clinic_id = str(data.get("clinic_id") or get_default_clinic_id())
    conn = sqlite3.connect(str(case_store().db_path), timeout=3.0)
    try:
        res = record_rationality_decision(
            conn=conn,
            audit_id=audit_id,
            decision=decision,
            override_reason=data.get("override_reason"),
            clinic_id=clinic_id,
        )
    except KeyError:
        return jsonify({"status": "error", "message": "audit_id not found"}), 404
    finally:
        conn.close()
    return jsonify({"status": "ok", "decision": res}), 200


@bp.route("/api/clinic-assist/handoffs/generate", methods=["POST"])
def clinic_assist_handoffs_generate():
    """彙整歷次 SOAP + 外院摘要 + 已核准準則，產出跨次交班本。"""
    data = request.get_json(silent=True) or {}
    patient_key = str(data.get("patient_key") or "").strip()
    visit_date = str(data.get("visit_date") or "").strip()
    if not patient_key or not visit_date:
        return jsonify({"status": "error", "message": "patient_key and visit_date are required"}), 400

    ca_root = str(_get_clinic_assist_root())
    if ca_root not in sys.path:
        sys.path.insert(0, ca_root)
    from src.clinic_assist.clinic_config import get_default_clinic_id
    from src.clinic_assist.clinical_snapshot import build_clinical_snapshot
    from src.clinic_assist.handoff_engine import generate_handoff_sheet

    clinic_id = str(data.get("clinic_id") or get_default_clinic_id())
    conn = sqlite3.connect(str(case_store().db_path), timeout=3.0)
    conn.row_factory = sqlite3.Row
    try:
        snapshot = build_clinical_snapshot(
            conn=conn,
            patient_key=patient_key,
            visit_date=visit_date,
            intake_id=data.get("intake_id"),
            consult_id=data.get("consult_id"),
            diagnoses=data.get("diagnoses"),
            proposed_orders=data.get("proposed_orders"),
            soap=data.get("soap"),
        )
        handoff = generate_handoff_sheet(
            conn=conn,
            snapshot=snapshot,
            clinic_id=clinic_id,
            consult_id=data.get("consult_id"),
            intake_id=data.get("intake_id"),
        )
    finally:
        conn.close()
    return jsonify({"status": "ok", "handoff": handoff}), 200


@bp.route("/api/clinic-assist/handoffs/patient/<patient_key>", methods=["GET"])
def clinic_assist_handoffs_by_patient(patient_key: str):
    """查詢病患歷次交班本時間軸。"""
    conn = sqlite3.connect(str(case_store().db_path), timeout=3.0)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT handoff_id, clinic_id, patient_key, consult_id, intake_id, visit_date,
                   today_procedures_json, future_plan_json, plan_rationality_json,
                   next_visit_checklist_json, red_flag_warnings_json, guideline_refs_json,
                   his_writeback_state, crm_preschedule_outbox_id, llm_used, llm_degraded,
                   created_at, updated_at
            FROM clinic_assist_handoffs
            WHERE patient_key = ?
            ORDER BY visit_date DESC, created_at DESC
            LIMIT 20
            """,
            (patient_key,),
        ).fetchall()
    finally:
        conn.close()
    return jsonify({"status": "ok", "handoffs": [dict(r) for r in rows]}), 200


@bp.route("/api/clinic-assist/handoffs/<handoff_id>/dispatch", methods=["POST"])
def clinic_assist_handoffs_dispatch(handoff_id: str):
    """依醫師確認執行 HIS 備忘欄回寫、採納記錄或派送至 CRM Outbox。"""
    data = request.get_json(silent=True) or {}
    action = str(data.get("action") or "").strip()
    if action not in {"his_writeback", "crm_preschedule", "accept"}:
        return jsonify({"status": "error", "message": "action must be his_writeback, crm_preschedule, or accept"}), 400

    ca_root = str(_get_clinic_assist_root())
    if ca_root not in sys.path:
        sys.path.insert(0, ca_root)
    from src.clinic_assist.clinic_config import get_default_clinic_id
    from src.clinic_assist.handoff_engine import (
        dispatch_handoff_to_crm_outbox,
        record_handoff_acceptance,
    )
    from src.clinic_assist.sync_repo import OutboxConflictError

    clinic_id = str(data.get("clinic_id") or get_default_clinic_id())
    conn = sqlite3.connect(str(case_store().db_path), timeout=3.0)
    try:
        if action == "accept":
            accepted = bool(data.get("accepted", True))
            patient_key = str(data.get("patient_key") or "").strip()
            if not patient_key:
                row = conn.execute(
                    "SELECT patient_key FROM clinic_assist_handoffs WHERE handoff_id = ?",
                    (handoff_id,),
                ).fetchone()
                patient_key = str(row[0]).strip() if row and row[0] else ""
            if not patient_key:
                return jsonify({"status": "error", "message": "patient_key is required for accept"}), 400
            record_handoff_acceptance(
                conn=conn,
                handoff_id=handoff_id,
                patient_key=patient_key,
                accepted=accepted,
                clinic_id=clinic_id,
            )
            return jsonify({
                "ok": True,
                "handoff_id": handoff_id,
                "event_domain": "handoff_accept",
                "accepted": accepted,
            }), 200

        if action == "his_writeback":
            now_iso = datetime.now().isoformat()
            cur = conn.execute(
                "UPDATE clinic_assist_handoffs SET his_writeback_state = 'queued', updated_at = ? WHERE handoff_id = ?",
                (now_iso, handoff_id),
            )
            if cur.rowcount == 0:
                return jsonify({"status": "error", "message": "handoff_id not found"}), 404
            conn.commit()
            return jsonify({"status": "ok", "action": "his_writeback", "his_writeback_state": "queued"}), 200

        patient_key = str(data.get("patient_key") or "").strip()
        if not patient_key:
            return jsonify({"status": "error", "message": "patient_key is required for crm_preschedule"}), 400
        dry_run = bool(data.get("dry_run", True))
        try:
            res = dispatch_handoff_to_crm_outbox(
                conn=conn,
                handoff_id=handoff_id,
                patient_key=patient_key,
                clinic_id=clinic_id,
                crm_chart_no=data.get("crm_chart_no"),
                lead_id=data.get("lead_id"),
                suggested_date=data.get("suggested_date"),
                dry_run=dry_run,
            )
        except OutboxConflictError as exc:
            return jsonify({"status": "error", "message": str(exc)}), 409
        except ValueError as exc:
            return jsonify({"status": "error", "message": str(exc)}), 400
        except KeyError:
            return jsonify({"status": "error", "message": "handoff_id not found"}), 404
    finally:
        conn.close()
    return jsonify({
        "ok": True,
        "status": "ok",
        "handoff_id": handoff_id,
        "outbox_id": res["outbox_id"],
        "state": res.get("state", "dry_run"),
        "dry_run": res.get("dry_run", dry_run),
        "dispatch": res,
    }), 200


@bp.route("/api/clinic-assist/selfpay/companion", methods=["POST"])
def clinic_assist_selfpay_companion():
    """產出臨床自費互補建議（院內品項 + 文獻非處方 <= 2）。"""
    data = request.get_json(silent=True) or {}
    ca_root = str(_get_clinic_assist_root())
    if ca_root not in sys.path:
        sys.path.insert(0, ca_root)
    from src.clinic_assist.clinic_config import get_default_clinic_id
    from src.clinic_assist.selfpay_analyzer import recommend_clinical_selfpay_companion

    clinic_id = str(data.get("clinic_id") or get_default_clinic_id())
    rationality_result = data.get("rationality_audit") or data.get("rationality_result")
    handoff_sheet = data.get("handoff") or data.get("handoff_sheet")
    literature_suggestions = data.get("literature_suggestions")
    conn = sqlite3.connect(str(case_store().db_path), timeout=3.0)
    try:
        res = recommend_clinical_selfpay_companion(
            conn=conn,
            clinic_id=clinic_id,
            rationality_result=rationality_result,
            handoff_sheet=handoff_sheet,
            literature_suggestions=literature_suggestions,
        )
    finally:
        conn.close()
    lit = list(res.get("literature_recommendations") or [])[:2]
    return jsonify({
        "ok": True,
        "clinic_catalog": list(res.get("catalog_recommendations") or []),
        "literature_non_formulary": lit,
    }), 200


@bp.route("/api/clinic-assist/selfpay/companion/feedback", methods=["POST"])
def clinic_assist_selfpay_companion_feedback():
    """記錄醫師對自費互補建議的採納／略過回饋（冪等 upsert）。"""
    data = request.get_json(silent=True) or {}
    source_ref_id = str(data.get("source_ref_id") or "").strip()
    item_key = str(data.get("item_key") or "").strip()
    if not source_ref_id or not item_key:
        return jsonify({"status": "error", "message": "source_ref_id and item_key are required"}), 400

    ca_root = str(_get_clinic_assist_root())
    if ca_root not in sys.path:
        sys.path.insert(0, ca_root)
    from src.clinic_assist.clinic_config import get_default_clinic_id
    from src.clinic_assist.selfpay_analyzer import record_selfpay_clinical_feedback

    clinic_id = str(data.get("clinic_id") or get_default_clinic_id())
    accepted = bool(data.get("accepted", True))
    patient_key = str(data.get("patient_key") or source_ref_id).strip()
    conn = sqlite3.connect(str(case_store().db_path), timeout=3.0)
    try:
        record_selfpay_clinical_feedback(
            conn=conn,
            item_key=item_key,
            patient_key=patient_key,
            accepted=accepted,
            source_ref_id=source_ref_id,
            clinic_id=clinic_id,
        )
    finally:
        conn.close()
    return jsonify({
        "ok": True,
        "event_domain": "selfpay_clinical_feedback",
        "item_key": item_key,
        "accepted": accepted,
    }), 200
