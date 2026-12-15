"""ClinicAssist Phase 1 pre-intake API blueprint for Elcinsurrence."""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from flask import Blueprint, current_app, jsonify, request, send_from_directory

from ..context import case_store

bp = Blueprint("clinic_assist", __name__)
logger = logging.getLogger(__name__)

MAX_PRE_INTAKE_BYTES = 1_048_576
_INTAKE_ID_RE = re.compile(r"^CA-[0-9a-f]{16}$")
_CONSULT_ID_RE = re.compile(r"^CON-[0-9a-f]{16}$")
_CYCLE_ID_RE = re.compile(r"^[0-9a-f]{32}$")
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

    payload, err = _read_json_body_limited()
    if err is not None:
        return err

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


def _read_json_body_limited(
    *, allow_empty: bool = False, max_bytes: int = MAX_PRE_INTAKE_BYTES
) -> tuple[dict[str, Any] | None, tuple[Any, int] | None]:
    chunks: list[bytes] = []
    total = 0
    limit = max_bytes + 1
    while total < limit:
        chunk = request.stream.read(min(65536, limit - total))
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    if total > max_bytes:
        return None, (jsonify({"status": "error", "error": f"Payload too large (max {max_bytes} bytes)"}), 413)
    raw = b"".join(chunks)
    if not raw.strip() and allow_empty:
        return {}, None
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, (jsonify({"status": "error", "error": "Invalid UTF-8 JSON body"}), 400)
    if not isinstance(payload, dict):
        return None, (jsonify({"status": "error", "error": "JSON body must be an object"}), 400)
    return payload, None


@bp.route("/api/clinic-assist/consult/advise", methods=["POST"])
def post_consult_advise() -> Any:
    try:
        _load_clinic_assist_modules()
        from src.clinic_assist.consult_service import ConsultService  # type: ignore[import-not-found]
        from src.clinic_assist.identity import ValidationError  # type: ignore[import-not-found]
    except ImportError:
        return jsonify({"status": "error", "error": "ClinicAssist module unavailable"}), 503

    payload, err = _read_json_body_limited()
    if err is not None:
        return err
    assert payload is not None

    db_path = case_store().db_path
    soap_draft_warning: str | None = None
    cycle_id = (payload.get("cycle_id") or "").strip()
    if cycle_id:
        if not _CYCLE_ID_RE.match(cycle_id):
            return jsonify({"status": "error", "error": "Invalid cycle_id format"}), 400
        import sqlite3

        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            cyc = conn.execute(
                "SELECT draft_id FROM recording_cycles WHERE cycle_id = ?",
                (cycle_id,),
            ).fetchone()
            if cyc is None:
                return jsonify({"status": "error", "error": "cycle_not_found"}), 404
            draft_id = cyc["draft_id"]
            if not draft_id:
                return jsonify({"status": "error", "error": "cycle_draft_not_ready"}), 409
            draft = conn.execute(
                "SELECT state FROM soap_drafts WHERE draft_id = ?",
                (draft_id,),
            ).fetchone()
            if draft is not None:
                if draft["state"] == "rejected":
                    return jsonify({"status": "error", "error": "soap_draft_rejected"}), 409
                if draft["state"] in ("quality_failed", "needs_review"):
                    soap_draft_warning = f"soap_draft_{draft['state']}"
        finally:
            conn.close()

    service = ConsultService(db_path=db_path)
    try:
        result = service.advise(payload)
    except ValidationError as exc:
        return jsonify({"status": "error", "error": str(exc)}), 400

    if soap_draft_warning:
        result["soap_draft_warning"] = soap_draft_warning

    logger.info(
        "clinic_assist_consult_advise consult_id=%s state=%s llm_used=%s",
        result.get("consult_id"),
        result.get("state"),
        result.get("llm_used"),
    )
    return jsonify(result), 200


@bp.route("/api/clinic-assist/consults/<consult_id>", methods=["GET"])
def get_consult(consult_id: str) -> Any:
    try:
        _load_clinic_assist_modules()
        from src.clinic_assist.consult_repo import ConsultRepository  # type: ignore[import-not-found]
    except ImportError:
        return jsonify({"status": "error", "error": "ClinicAssist module unavailable"}), 503

    if not _CONSULT_ID_RE.match(consult_id):
        return jsonify({"status": "error", "error": "Invalid consult_id format"}), 400

    repo = ConsultRepository(case_store().db_path)
    item = repo.get_consult(consult_id)
    if item is None:
        return jsonify({"status": "error", "error": "Not found"}), 404
    return jsonify({"status": "ok", "item": item}), 200


@bp.route("/api/clinic-assist/consults/<consult_id>/backfill", methods=["POST"])
def post_consult_backfill(consult_id: str) -> Any:
    try:
        _load_clinic_assist_modules()
        from src.clinic_assist.consult_repo import (  # type: ignore[import-not-found]
            ConsultConflictError,
            ConsultNotFoundError,
            ConsultRepository,
        )
        from src.clinic_assist.presubmission import normalize_soap  # type: ignore[import-not-found]
    except ImportError:
        return jsonify({"status": "error", "error": "ClinicAssist module unavailable"}), 503

    if not _CONSULT_ID_RE.match(consult_id):
        return jsonify({"status": "error", "error": "Invalid consult_id format"}), 400

    payload, err = _read_json_body_limited()
    if err is not None:
        return err
    assert payload is not None

    target_machine_id = str(payload.get("target_machine_id") or "").strip()
    if not target_machine_id:
        return jsonify({"status": "error", "error": "target_machine_id is required"}), 400

    confirmed = payload.get("confirmed")
    if not isinstance(confirmed, dict):
        return jsonify({"status": "error", "error": "confirmed object is required"}), 400

    store = case_store()
    repo = ConsultRepository(store.db_path)
    now_iso = datetime.now(_TAIPEI_TZ).isoformat()

    try:
        p1 = repo.begin_backfill_phase1(
            consult_id=consult_id,
            confirmed=confirmed,
            target_machine_id=target_machine_id,
            now_iso=now_iso,
        )
    except ConsultNotFoundError:
        return jsonify({"status": "error", "error": "Not found"}), 404
    except ConsultConflictError as exc:
        return jsonify({"status": "error", "error": exc.error_code, **exc.detail}), 409

    job_id = p1["job_id"]
    if p1.get("already_queued"):
        return jsonify(
            {
                "status": "ok",
                "consult_id": consult_id,
                "state": p1["state"],
                "his_job_id": job_id,
                "already_queued": True,
            }
        ), 200

    norm_soap = normalize_soap(confirmed.get("soap"))
    minimal_payload = {
        "machine_id": target_machine_id,
        "consult_id": consult_id,
        "case_payload": {
            "soap": {
                "s": norm_soap["S"],
                "o": norm_soap["O"],
                "a": norm_soap["A"],
                "p": norm_soap["P"],
            },
            "write_soap_only": True,
        },
    }

    from elc_audit_engine import bridge_queue

    bridge_queue.ensure_job(
        store,
        job_id=job_id,
        s_type_code="HIS_PUSH",
        target_id=consult_id,
        actor="clinic_assist",
        extra_payload=minimal_payload,
    )

    updated = repo.complete_backfill_phase3(
        consult_id=consult_id,
        job_id=job_id,
        now_iso=datetime.now(_TAIPEI_TZ).isoformat(),
    )
    logger.info(
        "clinic_assist_consult_backfill consult_id=%s state=%s his_job_id=%s",
        consult_id,
        updated["state"],
        updated["his_job_id"],
    )
    return jsonify(
        {
            "status": "ok",
            "consult_id": consult_id,
            "state": updated["state"],
            "his_job_id": updated["his_job_id"],
            "already_queued": False,
        }
    ), 200


def _load_phase3_modules() -> dict[str, Any]:
    """Load Phase 3 ClinicAssist modules using the same sys.path resolution."""
    _load_clinic_assist_modules()
    from src.clinic_assist import (
        crm_schedule_client,
        doctor_toolbox_sync,
        pii_sanitizer,
        selfpay_analyzer,
        sync_repo,
    )

    return {
        "crm": crm_schedule_client,
        "dt_sync": doctor_toolbox_sync,
        "pii": pii_sanitizer,
        "analyzer": selfpay_analyzer,
        "sync_repo": sync_repo,
    }


@bp.route("/api/clinic-assist/selfpay/analyze", methods=["POST"])
def api_clinic_assist_selfpay_analyze():
    payload, err = _read_json_body_limited()
    if err is not None:
        return err
    assert payload is not None

    intake_id = str(payload.get("intake_id") or "").strip() or None
    consult_id = str(payload.get("consult_id") or "").strip() or None
    if not intake_id and not consult_id:
        return jsonify({"status": "error", "error": "intake_id or consult_id is required"}), 400

    mods = _load_phase3_modules()
    analyzer = mods["analyzer"]
    store = case_store()
    try:
        result = analyzer.analyze_selfpay_opportunity(
            store.db_path,
            intake_id=intake_id,
            consult_id=consult_id,
        )
    except analyzer.IntakeNotFoundError:
        return jsonify({"status": "error", "error": "Not found"}), 404
    except analyzer.SelfpayAnalyzerError as exc:
        return jsonify({"status": "error", "error": str(exc)}), 400

    logger.info(
        "clinic_assist_selfpay_analyze analysis_id=%s llm_used=%s llm_degraded=%s",
        result["analysis_id"],
        result["llm_used"],
        result["llm_degraded"],
    )
    return jsonify({"status": "ok", "analysis": result}), 200


@bp.route("/api/clinic-assist/leads/<lead_id>", methods=["PATCH"])
def api_clinic_assist_update_lead(lead_id: str):
    payload, err = _read_json_body_limited()
    if err is not None:
        return err
    assert payload is not None

    mods = _load_phase3_modules()
    sync_repo = mods["sync_repo"]
    store = case_store()
    try:
        updated = sync_repo.update_lead(store.db_path, lead_id, payload)
    except sync_repo.LeadNotFoundError:
        return jsonify({"status": "error", "error": "Lead not found"}), 404
    except ValueError as exc:
        return jsonify({"status": "error", "error": str(exc)}), 400

    logger.info("clinic_assist_lead_updated lead_id=%s status=%s", lead_id, updated.get("lead_status"))
    return jsonify({"status": "ok", "lead": updated}), 200


@bp.route("/api/clinic-assist/sync/doctor-toolbox/backup", methods=["POST"])
def api_clinic_assist_sync_dt_backup():
    payload, err = _read_json_body_limited()
    if err is not None:
        return err
    assert payload is not None

    lead_id = str(payload.get("lead_id") or "").strip()
    if not lead_id:
        return jsonify({"status": "error", "error": "lead_id is required"}), 400
    idem_key = str(payload.get("idempotency_key") or "").strip() or None

    mods = _load_phase3_modules()
    dt_sync = mods["dt_sync"]
    sync_repo = mods["sync_repo"]
    store = case_store()
    try:
        result = dt_sync.backup_selfpay_patient(
            store.db_path,
            lead_id=lead_id,
            idempotency_key=idem_key,
        )
    except sync_repo.LeadNotFoundError:
        return jsonify({"status": "error", "error": "Lead not found"}), 404
    except (dt_sync.NotSelfPayPatientError, sync_repo.OutboxConflictError) as exc:
        return jsonify({"status": "error", "error": str(exc)}), 409
    except ValueError as exc:
        return jsonify({"status": "error", "error": str(exc)}), 400

    logger.info("clinic_assist_dt_backup lead_id=%s status=%s", lead_id, result.get("status"))
    return jsonify({"status": "ok", **result}), 200


@bp.route("/api/clinic-assist/sync/crm/intake", methods=["POST"])
def api_clinic_assist_sync_crm_intake():
    payload, err = _read_json_body_limited()
    if err is not None:
        return err
    assert payload is not None

    lead_id = str(payload.get("lead_id") or "").strip() or None
    crm_chart_no = str(payload.get("crm_chart_no") or "").strip() or None
    facts = payload.get("facts")
    idem_key = str(payload.get("idempotency_key") or "").strip() or None

    mods = _load_phase3_modules()
    crm = mods["crm"]
    sync_repo = mods["sync_repo"]
    pii = mods["pii"]
    store = case_store()
    try:
        result = crm.sync_crm_intake(
            store.db_path,
            lead_id=lead_id,
            crm_chart_no=crm_chart_no,
            facts=facts,
            idempotency_key=idem_key,
        )
    except sync_repo.LeadNotFoundError:
        return jsonify({"status": "error", "error": "Lead not found"}), 404
    except sync_repo.OutboxConflictError as exc:
        return jsonify({"status": "error", "error": str(exc)}), 409
    except (crm.CrmValidationError, pii.PhiViolationError, ValueError) as exc:
        return jsonify({"status": "error", "error": str(exc)}), 400

    logger.info("clinic_assist_crm_intake status=%s", result.get("status"))
    return jsonify({"status": "ok", **result}), 200


@bp.route("/api/clinic-assist/sync/crm/billing", methods=["POST"])
def api_clinic_assist_sync_crm_billing():
    payload, err = _read_json_body_limited()
    if err is not None:
        return err
    assert payload is not None

    lead_id = str(payload.get("lead_id") or "").strip() or None
    crm_chart_no = str(payload.get("crm_chart_no") or "").strip() or None
    idem_key = str(payload.get("idempotency_key") or "").strip() or None

    mods = _load_phase3_modules()
    crm = mods["crm"]
    sync_repo = mods["sync_repo"]
    pii = mods["pii"]
    store = case_store()
    try:
        result = crm.sync_crm_billing(
            store.db_path,
            lead_id=lead_id,
            crm_chart_no=crm_chart_no,
            occurred_at=str(payload.get("occurredAt") or ""),
            billing_type=str(payload.get("billingType") or ""),
            anatomy_region=str(payload.get("anatomyRegion") or ""),
            total_amount=payload.get("totalAmount"),
            line_items=payload.get("lineItems"),
            idempotency_key=idem_key,
        )
    except sync_repo.LeadNotFoundError:
        return jsonify({"status": "error", "error": "Lead not found"}), 404
    except sync_repo.OutboxConflictError as exc:
        return jsonify({"status": "error", "error": str(exc)}), 409
    except (crm.CrmValidationError, pii.PhiViolationError, ValueError) as exc:
        return jsonify({"status": "error", "error": str(exc)}), 400

    logger.info("clinic_assist_crm_billing status=%s", result.get("status"))
    return jsonify({"status": "ok", **result}), 200


@bp.route("/api/clinic-assist/sync/crm/preschedule", methods=["POST"])
def api_clinic_assist_sync_crm_preschedule():
    payload, err = _read_json_body_limited()
    if err is not None:
        return err
    assert payload is not None

    lead_id = str(payload.get("lead_id") or "").strip() or None
    crm_chart_no = str(payload.get("crm_chart_no") or "").strip() or None
    idem_key = str(payload.get("idempotency_key") or "").strip() or None
    spec = payload.get("spec")

    mods = _load_phase3_modules()
    crm = mods["crm"]
    sync_repo = mods["sync_repo"]
    pii = mods["pii"]
    store = case_store()
    try:
        result = crm.sync_crm_preschedule(
            store.db_path,
            lead_id=lead_id,
            crm_chart_no=crm_chart_no,
            spec=spec,
            idempotency_key=idem_key,
        )
    except sync_repo.LeadNotFoundError:
        return jsonify({"status": "error", "error": "Lead not found"}), 404
    except sync_repo.OutboxConflictError as exc:
        return jsonify({"status": "error", "error": str(exc)}), 409
    except (crm.CrmValidationError, pii.PhiViolationError, ValueError) as exc:
        return jsonify({"status": "error", "error": str(exc)}), 400

    logger.info("clinic_assist_crm_preschedule status=%s", result.get("status"))
    return jsonify({"status": "ok", **result}), 200


@bp.route("/api/clinic-assist/sync/outbox", methods=["GET"])
def api_clinic_assist_sync_outbox():
    mods = _load_phase3_modules()
    sync_repo = mods["sync_repo"]
    store = case_store()
    try:
        limit = int(request.args.get("limit", "50"))
    except ValueError:
        return jsonify({"status": "error", "error": "Invalid limit"}), 400

    rows = sync_repo.list_outbox_metadata(
        store.db_path,
        lead_id=request.args.get("lead_id") or None,
        intake_id=request.args.get("intake_id") or None,
        target_system=request.args.get("target_system") or None,
        state=request.args.get("state") or None,
        limit=limit,
    )
    return jsonify({"status": "ok", "items": rows}), 200


@bp.route("/api/clinic-assist/maintenance/purge-cloud-records", methods=["POST"])
def api_clinic_assist_purge_cloud_records():
    import os
    from flask import current_app
    _load_phase3_modules()
    from src.clinic_assist import repository

    payload, err = _read_json_body_limited(allow_empty=True)
    if err is not None:
        return err
    raw_hours = payload.get("max_age_hours")
    max_age_hours: int | None = None
    if raw_hours is not None:
        try:
            max_age_hours = int(raw_hours)
            if max_age_hours < 0:
                return jsonify({"status": "error", "error": "max_age_hours must be >= 0"}), 400
        except (TypeError, ValueError):
            return jsonify({"status": "error", "error": "Invalid max_age_hours"}), 400

    effective_hours = (
        max_age_hours
        if max_age_hours is not None
        else int(os.environ.get("CLINIC_ASSIST_CLOUD_PURGE_HOURS", "24"))
    )
    store = case_store()
    purged_count = repository.purge_expired_cloud_records(
        store.db_path,
        max_age_hours=effective_hours,
    )
    current_app.logger.info(
        "clinic_assist.purge_cloud_records purged_count=%s max_age_hours=%s",
        purged_count,
        effective_hours,
    )
    return jsonify(
        {
            "status": "ok",
            "purged_count": purged_count,
            "max_age_hours": effective_hours,
        }
    ), 200


@bp.route("/api/clinic-assist/catalog/selfpay", methods=["GET"])
def api_clinic_assist_catalog_selfpay():
    _load_phase3_modules()
    from src.clinic_assist.catalog_sync import list_selfpay_catalog

    category = request.args.get("category") or None
    include_inactive = request.args.get("include_inactive") == "1"
    store = case_store()
    items = list_selfpay_catalog(
        store.db_path,
        category=category,
        include_inactive=include_inactive,
    )
    return jsonify({"status": "ok", "items": items, "count": len(items)}), 200


@bp.route("/api/clinic-assist/catalog/sync", methods=["POST"])
def api_clinic_assist_catalog_sync():
    _load_phase3_modules()
    from src.clinic_assist.catalog_sync import CatalogValidationError, sync_selfpay_catalog

    payload, err = _read_json_body_limited(allow_empty=True)
    if err is not None:
        return err
    assert payload is not None
    if "url" in payload:
        return jsonify({"status": "error", "error": "Specifying url in request body is forbidden"}), 400

    mode = str(payload.get("mode") or "cloud_inbound").strip()
    items = payload.get("items")
    full_replace = bool(payload.get("full_replace", False))
    store = case_store()
    try:
        res = sync_selfpay_catalog(
            store.db_path,
            mode=mode,
            items=items,
            full_replace=full_replace,
        )
        return jsonify(res), 200
    except CatalogValidationError as exc:
        return jsonify({"status": "error", "error": str(exc)}), 400


@bp.route("/api/clinic-assist/nhi6/health", methods=["GET"])
def api_clinic_assist_nhi6_health():
    _load_phase3_modules()
    from src.clinic_assist.nhi6_client import health_check

    return jsonify({"status": "ok", **health_check()}), 200


@bp.route("/api/clinic-assist/pre-intake/fhir", methods=["POST"])
def api_clinic_assist_pre_intake_fhir():
    try:
        PreIntakeService, _, ValidationError = _load_clinic_assist_modules()
        from src.clinic_assist.fhir_adapter import FhirBundleError, fhir_bundle_to_pre_intake
    except ImportError:
        return jsonify({"status": "error", "error": "ClinicAssist module unavailable"}), 503

    payload, err = _read_json_body_limited()
    if err is not None:
        return err
    assert payload is not None

    visit_date_param = request.args.get("visit_date") or None
    header_clinic_id = (request.headers.get("X-Clinic-Id") or "").strip()
    query_clinic_id = (request.args.get("clinic_id") or "").strip()
    if header_clinic_id and query_clinic_id and header_clinic_id != query_clinic_id:
        return jsonify({"status": "error", "error": "clinic_id_mismatch"}), 400
    requested_clinic_id = header_clinic_id or query_clinic_id

    try:
        ca_root = str(_get_clinic_assist_root())
        if ca_root not in sys.path:
            sys.path.insert(0, ca_root)
        from src.clinic_assist.clinic_config import get_default_clinic_id

        locked_clinic_id = get_default_clinic_id()
        if requested_clinic_id and requested_clinic_id != locked_clinic_id:
            return (
                jsonify(
                    {
                        "status": "error",
                        "error": "clinic_id_not_allowed_on_instance",
                        "expected_clinic_id": locked_clinic_id,
                    }
                ),
                400,
            )

        converted = fhir_bundle_to_pre_intake(payload, visit_date=visit_date_param)
        converted["payload"]["clinic_id"] = locked_clinic_id
        svc = PreIntakeService(case_store().db_path)
        result = svc.process_pre_intake(converted["payload"])
        result["visit_date_source"] = converted["visit_date_source"]
        result["visit_date_warning"] = converted["visit_date_warning"]
        result["conversion_warnings"] = converted["conversion_warnings"]
        return jsonify(result), 200
    except (FhirBundleError, ValidationError) as exc:
        return jsonify({"status": "error", "error": str(exc)}), 400


@bp.post("/api/clinic-assist/webhooks/crm/outcome")
def post_crm_outcome_webhook() -> Any:
    """Receive signed CRMschdule selfpay outcome webhook (64KB stream cap + HMAC + Zero PHI)."""
    ca_root = str(_get_clinic_assist_root())
    if ca_root not in sys.path:
        sys.path.insert(0, ca_root)
    from src.clinic_assist.clinic_config import get_hmac_secrets_map
    from src.clinic_assist.outcome_service import OutcomeError, record_crm_outcome
    from src.clinic_assist_contracts.hmac_auth import HmacAuthError, verify_hmac_request

    max_bytes = 65536
    chunks: list[bytes] = []
    total_read = 0
    while True:
        chunk = request.stream.read(8192)
        if not chunk:
            break
        total_read += len(chunk)
        if total_read > max_bytes:
            return jsonify({"status": "error", "error": "payload_too_large"}), 413
        chunks.append(chunk)
    raw_bytes = b"".join(chunks)

    try:
        secrets_map = get_hmac_secrets_map()
        verified = verify_hmac_request(request.headers, raw_bytes, secrets_map)
        result = record_crm_outcome(case_store().db_path, verified.payload)
        return jsonify(result), 200
    except HmacAuthError as exc:
        return jsonify({"status": "error", "error": exc.error, "message": exc.message}), exc.status_code
    except OutcomeError as exc:
        return jsonify({"status": "error", "error": exc.error, "message": exc.message}), exc.status_code


@bp.get("/api/clinic-assist/learning/summary")
def get_learning_summary_route() -> Any:
    """Return k-anonymity (>=5) clinic learning summary and active model."""
    ca_root = str(_get_clinic_assist_root())
    if ca_root not in sys.path:
        sys.path.insert(0, ca_root)
    from src.clinic_assist.clinic_config import get_default_clinic_id
    from src.clinic_assist.learning_repo import get_learning_summary

    clinic_id = get_default_clinic_id()
    return jsonify(get_learning_summary(case_store().db_path, clinic_id)), 200


@bp.post("/api/clinic-assist/learning/train")
def post_learning_train_route() -> Any:
    """Enqueue and spawn detached low-priority CPU training subprocess (202 Accepted or 409)."""
    import sqlite3
    import subprocess
    import uuid
    from datetime import datetime, timezone

    ca_root_path = _get_clinic_assist_root()
    ca_root = str(ca_root_path)
    if ca_root not in sys.path:
        sys.path.insert(0, ca_root)
    from src.clinic_assist.cash_trainer import recover_stale_training_jobs
    from src.clinic_assist.clinic_config import get_default_clinic_id

    db_path = str(case_store().db_path)
    clinic_id = get_default_clinic_id()
    recover_stale_training_jobs(db_path)

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    job_id = f"JOB-{uuid.uuid4().hex[:12]}"

    conn = sqlite3.connect(db_path, timeout=3.0)
    try:
        conn.execute("BEGIN IMMEDIATE")
        active = conn.execute(
            """
            SELECT job_id FROM clinic_assist_training_jobs
            WHERE clinic_id = ? AND status IN ('queued', 'running')
            LIMIT 1
            """,
            (clinic_id,),
        ).fetchone()
        if active is not None:
            conn.execute("ROLLBACK")
            return jsonify({"status": "error", "error": "training_already_running", "job_id": active[0]}), 409

        conn.execute(
            """
            INSERT INTO clinic_assist_training_jobs (
                job_id, clinic_id, task_name, status, started_at, heartbeat_at
            ) VALUES (?, ?, 'selfpay_conversion', 'queued', ?, ?)
            """,
            (job_id, clinic_id, now_iso, now_iso),
        )
        conn.commit()
    finally:
        conn.close()

    train_script = str(ca_root_path / "scripts" / "train_clinic_model.py")
    subprocess.Popen(
        [sys.executable, train_script, "--db-path", db_path, "--clinic-id", clinic_id, "--job-id", job_id],
        close_fds=True,
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return jsonify({"status": "queued", "job_id": job_id, "clinic_id": clinic_id}), 202


@bp.get("/api/clinic-assist/learning/train/<job_id>")
def get_learning_train_status_route(job_id: str) -> Any:
    """Query status of a background training job."""
    import sqlite3

    conn = sqlite3.connect(f"file:{case_store().db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            "SELECT * FROM clinic_assist_training_jobs WHERE job_id = ?",
            (job_id,),
        ).fetchone()
    finally:
        conn.close()

    if row is None:
        return jsonify({"status": "error", "error": "job_not_found"}), 404
    return jsonify(dict(row)), 200


@bp.post("/api/clinic-assist/learning/rollback")
def post_learning_rollback_route() -> Any:
    """Roll back active model to the most recently archived version."""
    ca_root = str(_get_clinic_assist_root())
    if ca_root not in sys.path:
        sys.path.insert(0, ca_root)
    from src.clinic_assist.cash_trainer import rollback_active_model
    from src.clinic_assist.clinic_config import get_default_clinic_id

    clinic_id = get_default_clinic_id()
    res = rollback_active_model(case_store().db_path, clinic_id)
    return jsonify(res), 200


@bp.get("/api/clinic-assist/learning/recipes/export")
def get_learning_recipes_export_route() -> Any:
    """Export active pure-JSON feature recipe for the single-instance clinic without PHI."""
    ca_root = str(_get_clinic_assist_root())
    if ca_root not in sys.path:
        sys.path.insert(0, ca_root)
    from src.clinic_assist.clinic_config import get_default_clinic_id
    from src.clinic_assist.feature_operators import RecipeValidationError, export_active_recipe

    specialty = (request.args.get("specialty") or "general").strip()
    clinic_id = get_default_clinic_id()
    conn = sqlite3.connect(str(case_store().db_path), timeout=3.0)
    try:
        recipe = export_active_recipe(conn, clinic_id, specialty=specialty)
    except RecipeValidationError as exc:
        return jsonify({"status": "error", "error": str(exc)}), 400
    finally:
        conn.close()

    if recipe is None:
        return jsonify({"status": "error", "error": "no_active_recipe"}), 404
    return jsonify(recipe), 200


@bp.post("/api/clinic-assist/learning/recipes/import")
def post_learning_recipes_import_route() -> Any:
    """Import a pure-JSON feature recipe with 64KB cap, strict schema, and atomic limit <= 10."""
    content_type = (request.content_type or "").split(";")[0].strip().lower()
    if content_type != "application/json":
        return jsonify({"status": "error", "error": "Content-Type must be application/json"}), 400

    payload, err = _read_json_body_limited(max_bytes=65536)
    if err is not None:
        return err

    ca_root = str(_get_clinic_assist_root())
    if ca_root not in sys.path:
        sys.path.insert(0, ca_root)
    from src.clinic_assist.clinic_config import get_default_clinic_id
    from src.clinic_assist.feature_operators import (
        RecipeLimitExceededError,
        RecipeValidationError,
        import_recipe_atomic,
    )

    clinic_id = get_default_clinic_id()
    conn = sqlite3.connect(str(case_store().db_path), timeout=3.0)
    try:
        res = import_recipe_atomic(conn, clinic_id, payload or {}, source_type="imported")
    except RecipeValidationError as exc:
        return jsonify({"status": "error", "error": str(exc)}), 400
    except RecipeLimitExceededError as exc:
        return jsonify({"status": "error", "error": "recipe_limit_exceeded", "detail": str(exc)}), 409
    finally:
        conn.close()

    status_code = 200 if res.get("deduplicated") else 201
    return jsonify(res), status_code


@bp.get("/api/clinic-assist/learning/trials")
def get_learning_trials_route() -> Any:
    """List recent CASH trial history for the single-instance clinic."""
    raw_limit = request.args.get("limit", "30")
    try:
        limit = int(raw_limit)
    except (ValueError, TypeError):
        return jsonify({"status": "error", "error": "limit must be an integer between 1 and 100"}), 400
    if not (1 <= limit <= 100):
        return jsonify({"status": "error", "error": "limit must be an integer between 1 and 100"}), 400

    ca_root = str(_get_clinic_assist_root())
    if ca_root not in sys.path:
        sys.path.insert(0, ca_root)
    from src.clinic_assist.clinic_config import get_default_clinic_id

    clinic_id = get_default_clinic_id()
    conn = sqlite3.connect(str(case_store().db_path), timeout=3.0)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT trial_id, job_id, clinic_id, task_name, algorithm, config_hash,
                   hyperparams_json, recipe_operators_json, sample_count, val_sample_count,
                   val_auc, val_auc_ci_high, val_logloss, status, reject_reason, created_at
            FROM clinic_assist_trial_history
            WHERE clinic_id = ?
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (clinic_id, limit),
        ).fetchall()
    finally:
        conn.close()

    return jsonify({"status": "ok", "trials": [dict(r) for r in rows]}), 200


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
