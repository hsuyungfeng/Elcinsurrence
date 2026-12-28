"""健保雲端病歷 2.0 唯讀擷取與 2/3 核對 API 路由。"""

from __future__ import annotations

import logging
import os

from flask import Blueprint, current_app, jsonify, request

from elc_audit_engine.nhi_cloud import (
    NhiCloudSummaryWorker,
    get_default_nhi_cloud_store,
)

logger = logging.getLogger("elc_audit_engine.api.nhi_cloud")

bp = Blueprint("nhi_cloud", __name__)

MAX_INGEST_BYTES = 2 * 1024 * 1024  # 2 MB


def _get_store():
    store = current_app.config.get("NHI_CLOUD_STORE")
    if store is None:
        store = get_default_nhi_cloud_store()
    return store


def _get_worker():
    worker = current_app.config.get("NHI_CLOUD_WORKER")
    if worker is None:
        worker = NhiCloudSummaryWorker(_get_store())
        current_app.config["NHI_CLOUD_WORKER"] = worker
    return worker


@bp.route("/api/nhi-cloud/health", methods=["GET"])
def health():
    """擴充套件連線健康檢查（不洩漏金鑰或個資）。"""
    llm_base = os.environ.get("ELC_LOCAL_LLM_BASE_URL", "http://127.0.0.1:8080")
    return jsonify({
        "status": "ok",
        "service": "nhi_cloud",
        "llm_configured": bool(llm_base),
    }), 200


@bp.route("/api/nhi-cloud/ingest", methods=["POST"])
def ingest():
    """接收瀏覽器擴充上傳的病患識別與近 1 年結構化資料，寫入並排入摘要佇列。"""
    if request.content_length is not None and request.content_length > MAX_INGEST_BYTES:
        return jsonify({"status": "error", "message": "payload too large"}), 413

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"status": "error", "message": "invalid JSON payload"}), 400

    identity = payload.get("patient") or payload.get("identity") or {}
    if not isinstance(identity, dict):
        identity = {}
    name = identity.get("name") or payload.get("name")
    national_id = identity.get("national_id") or payload.get("national_id")
    dob = identity.get("dob") or payload.get("dob")
    source_pc = str(payload.get("source_pc") or "")
    records = payload.get("records")
    if not isinstance(records, dict):
        records = {}

    if not any([name, national_id, dob]):
        return jsonify({"status": "error", "message": "missing patient identity"}), 400

    store = _get_store()
    meta = store.ingest_snapshot(
        name=name,
        national_id=national_id,
        dob=dob,
        records=records,
        source_pc=source_pc,
    )
    snapshot_id = meta["snapshot_id"]
    worker = _get_worker()
    worker.enqueue(snapshot_id, records)

    logger.info("nhi_cloud ingest snapshot_id=%s source_pc=%s", snapshot_id, source_pc[:32])
    return jsonify({
        "status": "ok",
        "snapshot_id": snapshot_id,
        "masked_label": meta["masked_label"],
        "summary_status": meta["summary_status"],
        "captured_at": meta["captured_at"],
    }), 201


@bp.route("/api/nhi-cloud/match", methods=["POST"])
def match():
    """嚴格 3 取 2 病患核對，命中回傳遮罩資訊與 1 年摘要（不回傳原始身分證）。"""
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"status": "error", "message": "invalid JSON payload"}), 400

    store = _get_store()
    result = store.match_patient_2of3(
        name=payload.get("name"),
        national_id=payload.get("national_id"),
        dob=payload.get("dob"),
    )
    if result.get("matched"):
        logger.info(
            "nhi_cloud match hit snapshot_id=%s matched_fields_count=%d summary_source=%s",
            result["snapshot"]["snapshot_id"],
            result["matched_fields_count"],
            result["snapshot"].get("summary_source", ""),
        )
        return jsonify({"status": "ok", **result}), 200

    logger.info("nhi_cloud match miss reason=%s", result.get("reason", "unknown"))
    return jsonify({"status": "ok", **result}), 200


@bp.route("/api/nhi-cloud/recent", methods=["GET"])
def recent():
    """取得近期遮罩清單（預設 24 小時內最多 50 筆）。"""
    try:
        hours = int(request.args.get("hours", "24"))
    except ValueError:
        hours = 24
    try:
        limit = int(request.args.get("limit", "50"))
    except ValueError:
        limit = 50

    store = _get_store()
    items = store.list_recent_masked(hours=hours, limit=limit)
    return jsonify({"status": "ok", "items": items}), 200


@bp.route("/api/nhi-cloud/snapshots/<snapshot_id>", methods=["GET"])
def get_snapshot(snapshot_id: str):
    """查詢單筆快照的摘要狀態與內容（不回傳原始病歷明細）。"""
    store = _get_store()
    snap = store.get_snapshot(snapshot_id, include_records=False)
    if snap is None:
        return jsonify({"status": "error", "message": "snapshot not found"}), 404
    return jsonify({"status": "ok", "snapshot": snap}), 200
