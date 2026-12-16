"""Phase 41: 統一 SSE 事件流、Encounter Decision Bundle 與統一 Action API。"""

from __future__ import annotations

import json
import queue
import sqlite3
import time
from typing import Any, Dict, Iterator, Optional

from flask import Blueprint, Response, jsonify, request, stream_with_context

from elc_audit_engine.api.context import case_store
from elc_audit_engine.api.errors import ApiError
from elc_audit_engine.cycles.archive import confirm_cycle
from elc_audit_engine.cycles.decision_bundle import (
    load_cycle_decision_bundle,
    merge_cycle_extras,
    run_cycle_decision_brain,
)
from elc_audit_engine.cycles.store import _now_iso, get_cycle
from elc_audit_engine.live_events import TooManySubscribersError, get_live_event_bus

bp = Blueprint("live_encounter", __name__)

_KEEPALIVE_INTERVAL_SEC = 15.0
_MAX_STREAM_DURATION_SEC = 240.0


def _get_store():
    return case_store()


def _format_sse(event_name: str, data: Dict[str, Any], *, retry_ms: Optional[int] = None) -> str:
    lines = []
    if retry_ms is not None:
        lines.append(f"retry: {retry_ms}")
    lines.append(f"event: {event_name}")
    lines.append(f"data: {json.dumps(data, ensure_ascii=False)}")
    return "\n".join(lines) + "\n\n"


@bp.route("/api/live/events", methods=["GET"])
def stream_live_events():
    """Zero-PHI SSE 事件流（支援 ?machine_id=, ?mode=, ?once=1）。"""
    machine_id = (request.args.get("machine_id") or "").strip() or None
    mode = (request.args.get("mode") or "his_overlay").strip()
    once = (request.args.get("once") or "").strip().lower() in {"1", "true", "yes"}

    bus = get_live_event_bus()
    try:
        sub_ctx = bus.subscribe(machine_id=machine_id)
        q = sub_ctx.__enter__()
    except TooManySubscribersError:
        resp = jsonify({"error": "SSE 連線數已達上限，請稍後重試", "code": "SSE_BUSY"})
        resp.status_code = 503
        resp.headers["Retry-After"] = "5"
        return resp

    def generate() -> Iterator[str]:
        start_ts = time.monotonic()
        try:
            connected_payload = {
                "event_type": "connected",
                "ts": int(time.time()),
                "machine_id": machine_id,
                "mode": mode,
            }
            yield _format_sse("connected", connected_payload, retry_ms=3000)
            if once:
                return

            while True:
                elapsed = time.monotonic() - start_ts
                if elapsed >= _MAX_STREAM_DURATION_SEC:
                    yield _format_sse(
                        "reconnect",
                        {"event_type": "reconnect", "ts": int(time.time())},
                        retry_ms=3000,
                    )
                    return

                remaining = _MAX_STREAM_DURATION_SEC - elapsed
                wait_timeout = min(_KEEPALIVE_INTERVAL_SEC, max(0.1, remaining))
                try:
                    evt = q.get(timeout=wait_timeout)
                    evt_name = str(evt.get("event_type") or "message")
                    yield _format_sse(evt_name, evt)
                except queue.Empty:
                    yield ": keepalive\n\n"
        finally:
            sub_ctx.__exit__(None, None, None)

    headers = {
        "Content-Type": "text/event-stream; charset=utf-8",
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
    }
    return Response(stream_with_context(generate()), status=200, headers=headers)


@bp.route("/api/live/encounter/<cycle_id>/decision-bundle", methods=["GET"])
def get_encounter_decision_bundle(cycle_id: str):
    """取得指定看診循環的統一 Encounter Decision Bundle。"""
    store = _get_store()
    bundle = load_cycle_decision_bundle(store, cycle_id)
    if bundle is None:
        raise ApiError("找不到該看診循環", status=404)
    return jsonify(bundle), 200


@bp.route("/api/live/encounter/<cycle_id>/action", methods=["POST"])
def dispatch_encounter_action(cycle_id: str):
    """統一看診循環動作派發。"""
    store = _get_store()
    cycle = get_cycle(store, cycle_id)
    if not cycle:
        raise ApiError("找不到該看診循環", status=404)

    body = request.get_json(silent=True) or {}
    action = str(body.get("action") or "").strip()
    if not action:
        raise ApiError("缺少 action 參數", status=400)

    if action == "write_his_soap":
        return _handle_write_his_soap(store, cycle, body)
    if action == "commit_toolbox_record":
        return _handle_commit_toolbox_record(store, cycle_id, body)
    if action == "audit_decision":
        return _handle_audit_decision(store, body)
    if action in {"handoff_accept", "handoff_crm_preschedule"}:
        return _handle_handoff_action(store, action, body)
    if action == "selfpay_feedback":
        return _handle_selfpay_feedback(store, body)
    if action == "rerun_brain":
        return _handle_rerun_brain(store, cycle_id, cycle, body)

    raise ApiError(f"不支援的 action: {action}", status=400)


def format_handoff_note(handoff: Dict[str, Any]) -> str:
    """將 ClinicAssist 結構化 handoff 或既有 summary/note 格式化為精簡中文交班摘要。"""
    if not isinstance(handoff, dict) or not handoff:
        return ""
    for key in ("summary", "note"):
        val = handoff.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()

    parts: list[str] = []
    field_labels = (
        ("today_procedures", "今日處置"),
        ("future_plan", "後續計畫"),
        ("next_visit_checklist", "下次回診追蹤"),
        ("red_flag_warnings", "紅旗警示"),
    )
    for field, label in field_labels:
        raw = handoff.get(field)
        if isinstance(raw, list):
            items = [str(x).strip() for x in raw if str(x).strip()]
            if items:
                parts.append(f"{label}：{'、'.join(items)}")
        elif isinstance(raw, str) and raw.strip():
            parts.append(f"{label}：{raw.strip()}")
    return "；".join(parts)


def _handle_write_his_soap(store, cycle: Dict[str, Any], body: Dict[str, Any]):
    cycle_id = cycle["cycle_id"]
    reviewer_id = str(body.get("reviewer_id") or "").strip()
    if not reviewer_id or reviewer_id == "system_reviewer":
        raise ApiError("write_his_soap 必須提供有效醫師 reviewer_id（不可為 system_reviewer）", status=400)

    presented_hash = str(body.get("presented_content_hash") or "").strip()
    if not presented_hash:
        raise ApiError("write_his_soap 必須提供 presented_content_hash", status=400)

    if cycle.get("draft_id"):
        draft = store.get_soap_draft(cycle["draft_id"])
        current_hash = (
            draft.get("content_hash")
            if isinstance(draft, dict)
            else getattr(draft, "content_hash", None)
        )
        if current_hash and current_hash != presented_hash:
            raise ApiError("presented_content_hash 與當前草稿不一致", status=409)

    soap_override = body.get("soap")
    include_handoff = bool(body.get("include_handoff", False))

    if include_handoff:
        bundle = load_cycle_decision_bundle(store, cycle_id) or {}
        handoff = bundle.get("handoff")
        if isinstance(handoff, dict) and handoff:
            base_soap = dict(soap_override) if isinstance(soap_override, dict) else {}
            if not base_soap and cycle.get("draft_id"):
                draft = store.get_soap_draft(cycle["draft_id"])
                raw_soap = draft.get("soap") if isinstance(draft, dict) else getattr(draft, "soap", None)
                base_soap = dict(raw_soap or {})
            handoff_note = format_handoff_note(handoff)
            if handoff_note:
                prev_p = str(base_soap.get("p") or "").strip()
                base_soap["p"] = f"{prev_p}\n[交班摘要] {handoff_note}".strip()
            soap_override = base_soap

    res = confirm_cycle(
        store,
        cycle_id=cycle_id,
        content_hash=presented_hash,
        soap=soap_override if isinstance(soap_override, dict) else None,
        reviewer_id=reviewer_id,
    )

    get_live_event_bus().publish(
        "his_writeback_queued",
        {
            "cycle_id": cycle_id,
            "draft_id": res.get("draft_id"),
            "machine_id": cycle.get("machine_id"),
            "room_id": cycle.get("room_id"),
            "state": (res.get("cycle") or {}).get("state"),
            "writeback_status": "queued",
        },
        machine_id=cycle.get("machine_id"),
    )
    return jsonify({"status": "ok", "action": "write_his_soap", **res}), 200


def _handle_commit_toolbox_record(store, cycle_id: str, body: Dict[str, Any]):
    actor = str(body.get("actor") or body.get("reviewer_id") or "doctor_toolbox").strip()
    merged = merge_cycle_extras(
        store,
        cycle_id,
        {
            "toolbox_committed": True,
            "toolbox_committed_at": _now_iso(),
            "toolbox_actor": actor,
        },
    )
    return jsonify(
        {
            "status": "ok",
            "action": "commit_toolbox_record",
            "cycle_id": cycle_id,
            "toolbox_committed": merged.get("toolbox_committed", True),
        }
    ), 200


def _handle_audit_decision(store, body: Dict[str, Any]):
    audit_id = body.get("audit_id")
    decision = str(body.get("decision") or "").strip()
    if not audit_id or decision not in {"accepted", "overridden"}:
        raise ApiError("audit_decision 需要 audit_id 與合法 decision (accepted|overridden)", status=400)
    try:
        from clinic_assist.clinical.rationality import record_rationality_decision
    except ImportError as exc:
        raise ApiError("ClinicAssist 模組不可用", status=503) from exc

    conn = sqlite3.connect(str(store.db_path), timeout=3.0)
    conn.row_factory = sqlite3.Row
    try:
        result = record_rationality_decision(
            conn,
            audit_id,
            decision,
            reason=body.get("reason"),
            actor=body.get("reviewer_id") or body.get("actor"),
        )
        conn.commit()
        return jsonify({"status": "ok", "action": "audit_decision", "result": result}), 200
    finally:
        conn.close()


def _handle_handoff_action(store, action: str, body: Dict[str, Any]):
    if action == "handoff_crm_preschedule":
        crm_chart_no = str(body.get("crm_chart_no") or "").strip()
        if not crm_chart_no:
            raise ApiError("handoff_crm_preschedule 必須提供 crm_chart_no", status=400)
    try:
        from clinic_assist.clinical.handoff import dispatch_handoff_action
    except ImportError as exc:
        raise ApiError("ClinicAssist 模組不可用", status=503) from exc

    conn = sqlite3.connect(str(store.db_path), timeout=3.0)
    conn.row_factory = sqlite3.Row
    try:
        result = dispatch_handoff_action(conn, action=action, payload=body)
        conn.commit()
        return jsonify({"status": "ok", "action": action, "result": result}), 200
    finally:
        conn.close()


def _handle_selfpay_feedback(store, body: Dict[str, Any]):
    try:
        from clinic_assist.clinical.selfpay_companion import record_selfpay_clinical_feedback
    except ImportError as exc:
        raise ApiError("ClinicAssist 模組不可用", status=503) from exc

    conn = sqlite3.connect(str(store.db_path), timeout=3.0)
    conn.row_factory = sqlite3.Row
    try:
        result = record_selfpay_clinical_feedback(conn, payload=body)
        conn.commit()
        return jsonify({"status": "ok", "action": "selfpay_feedback", "result": result}), 200
    finally:
        conn.close()


def _handle_rerun_brain(store, cycle_id: str, cycle: Dict[str, Any], body: Dict[str, Any]):
    soap = body.get("soap")
    if not isinstance(soap, dict) and cycle.get("draft_id"):
        draft = store.get_soap_draft(cycle["draft_id"])
        soap = draft.get("soap") if isinstance(draft, dict) else getattr(draft, "soap", None)
    soap = soap if isinstance(soap, dict) else {}

    icd10_codes = body.get("icd10_codes")
    if not isinstance(icd10_codes, list):
        extras = {}
        if cycle.get("extras_json"):
            try:
                extras = json.loads(cycle["extras_json"]) or {}
            except (TypeError, ValueError):
                extras = {}
        icd10_codes = ((extras.get("suggestions") or {}).get("icd10")) or []

    bundle = run_cycle_decision_brain(
        store,
        cycle_id,
        soap=soap,
        icd10_codes=icd10_codes,
        patient_key=body.get("patient_key"),
        visit_date=body.get("visit_date"),
        deployment_mode=str(body.get("deployment_mode") or "his_overlay"),
        actor=str(body.get("reviewer_id") or body.get("actor") or "rerun_brain"),
    )
    return jsonify({"status": "ok", "action": "rerun_brain", "bundle": bundle}), 200
