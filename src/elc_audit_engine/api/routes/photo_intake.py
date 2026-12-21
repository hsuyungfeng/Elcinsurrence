"""Elcinsurrence :5000 照片上傳頁整合 API（最小整合，不動 lan_trust.py / security.py）。"""

from __future__ import annotations

import datetime as dt
import os
import sys
from pathlib import Path

from flask import Blueprint, jsonify, request, send_file

bp = Blueprint("photo_intake", __name__)

_CA_ROOT = os.environ.get("CLINIC_ASSIST_ROOT") or str(Path(__file__).resolve().parents[5] / "ClinicAssist")
_CA_SRC = str(Path(_CA_ROOT) / "src")
if _CA_SRC not in sys.path:
    sys.path.insert(0, _CA_SRC)


def _ensure_photo_intake_pkg() -> None:
    """跨 Repo 匯入時避免觸發 ClinicAssist 根套件的 src.clinic_assist 衝突。"""
    import types

    if "clinic_assist" not in sys.modules:
        pkg = types.ModuleType("clinic_assist")
        pkg.__path__ = [str(Path(_CA_SRC) / "clinic_assist")]
        sys.modules["clinic_assist"] = pkg


_ensure_photo_intake_pkg()


def _get_photo_db():
    from clinic_assist.photo_intake.config import open_photo_db, resolve_photo_paths
    from clinic_assist.photo_intake.schema import init_photo_schema

    paths = resolve_photo_paths()
    paths.ensure_dirs()
    conn = open_photo_db(paths.db_path)
    init_photo_schema(conn)
    return conn, paths


@bp.post("/api/photo-intake/tickets")
def create_photo_ticket():
    from clinic_assist.photo_intake.audit import append_audit_event
    from clinic_assist.photo_intake.tickets import build_patient_card, issue_ticket

    body = request.get_json(silent=True) or {}
    clinic_id = str(body.get("clinic_id") or "3503190424")
    intake_id = str(body.get("intake_id") or "")
    patient_key = str(body.get("patient_key") or "")
    physician = str(body.get("physician") or "unknown")
    if not intake_id or not patient_key:
        return jsonify({"error": "missing_intake_or_patient_key"}), 400

    card = build_patient_card(
        full_name=body.get("full_name"),
        gender=body.get("gender"),
        birth_date=body.get("birth_date"),
        chart_no=body.get("chart_no"),
    )
    conn, _ = _get_photo_db()
    try:
        t = issue_ticket(
            conn,
            clinic_id=clinic_id,
            intake_id=intake_id,
            patient_key=patient_key,
            patient_card=card,
            created_by=physician,
            device_id=body.get("device_id"),
        )
        append_audit_event(
            conn,
            clinic_id=clinic_id,
            actor_type="physician",
            actor_id=physician,
            action="ticket_issued",
            target_type="ticket",
            target_id=str(t["ticket_id"]),
            client_ip=request.remote_addr,
            meta={"intake_id": intake_id},
        )
        base_url = os.environ.get("ELC_PHOTO_PUBLIC_URL", "https://photo.clinic.local:5443").rstrip("/")
        t["upload_url"] = f"{base_url}/m/upload/{t['ticket_token']}"
        return jsonify(t)
    finally:
        conn.close()


@bp.get("/api/photo-intake/pending")
def list_pending_photos():
    clinic_id = request.args.get("clinic_id") or "3503190424"
    conn, _ = _get_photo_db()
    try:
        rows = conn.execute(
            """
            SELECT photo_id, clinic_id, intake_id, patient_key, category, mime_type,
                   byte_size, status, consent_obtained, consent_method, chaperone_present, created_at
            FROM clinical_photos
            WHERE clinic_id = ? AND status = 'staging'
            ORDER BY created_at DESC
            LIMIT 200
            """,
            (clinic_id,),
        ).fetchall()
        return jsonify({"photos": [dict(r) for r in rows]})
    finally:
        conn.close()


@bp.get("/api/photo-intake/photos/<photo_id>")
def get_photo_file(photo_id: str):
    return _serve_photo(photo_id, thumb=False)


@bp.get("/api/photo-intake/photos/<photo_id>/thumb")
def get_photo_thumb(photo_id: str):
    return _serve_photo(photo_id, thumb=True)


def _serve_photo(photo_id: str, *, thumb: bool):
    from clinic_assist.photo_intake.audit import append_audit_event

    physician = request.args.get("physician") or "unknown"
    conn, paths = _get_photo_db()
    try:
        row = conn.execute(
            "SELECT clinic_id, storage_path, thumb_path, mime_type, status FROM clinical_photos WHERE photo_id = ?",
            (photo_id,),
        ).fetchone()
        if not row or row["status"] == "purged":
            return jsonify({"error": "not_found"}), 404
        rel = row["thumb_path"] if (thumb and row["thumb_path"]) else row["storage_path"]
        target = (paths.photos_dir / str(rel)).resolve()
        if not target.is_file() or paths.photos_dir.resolve() not in target.parents:
            return jsonify({"error": "file_missing"}), 404
        append_audit_event(
            conn,
            clinic_id=str(row["clinic_id"]),
            actor_type="physician",
            actor_id=physician,
            action="photo_viewed",
            target_type="photo",
            target_id=photo_id,
            client_ip=request.remote_addr,
            meta={"thumb": thumb},
        )
        return send_file(str(target), mimetype=str(row["mime_type"]))
    finally:
        conn.close()


@bp.post("/api/photo-intake/photos/<photo_id>/file")
def file_photo_route(photo_id: str):
    from clinic_assist.photo_intake.audit import append_audit_event
    from clinic_assist.photo_intake.retention import file_photo

    body = request.get_json(silent=True) or {}
    physician = str(body.get("physician") or "unknown")
    conn, _ = _get_photo_db()
    try:
        row = conn.execute("SELECT clinic_id, category FROM clinical_photos WHERE photo_id = ?", (photo_id,)).fetchone()
        if not row:
            return jsonify({"error": "not_found"}), 404
        res = file_photo(conn, photo_id=photo_id, filed_by=physician)
        append_audit_event(
            conn,
            clinic_id=str(row["clinic_id"]),
            actor_type="physician",
            actor_id=physician,
            action="photo_filed",
            target_type="photo",
            target_id=photo_id,
            client_ip=request.remote_addr,
            meta={"retain_until": res["retain_until"]},
        )
        res["soap_reference"] = f"[臨床照片已歸檔: {photo_id} / 類別: {row['category']} / 保存至: {res['retain_until']}]"
        return jsonify(res)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    finally:
        conn.close()


@bp.post("/api/photo-intake/photos/<photo_id>/void")
def void_photo_route(photo_id: str):
    from clinic_assist.photo_intake.audit import append_audit_event
    from clinic_assist.photo_intake.retention import purge_photo, void_photo

    body = request.get_json(silent=True) or {}
    physician = str(body.get("physician") or "unknown")
    reason = str(body.get("reason") or "physician_void")
    prohibited = bool(body.get("prohibited_category"))
    conn, paths = _get_photo_db()
    try:
        row = conn.execute("SELECT clinic_id, status FROM clinical_photos WHERE photo_id = ?", (photo_id,)).fetchone()
        if not row:
            return jsonify({"error": "not_found"}), 404
        if prohibited and row["status"] == "staging":
            purge_id = purge_photo(conn, paths, photo_id=photo_id, purged_by=physician, reason="prohibited_category")
            append_audit_event(
                conn,
                clinic_id=str(row["clinic_id"]),
                actor_type="physician",
                actor_id=physician,
                action="photo_purged",
                target_type="photo",
                target_id=photo_id,
                client_ip=request.remote_addr,
                meta={"reason": "prohibited_category", "purge_id": purge_id},
            )
            return jsonify({"photo_id": photo_id, "status": "purged", "purge_id": purge_id})
        res = void_photo(conn, photo_id=photo_id, voided_by=physician, reason=reason)
        append_audit_event(
            conn,
            clinic_id=str(row["clinic_id"]),
            actor_type="physician",
            actor_id=physician,
            action="photo_voided",
            target_type="photo",
            target_id=photo_id,
            client_ip=request.remote_addr,
            meta={"reason": reason},
        )
        return jsonify(res)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    finally:
        conn.close()


@bp.post("/api/photo-intake/photos/<photo_id>/reassign")
def reassign_photo_route(photo_id: str):
    """改病人：原紀錄作廢，於新病人與新 intake_id 下建立新紀錄。"""
    import uuid

    from clinic_assist.photo_intake.audit import append_audit_event
    from clinic_assist.photo_intake.retention import void_photo
    from clinic_assist.photo_intake.storage import store_photo

    body = request.get_json(silent=True) or {}
    physician = str(body.get("physician") or "unknown")
    new_patient_key = str(body.get("new_patient_key") or "").strip()
    new_intake_id = str(body.get("new_intake_id") or "").strip()
    if not new_patient_key or not new_intake_id:
        return jsonify({"error": "missing_new_patient_or_intake"}), 400

    conn, paths = _get_photo_db()
    try:
        row = conn.execute("SELECT * FROM clinical_photos WHERE photo_id = ?", (photo_id,)).fetchone()
        if not row or row["status"] == "purged":
            return jsonify({"error": "not_found"}), 404
        src_path = paths.photos_dir / str(row["storage_path"])
        if not src_path.is_file():
            return jsonify({"error": "file_missing"}), 404
        stored_bytes = src_path.read_bytes()
        thumb_bytes = None
        if row["thumb_path"]:
            tp = paths.photos_dir / str(row["thumb_path"])
            if tp.is_file():
                thumb_bytes = tp.read_bytes()

        void_photo(conn, photo_id=photo_id, voided_by=physician, reason=f"reassigned_to:{new_patient_key}")
        new_saved = store_photo(
            conn,
            paths,
            ticket_id=str(row["ticket_id"]),
            clinic_id=str(row["clinic_id"]),
            intake_id=new_intake_id,
            patient_key=new_patient_key,
            uploaded_by=physician,
            category=str(row["category"]),
            idempotency_key=f"reassign-{photo_id}-{uuid.uuid4().hex[:8]}",
            original_bytes=stored_bytes,
            stored_bytes=stored_bytes,
            thumb_bytes=thumb_bytes,
            mime_type=str(row["mime_type"]),
            consent_obtained=bool(row["consent_obtained"]),
            consent_method=row["consent_method"],
            chaperone_present=bool(row["chaperone_present"]),
            chaperone_note=row["chaperone_note"],
        )
        append_audit_event(
            conn,
            clinic_id=str(row["clinic_id"]),
            actor_type="physician",
            actor_id=physician,
            action="photo_reassigned",
            target_type="photo",
            target_id=str(new_saved["photo_id"]),
            client_ip=request.remote_addr,
            meta={"old_photo_id": photo_id, "new_patient_key": new_patient_key},
        )
        return jsonify({
            "old_photo_id": photo_id,
            "new_photo_id": new_saved["photo_id"],
            "status": "reassigned",
        })
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    finally:
        conn.close()


@bp.get("/api/photo-intake/cert-status")
def cert_status():
    """檢查 :5443 憑證到期日（到期前 30 天回傳 warning=True）。"""
    expires_iso = os.environ.get("ELC_PHOTO_CERT_EXPIRES_AT", "").strip()
    if not expires_iso:
        return jsonify({"configured": False, "warning": False, "days_left": None})
    try:
        exp_date = dt.date.fromisoformat(expires_iso[:10])
        days_left = (exp_date - dt.date.today()).days
        return jsonify({
            "configured": True,
            "expires_at": exp_date.isoformat(),
            "days_left": days_left,
            "warning": days_left <= 30,
        })
    except ValueError:
        return jsonify({"configured": False, "warning": True, "days_left": None, "error": "invalid_date"})
