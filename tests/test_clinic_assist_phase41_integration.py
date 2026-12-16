"""Phase 41 真實 ClinicAssist 整合測試（兄弟 repo 缺席時由 conftest.py 自動略過）。"""

from __future__ import annotations

import pytest

from config import settings
from elc_audit_engine.api.context import case_store
from elc_audit_engine.cycles.decision_bundle import run_cycle_decision_brain
from elc_audit_engine.cycles.drafts import submit_cycle_draft
from elc_audit_engine.cycles.store import create_cycle


@pytest.fixture(autouse=True)
def _isolate_data_dir(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    monkeypatch.setenv("DATA_DIR", str(data_dir))
    monkeypatch.setattr(settings, "DATA_DIR", data_dir)


def test_clinic_assist_phase41_decision_bundle_e2e(make_api_app):
    app = make_api_app()
    with app.app_context():
        store = case_store()
    client = app.test_client()

    cycle, _ = create_cycle(
        store,
        machine_id="M-INT-01",
        room_id="R-INT-1",
        command_id="cmd-int-1",
    )
    cid = cycle["cycle_id"]
    with store._connect() as conn:
        conn.execute(
            "UPDATE recording_cycles SET upload_complete = 1, state = 'AWAITING_DRAFT' WHERE cycle_id = ?",
            (cid,),
        )
        conn.commit()
    submit_cycle_draft(
        store,
        cycle_id=cid,
        payload={
            "session_id": f"int_{cid[:16]}",
            "soap": {
                "s": "慢性高血壓追蹤",
                "o": "BP 132/84 mmHg",
                "a": "I10 原發性高血壓",
                "p": "1. 規律服藥\n2. 兩週後回診量血壓",
            },
            "transcript": "血壓最近控制得不錯",
            "extras": {"suggestions": {"icd10": ["I10"]}},
        },
        actor="auto_pipeline",
    )

    bundle = run_cycle_decision_brain(
        store,
        cid,
        soap={
            "s": "慢性高血壓追蹤",
            "o": "BP 132/84 mmHg",
            "a": "I10 原發性高血壓",
            "p": "1. 規律服藥\n2. 兩週後回診量血壓",
        },
        icd10_codes=["I10"],
        patient_key="INT_PK_001",
    )
    assert bundle["brain_status"] in {"ready", "degraded"}

    resp = client.get(f"/api/live/encounter/{cid}/decision-bundle")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["cycle_id"] == cid
    assert "extracted_care_plan" in data
