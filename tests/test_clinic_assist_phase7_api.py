"""Phase 7 API tests: learning summary, async 202 train subprocess, 409 lock, and rollback."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from elc_audit_engine.api.app import create_app
from elc_audit_engine.api.context import case_store
from elc_audit_engine.case_store.db import init_schema


@pytest.fixture
def phase7_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "cases.sqlite3"
    init_schema(str(db_path))
    monkeypatch.setenv("ELC_CASE_DB_PATH", str(db_path))
    monkeypatch.setenv("CRMSCHEDULE_CLINIC_ID", "clinic-a")
    app = create_app()
    app.config["TESTING"] = True
    with app.app_context():
        actual_db = Path(case_store().db_path)
    return app.test_client(), actual_db


def test_phase7_learning_endpoints(phase7_client, monkeypatch: pytest.MonkeyPatch) -> None:
    client, db_path = phase7_client

    # 1. Summary endpoint (k-anonymity empty initially)
    r_sum = client.get("/api/clinic-assist/learning/summary", environ_base={"REMOTE_ADDR": "127.0.0.1"})
    assert r_sum.status_code == 200
    assert r_sum.get_json()["clinic_id"] == "clinic-a"

    # 2. POST /learning/train -> 202 Accepted immediately without blocking parent
    class _DummyProc:
        pid = 12345

    monkeypatch.setattr("subprocess.Popen", lambda *a, **kw: _DummyProc())
    r_train = client.post("/api/clinic-assist/learning/train", environ_base={"REMOTE_ADDR": "127.0.0.1"})
    assert r_train.status_code == 202
    job_id = r_train.get_json()["job_id"]

    # 3. Concurrent train -> 409 Conflict
    r_conflict = client.post("/api/clinic-assist/learning/train", environ_base={"REMOTE_ADDR": "127.0.0.1"})
    assert r_conflict.status_code == 409

    # 4. GET /learning/train/<job_id>
    r_job = client.get(f"/api/clinic-assist/learning/train/{job_id}", environ_base={"REMOTE_ADDR": "127.0.0.1"})
    assert r_job.status_code == 200
    assert r_job.get_json()["status"] == "queued"

    # 5. POST /learning/rollback
    r_rb = client.post("/api/clinic-assist/learning/rollback", environ_base={"REMOTE_ADDR": "127.0.0.1"})
    assert r_rb.status_code == 200
    assert r_rb.get_json()["status"] == "no_previous_model"

    # 6. Verify Phase 7 tables exist in Elcinsurrence DB
    conn = sqlite3.connect(str(db_path))
    try:
        tables = {
            r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert "clinic_assist_learning_events" in tables
        assert "clinic_assist_model_registry" in tables
        assert "clinic_assist_training_jobs" in tables
    finally:
        conn.close()
