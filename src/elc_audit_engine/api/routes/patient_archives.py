"""Patient clinical archive REST API for Elcinsurrence analytics, Doctor Toolbox & CRM."""

from __future__ import annotations

from flask import Blueprint, Response, jsonify, request

from elc_audit_engine.patient_archives import (
    consolidate_date,
    flush_toolbox_outbox,
    get_default_archive_store,
    push_archive_async,
)

bp = Blueprint("patient_archives", __name__)


@bp.route("/api/patient-archives/save", methods=["POST"])
def save_patient_archive_version():
    """儲存一版病患臨床分析（JSON + MD 雙檔），並即時更新當日唯一正式歸檔。"""
    data = request.get_json(silent=True) or {}
    patient_key = str(data.get("patient_key") or "").strip()
    visit_date = str(data.get("visit_date") or "").strip()
    if not patient_key or not visit_date:
        return jsonify({"status": "error", "message": "patient_key and visit_date are required"}), 400

    store = get_default_archive_store()
    try:
        saved = store.save_version(
            patient_key=patient_key,
            visit_date=visit_date,
            clinic_id=str(data.get("clinic_id") or "default"),
            crm_chart_no=data.get("crm_chart_no"),
            cycle_id=data.get("cycle_id"),
            doctor_id=data.get("doctor_id"),
            source=str(data.get("source") or "tab5_manual"),
            soap=data.get("soap"),
            icd10_codes=data.get("icd10_codes") or data.get("diagnoses"),
            proposed_orders=data.get("proposed_orders"),
            extracted_care_plan=data.get("extracted_care_plan"),
            rationality=data.get("rationality") or data.get("rationality_result"),
            handoff=data.get("handoff") or data.get("handoff_sheet"),
            selfpay=data.get("selfpay") or data.get("selfpay_result"),
            physician_decisions=data.get("physician_decisions"),
            selfpay_feedback=data.get("selfpay_feedback"),
        )
    except ValueError as exc:
        return jsonify({"status": "error", "message": str(exc)}), 400

    push_archive_async(saved["daily_record"], base_dir=store.base_dir)
    return jsonify(
        {
            "status": "ok",
            "archive_id": saved["archive_id"],
            "patient_key": saved["patient_key"],
            "visit_date": saved["visit_date"],
            "version": saved["version"],
            "version_id": saved["version_id"],
            "version_count": saved["version_count"],
            "consolidation_state": saved["consolidation_state"],
            "sha256": saved["sha256"],
        }
    ), 200


@bp.route("/api/patient-archives/stats", methods=["GET"])
def get_patient_archive_stats():
    """跨病患／跨區間歸檔統計（供 Elcinsurrence 回顧統計與 Doctor Toolbox 儀表板）。"""
    date_from = request.args.get("date_from") or None
    date_to = request.args.get("date_to") or None
    patient_key = request.args.get("patient_key") or None
    store = get_default_archive_store()
    try:
        stats = store.compute_stats(
            date_from=date_from,
            date_to=date_to,
            patient_key=patient_key,
        )
    except ValueError as exc:
        return jsonify({"status": "error", "message": str(exc)}), 400
    return jsonify({"status": "ok", "stats": stats}), 200


@bp.route("/api/patient-archives/consolidate", methods=["POST"])
def trigger_patient_archive_consolidation():
    """手動或排程觸發指定日期的多版本整併（每人每日最多 1 份正式檔）。"""
    data = request.get_json(silent=True) or {}
    visit_date = data.get("visit_date") or None
    use_llm = bool(data.get("use_llm", True))
    store = get_default_archive_store()
    try:
        report = consolidate_date(store, visit_date=visit_date, use_llm=use_llm)
    except ValueError as exc:
        return jsonify({"status": "error", "message": str(exc)}), 400
    return jsonify(report), 200


@bp.route("/api/patient-archives/push-toolbox", methods=["POST"])
def flush_patient_archives_to_toolbox():
    """補送所有暫存於本機 outbox 之歸檔至 Doctor Toolbox 雲端／API。"""
    store = get_default_archive_store()
    res = flush_toolbox_outbox(store.base_dir)
    return jsonify(res), 200


@bp.route("/api/patient-archives/<patient_key>", methods=["GET"])
def get_patient_archive_timeline(patient_key: str):
    """查詢指定病患的跨次歸檔時間軸（供 Doctor Toolbox / CRM / Elcinsurrence）。"""
    store = get_default_archive_store()
    try:
        idx = store.get_patient_index(patient_key)
    except ValueError as exc:
        return jsonify({"status": "error", "message": str(exc)}), 400
    if idx is None:
        return jsonify({"status": "error", "message": "patient archive not found"}), 404
    return jsonify({"status": "ok", "archive_index": idx}), 200


@bp.route("/api/patient-archives/<patient_key>/<visit_date>", methods=["GET"])
def get_patient_daily_archive(patient_key: str, visit_date: str):
    """讀取病患當日唯一正式歸檔（format=json 預設，或 format=md）。"""
    fmt = str(request.args.get("format") or "json").strip().lower()
    if fmt not in {"json", "md"}:
        return jsonify({"status": "error", "message": "format must be json or md"}), 400

    store = get_default_archive_store()
    try:
        content = store.get_daily_archive(patient_key, visit_date, fmt=fmt)
    except ValueError as exc:
        return jsonify({"status": "error", "message": str(exc)}), 400
    if content is None:
        return jsonify({"status": "error", "message": "daily archive not found"}), 404

    if fmt == "md":
        return Response(content, status=200, mimetype="text/markdown; charset=utf-8")
    return jsonify({"status": "ok", "archive": content}), 200


@bp.route("/api/patient-archives/<patient_key>/<visit_date>/versions", methods=["GET"])
def list_patient_daily_versions(patient_key: str, visit_date: str):
    """列出病患當日所有原始版本（v1, v2...）以供追溯。"""
    store = get_default_archive_store()
    try:
        versions = store.list_daily_versions(patient_key, visit_date)
    except ValueError as exc:
        return jsonify({"status": "error", "message": str(exc)}), 400
    return jsonify(
        {
            "status": "ok",
            "patient_key": patient_key,
            "visit_date": visit_date,
            "version_count": len(versions),
            "versions": versions,
        }
    ), 200
