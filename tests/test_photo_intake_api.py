"""Elcinsurrence :5000 照片上傳整合 API 測試（Zero PHI）。"""

from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

import pytest
from flask import Flask

from elc_audit_engine.api.routes.photo_intake import bp as photo_intake_bp

CA_SRC = str(Path(__file__).resolve().parents[2] / "ClinicAssist" / "src")
if CA_SRC not in sys.path:
    sys.path.insert(0, CA_SRC)

# ClinicAssist 是私有兄弟儲存庫，CI 取不到時整個檔案跳過，而不是失敗。
pytest.importorskip("clinic_assist.photo_intake")


def _make_app():
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.register_blueprint(photo_intake_bp)
    return app


def test_photo_intake_api_lifecycle(tmp_path, monkeypatch):
    monkeypatch.setenv("ELC_DATA_DIR", str(tmp_path / "elc_data"))
    monkeypatch.delenv("ELC_PHOTO_DATA_DIR", raising=False)
    monkeypatch.delenv("ELC_PHOTO_DB_PATH", raising=False)
    monkeypatch.setenv("ELC_PHOTO_PUBLIC_URL", "https://photo.clinic.local:5443")

    app = _make_app()
    client = app.test_client()

    # 1. 發票券 QR
    r_t = client.post(
        "/api/photo-intake/tickets",
        json={
            "clinic_id": "3503190424",
            "intake_id": "inc-100",
            "patient_key": "pk-100",
            "physician": "Dr.A",
            "full_name": "林小華",
            "gender": "F",
            "birth_date": "1992-08-01",
            "chart_no": "12340099",
        },
    )
    assert r_t.status_code == 200
    t_data = r_t.get_json()
    assert t_data["upload_url"].startswith("https://photo.clinic.local:5443/m/upload/")

    # 2. 模擬手機上傳一張 body_part 照片
    from clinic_assist.photo_intake.config import open_photo_db, resolve_photo_paths
    from clinic_assist.photo_intake.schema import init_photo_schema
    from clinic_assist.photo_intake.storage import store_photo

    paths = resolve_photo_paths()
    conn = open_photo_db(paths.db_path)
    init_photo_schema(conn)
    saved = store_photo(
        conn,
        paths,
        ticket_id=t_data["ticket_id"],
        clinic_id="3503190424",
        intake_id="inc-100",
        patient_key="pk-100",
        uploaded_by="dev-1",
        category="body_part",
        idempotency_key="idem-api-1",
        original_bytes=b"orig",
        stored_bytes=b"\xff\xd8\xff\xe0clean",
        thumb_bytes=b"\xff\xd8\xff\xe0thumb",
        consent_obtained=True,
        consent_method="verbal",
    )
    conn.close()
    pid = saved["photo_id"]

    # 3. 待確認清單
    r_p = client.get("/api/photo-intake/pending?clinic_id=3503190424")
    assert r_p.status_code == 200
    photos = r_p.get_json()["photos"]
    assert len(photos) == 1
    assert photos[0]["consent_obtained"] == 1

    # 4. 查看大圖
    r_img = client.get(f"/api/photo-intake/photos/{pid}?physician=Dr.A")
    assert r_img.status_code == 200

    # 5. 納入病歷
    r_f = client.post(f"/api/photo-intake/photos/{pid}/file", json={"physician": "Dr.A"})
    assert r_f.status_code == 200
    assert "soap_reference" in r_f.get_json()

    # 6. 作廢
    r_v = client.post(f"/api/photo-intake/photos/{pid}/void", json={"physician": "Dr.A", "reason": "retake"})
    assert r_v.status_code == 200
    assert r_v.get_json()["status"] == "voided"


def test_cert_status_warning(monkeypatch):
    soon = (dt.date.today() + dt.timedelta(days=15)).isoformat()
    monkeypatch.setenv("ELC_PHOTO_CERT_EXPIRES_AT", soon)
    app = _make_app()
    client = app.test_client()
    r = client.get("/api/photo-intake/cert-status")
    assert r.status_code == 200
    data = r.get_json()
    assert data["configured"] is True
    assert data["warning"] is True
    assert data["days_left"] == 15


def test_photo_intake_reassign_and_prohibited_purge(tmp_path, monkeypatch):
    monkeypatch.setenv("ELC_DATA_DIR", str(tmp_path / "elc_data"))
    monkeypatch.delenv("ELC_PHOTO_DATA_DIR", raising=False)
    monkeypatch.delenv("ELC_PHOTO_DB_PATH", raising=False)

    app = _make_app()
    client = app.test_client()

    r_t = client.post(
        "/api/photo-intake/tickets",
        json={
            "clinic_id": "3503190424",
            "intake_id": "inc-200",
            "patient_key": "pk-200",
            "physician": "Dr.B",
        },
    )
    assert r_t.status_code == 200
    tid = r_t.get_json()["ticket_id"]

    from clinic_assist.photo_intake.config import open_photo_db, resolve_photo_paths
    from clinic_assist.photo_intake.schema import init_photo_schema
    from clinic_assist.photo_intake.storage import store_photo

    paths = resolve_photo_paths()
    conn = open_photo_db(paths.db_path)
    init_photo_schema(conn)
    saved = store_photo(
        conn,
        paths,
        ticket_id=tid,
        clinic_id="3503190424",
        intake_id="inc-200",
        patient_key="pk-200",
        uploaded_by="dev-1",
        category="wound",
        idempotency_key="idem-re-1",
        original_bytes=b"orig",
        stored_bytes=b"\xff\xd8\xff\xe0img",
    )
    conn.close()
    old_id = saved["photo_id"]

    # 改病人
    r_re = client.post(
        f"/api/photo-intake/photos/{old_id}/reassign",
        json={"physician": "Dr.B", "new_patient_key": "pk-201", "new_intake_id": "inc-201"},
    )
    assert r_re.status_code == 200
    new_id = r_re.get_json()["new_photo_id"]
    assert new_id != old_id
    assert r_re.get_json()["status"] == "reassigned"

    # prohibited_category 於 staging 立即銷毀
    r_purge = client.post(
        f"/api/photo-intake/photos/{new_id}/void",
        json={"physician": "Dr.B", "prohibited_category": True},
    )
    assert r_purge.status_code == 200
    assert r_purge.get_json()["status"] == "purged"
    assert "purge_id" in r_purge.get_json()
