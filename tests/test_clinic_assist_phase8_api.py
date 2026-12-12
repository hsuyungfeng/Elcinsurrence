"""Phase 8 Flask API tests for ClinicAssist recipe export/import and trial history."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from elc_audit_engine.api.app import create_app


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "case_store.sqlite3"
    monkeypatch.setenv("ELC_CASE_STORE_DB", str(db_path))
    app = create_app()
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c, db_path


def test_recipes_export_404_and_200_no_phi(client) -> None:
    c, _ = client
    resp404 = c.get("/api/clinic-assist/learning/recipes/export?specialty=general")
    assert resp404.status_code == 404

    resp_imp = c.post(
        "/api/clinic-assist/learning/recipes/import",
        json={
            "schema_version": "1.0",
            "specialty": "aesthetic",
            "operators": ["ratio_selfpay_per_visit", "log1p_visit_count"],
            "hyperparams_hint": {"l2": 1.0},
        },
    )
    assert resp_imp.status_code == 201

    resp200 = c.get("/api/clinic-assist/learning/recipes/export?specialty=aesthetic")
    assert resp200.status_code == 200
    data = resp200.get_json()
    assert data["specialty"] == "aesthetic"
    assert "clinic_id" not in data
    assert "name" not in data


def test_recipes_import_validation_limits_and_csrf(client) -> None:
    c, _ = client

    # 400: non-JSON Content-Type
    r_ct = c.post(
        "/api/clinic-assist/learning/recipes/import",
        data="{}",
        content_type="text/plain",
    )
    assert r_ct.status_code == 400

    # 400: extra key 'name'
    r_name = c.post(
        "/api/clinic-assist/learning/recipes/import",
        json={
            "schema_version": "1.0",
            "specialty": "general",
            "operators": [],
            "name": "PatientName",
        },
    )
    assert r_name.status_code == 400

    # 400: out-of-range hyperparams_hint
    r_hp = c.post(
        "/api/clinic-assist/learning/recipes/import",
        json={
            "schema_version": "1.0",
            "specialty": "general",
            "operators": [],
            "hyperparams_hint": {"l2": 999.0},
        },
    )
    assert r_hp.status_code == 400

    # 413: > 64KB
    big_payload = json.dumps(
        {
            "schema_version": "1.0",
            "specialty": "general",
            "operators": ["log1p_visit_count"] * 10000,
        }
    )
    r_big = c.post(
        "/api/clinic-assist/learning/recipes/import",
        data=big_payload,
        content_type="application/json",
    )
    assert r_big.status_code == 413

    # 403: cross-origin
    r_csrf = c.post(
        "/api/clinic-assist/learning/recipes/import",
        json={"schema_version": "1.0", "specialty": "general", "operators": []},
        headers={"Origin": "https://evil.example.com"},
    )
    assert r_csrf.status_code == 403

    # 201 -> 200 deduplicated -> 409 after 10
    ops_pool = [
        "ratio_selfpay_per_visit",
        "ratio_atc5_per_visit",
        "interaction_age_selfpay",
        "interaction_visit_selfpay",
        "log1p_visit_count",
        "log1p_atc5_count",
        "is_high_frequency_visitor",
        "is_polypharmacy",
        "is_senior_high_signal",
    ]
    r1 = c.post(
        "/api/clinic-assist/learning/recipes/import",
        json={"schema_version": "1.0", "specialty": "general", "operators": [ops_pool[0]]},
    )
    assert r1.status_code == 201
    r1_dup = c.post(
        "/api/clinic-assist/learning/recipes/import",
        json={"schema_version": "1.0", "specialty": "general", "operators": [ops_pool[0]]},
    )
    assert r1_dup.status_code == 200
    assert r1_dup.get_json()["deduplicated"] is True

    for i in range(1, 10):
        r_ok = c.post(
            "/api/clinic-assist/learning/recipes/import",
            json={
                "schema_version": "1.0",
                "specialty": "general",
                "operators": [ops_pool[i % len(ops_pool)], ops_pool[(i + 1) % len(ops_pool)]],
            },
        )
        assert r_ok.status_code == 201

    r_409 = c.post(
        "/api/clinic-assist/learning/recipes/import",
        json={"schema_version": "1.0", "specialty": "general", "operators": ops_pool[:4]},
    )
    assert r_409.status_code == 409


def test_learning_trials_endpoint(client) -> None:
    c, _ = client
    r_bad = c.get("/api/clinic-assist/learning/trials?limit=999")
    assert r_bad.status_code == 400

    from elc_audit_engine.api.context import case_store

    real_db_path = case_store().db_path
    conn = sqlite3.connect(str(real_db_path))
    try:
        conn.execute(
            """
            INSERT INTO clinic_assist_trial_history (
                trial_id, job_id, clinic_id, task_name, algorithm, config_hash,
                hyperparams_json, recipe_operators_json, sample_count, val_sample_count,
                val_auc, val_auc_ci_high, val_logloss, status, reject_reason, created_at
            ) VALUES ('TRL-1', 'JOB-1', 'default', 'selfpay_conversion', 'logistic_l2', 'abc123',
                      '{"l2": 1.0}', '[]', 40, 8, 0.75, 0.85, 0.55, 'selected', NULL, '2026-12-11T00:00:00Z')
            """
        )
        conn.commit()
    finally:
        conn.close()

    r_ok = c.get("/api/clinic-assist/learning/trials?limit=10")
    assert r_ok.status_code == 200
    data = r_ok.get_json()
    assert len(data["trials"]) == 1
    assert data["trials"][0]["trial_id"] == "TRL-1"
