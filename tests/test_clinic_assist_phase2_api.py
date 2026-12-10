"""End-to-end Phase 2 API tests with real CaseStore and bridge_queue (no ensure_job mock)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from elc_audit_engine import bridge_queue
from elc_audit_engine.api.app import create_app
from elc_audit_engine.case_store.db import init_schema
from elc_audit_engine.case_store.store import CaseStore


@pytest.fixture()
def app_and_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "cases.sqlite3"
    key_file = tmp_path / "keys" / "hmac.key"
    monkeypatch.setenv("CLINIC_ASSIST_HMAC_KEY_FILE", str(key_file))
    monkeypatch.delenv("CLINIC_ASSIST_HMAC_KEY", raising=False)

    init_schema(str(db_path))
    store = CaseStore(str(db_path))
    app = create_app(case_store=store)
    app.config["TESTING"] = True
    return app.test_client(), store, db_path


def test_e2e_advise_backfill_bridge_completion_and_freeze(app_and_store) -> None:
    client, store, db_path = app_and_store

    # 1. POST /advise
    r_adv = client.post(
        "/api/clinic-assist/consult/advise",
        json={
            "visit_date": "2026-12-10",
            "soap": {"S": "頭痛三天", "O": "BP 120/80", "A": "R51", "P": "止痛藥"},
            "proposed": {"diagnoses": ["R51"], "orders": ["09006C"], "drugs": []},
        },
    )
    assert r_adv.status_code == 200
    d_adv = r_adv.get_json()
    assert d_adv["state"] == "advised"
    consult_id = d_adv["consult_id"]

    confirmed_obj = {
        "soap": {"S": "頭痛三天", "O": "BP 120/80", "A": "R51", "P": "止痛藥"},
        "diagnoses": ["R51"],
        "orders": ["09006C"],
    }

    # 2. POST /backfill (real CaseStore + bridge_queue.ensure_job)
    r_bf1 = client.post(
        f"/api/clinic-assist/consults/{consult_id}/backfill",
        json={"target_machine_id": "CLINIC-PC-01", "confirmed": confirmed_obj},
    )
    assert r_bf1.status_code == 200
    d_bf1 = r_bf1.get_json()
    assert d_bf1["state"] == "backfill_queued"
    assert d_bf1["already_queued"] is False
    job_id = d_bf1["his_job_id"]
    assert len(job_id) == 32

    # 3. Same content -> idempotent 200 (already_queued=True)
    r_bf_same = client.post(
        f"/api/clinic-assist/consults/{consult_id}/backfill",
        json={"target_machine_id": "CLINIC-PC-01", "confirmed": confirmed_obj},
    )
    assert r_bf_same.status_code == 200
    assert r_bf_same.get_json()["already_queued"] is True

    # 4. Different content -> 409 confirmed_payload_conflict
    r_bf_diff = client.post(
        f"/api/clinic-assist/consults/{consult_id}/backfill",
        json={
            "target_machine_id": "CLINIC-PC-01",
            "confirmed": {"soap": {"S": "不同內容", "O": "", "A": "", "P": ""}},
        },
    )
    assert r_bf_diff.status_code == 409
    assert r_bf_diff.get_json()["error"] == "confirmed_payload_conflict"

    # 5. GET /api/bridge/jobs/pending?sTypeCode=HIS_PUSH&machine_id=CLINIC-PC-01
    r_pend = client.get("/api/bridge/jobs/pending?sTypeCode=HIS_PUSH&machine_id=CLINIC-PC-01")
    assert r_pend.status_code == 200
    jobs = r_pend.get_json()["jobs"]
    assert len(jobs) == 1
    assert jobs[0]["job_id"] == job_id
    extra = jobs[0]["extra_payload"]
    assert extra["consult_id"] == consult_id
    assert extra["case_payload"] == {
        "soap": {"s": "頭痛三天", "o": "BP 120/80", "a": "R51", "p": "止痛藥"},
        "write_soap_only": True,
    }

    # 6. Wrong machine_id report -> 409 and consult stays backfill_queued
    r_wrong = client.post(
        f"/api/bridge/jobs/{job_id}/status",
        json={"status": "SENDING", "machine_id": "WRONG-PC"},
    )
    assert r_wrong.status_code == 409
    assert client.get(f"/api/clinic-assist/consults/{consult_id}").get_json()["item"]["state"] == "backfill_queued"

    # 7. Correct machine_id: SENDING -> SUCCESS (in-process bridge_queue.report_status)
    bridge_queue.report_status(store, job_id, status="SENDING", machine_id="CLINIC-PC-01")
    bridge_queue.report_status(store, job_id, status="SUCCESS", machine_id="CLINIC-PC-01")

    # 8. Consult state advanced to completed
    r_get = client.get(f"/api/clinic-assist/consults/{consult_id}")
    assert r_get.status_code == 200
    assert r_get.get_json()["item"]["state"] == "completed"

    # 9. Terminal state -> 409 consult_in_terminal_state
    r_term = client.post(
        f"/api/clinic-assist/consults/{consult_id}/backfill",
        json={"target_machine_id": "CLINIC-PC-01", "confirmed": confirmed_obj},
    )
    assert r_term.status_code == 409
    assert r_term.get_json()["error"] == "consult_in_terminal_state"


def test_cycle_id_boundaries_and_frontend_csp(app_and_store) -> None:
    client, _, db_path = app_and_store

    # Non-existent cycle_id -> 404
    missing_cid = "a" * 32
    r_404 = client.post(
        "/api/clinic-assist/consult/advise",
        json={"cycle_id": missing_cid, "soap": {"S": "test"}},
    )
    assert r_404.status_code == 404

    # Cycle without draft_id -> 409
    no_draft_cid = "b" * 32
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        INSERT INTO recording_cycles (
            cycle_id, command_id, machine_id, state, created_at, updated_at
        ) VALUES (?, 'cmd-1', 'M1', 'recording', '2026-12-10T10:00:00Z', '2026-12-10T10:00:00Z')
        """,
        (no_draft_cid,),
    )
    conn.commit()
    conn.close()

    r_no_draft = client.post(
        "/api/clinic-assist/consult/advise",
        json={"cycle_id": no_draft_cid, "soap": {"S": "test"}},
    )
    assert r_no_draft.status_code == 409
    assert r_no_draft.get_json()["error"] == "cycle_draft_not_ready"

    # Strict CSP check
    elc_root = Path(__file__).resolve().parent.parent
    html = (elc_root / "static" / "clinic_assist.html").read_text(encoding="utf-8")
    js = (elc_root / "static" / "js" / "clinic_assist.js").read_text(encoding="utf-8")
    assert "<script>" not in html.lower()
    assert "<style>" not in html.lower()
    assert "onclick=" not in html.lower()
    assert "innerHTML" not in js
    assert "outerHTML" not in js
    assert "insertAdjacentHTML" not in js
