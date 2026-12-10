"""ClinicAssist Phase 1 pre-intake API blueprint for Elcinsurrence."""

from __future__ import annotations

import json
import logging
import os
import re
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from flask import Blueprint, current_app, jsonify, request, send_from_directory

from elc_audit_engine.api.context import case_store

bp = Blueprint("clinic_assist", __name__)
logger = logging.getLogger(__name__)

MAX_PRE_INTAKE_BYTES = 1_048_576
_INTAKE_ID_RE = re.compile(r"^CA-[0-9a-f]{16}$")
_VALID_TIERS = {"high_priority", "medium", "routine"}
_TAIPEI_TZ = ZoneInfo("Asia/Taipei")


def _get_clinic_assist_root() -> Path:
    env_root = os.environ.get("CLINIC_ASSIST_ROOT", "").strip()
    if env_root:
        return Path(env_root)
    return Path("/home/hsu/Desktop/ClinicAssist")


def _load_clinic_assist_modules() -> tuple[Any, Any, Any]:
    """Dynamically import ClinicAssist modules without caching 503 failures."""
    root = _get_clinic_assist_root()
    if not (root / "src" / "clinic_assist" / "service.py").exists():
        raise ImportError(f"ClinicAssist root not available: {root}")
    root_str = str(root)
    if root_str not in sys.path:
        sys.path.insert(0, root_str)

    from src.clinic_assist.identity import ValidationError  # type: ignore[import-not-found]
    from src.clinic_assist.repository import ClinicAssistRepository  # type: ignore[import-not-found]
    from src.clinic_assist.service import PreIntakeService  # type: ignore[import-not-found]

    return PreIntakeService, ClinicAssistRepository, ValidationError


@bp.route("/clinic-assist", methods=["GET"])
def clinic_assist_page() -> Any:
    static_dir = Path(current_app.static_folder or "static")
    return send_from_directory(str(static_dir), "clinic_assist.html")


@bp.route("/api/clinic-assist/pre-intake", methods=["POST"])
def post_pre_intake() -> Any:
    try:
        PreIntakeService, _, ValidationError = _load_clinic_assist_modules()
    except ImportError:
        return jsonify({"status": "error", "error": "ClinicAssist module unavailable"}), 503

    raw = request.stream.read(MAX_PRE_INTAKE_BYTES + 1)
    if len(raw) > MAX_PRE_INTAKE_BYTES:
        return jsonify({"status": "error", "error": "Payload too large (max 1MB)"}), 413

    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return jsonify({"status": "error", "error": "Invalid UTF-8 JSON body"}), 400

    if not isinstance(payload, dict):
        return jsonify({"status": "error", "error": "JSON body must be an object"}), 400

    db_path = case_store().db_path
    service = PreIntakeService(db_path=db_path)
    try:
        result = service.process_pre_intake(payload)
    except ValidationError as exc:
        return jsonify({"status": "error", "error": str(exc)}), 400

    score = result.get("score") or {}
    logger.info(
        "clinic_assist_pre_intake intake_id=%s visit_date=%s tier=%s total_score=%s",
        result.get("intake_id"),
        result.get("visit_date"),
        score.get("tier"),
        score.get("total_score"),
    )
    return jsonify(result), 200


@bp.route("/api/clinic-assist/pre-intakes", methods=["GET"])
def list_pre_intakes() -> Any:
    try:
        _, ClinicAssistRepository, _ = _load_clinic_assist_modules()
    except ImportError:
        return jsonify({"status": "error", "error": "ClinicAssist module unavailable"}), 503

    visit_date = request.args.get("visit_date", "").strip()
    if not visit_date:
        visit_date = datetime.now(_TAIPEI_TZ).date().isoformat()
    else:
        if len(visit_date) != 10:
            return jsonify({"status": "error", "error": "Invalid visit_date"}), 400
        try:
            date.fromisoformat(visit_date)
        except ValueError:
            return jsonify({"status": "error", "error": "Invalid visit_date"}), 400

    tier = request.args.get("tier", "").strip() or None
    if tier is not None and tier not in _VALID_TIERS:
        return jsonify({"status": "error", "error": "Invalid tier"}), 400

    raw_limit = request.args.get("limit", "100").strip()
    try:
        limit = int(raw_limit)
    except ValueError:
        return jsonify({"status": "error", "error": "Invalid limit"}), 400
    if limit < 1 or limit > 500:
        return jsonify({"status": "error", "error": "limit must be between 1 and 500"}), 400

    repo = ClinicAssistRepository(case_store().db_path)
    items = repo.list_pre_intakes(visit_date=visit_date, tier=tier, limit=limit)
    return jsonify({"status": "ok", "visit_date": visit_date, "items": items}), 200


@bp.route("/api/clinic-assist/pre-intakes/<intake_id>", methods=["GET"])
def get_pre_intake(intake_id: str) -> Any:
    try:
        _, ClinicAssistRepository, _ = _load_clinic_assist_modules()
    except ImportError:
        return jsonify({"status": "error", "error": "ClinicAssist module unavailable"}), 503

    if not _INTAKE_ID_RE.match(intake_id):
        return jsonify({"status": "error", "error": "Invalid intake_id format"}), 400

    repo = ClinicAssistRepository(case_store().db_path)
    item = repo.get_pre_intake(intake_id)
    if item is None:
        return jsonify({"status": "error", "error": "Not found"}), 404
    return jsonify({"status": "ok", "item": item}), 200
