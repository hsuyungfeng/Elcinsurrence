"""A-CR-09：狀態機語意——判定失敗不得記成已預審、驗證失敗不得 appealed、多步轉換原子。"""
# 判定呼叫已自路由層移至服務層（sampling_service.run_presubmission_check），故於服務模組打補丁。
from elc_audit_engine.services import sampling_service as sampling_routes
from types import SimpleNamespace

import pytest

from elc_audit_engine.case_store import CaseStore, IllegalTransitionError


def _fake_result(support_level, rule_found=True, llm_failed=None):
    if llm_failed is None:
        llm_failed = support_level is None and rule_found
    oj = SimpleNamespace(
        support_level=support_level, rule_found=rule_found, llm_failed=llm_failed,
        narratives=(), judgment=None, check_item=None,
    )
    return SimpleNamespace(comparison=SimpleNamespace(order_judgments=(oj,), records_degraded=True))


@pytest.fixture
def sampling_case(client, store):
    store.create(case_id="SAMP-1", kind="sampling", payload={"id": "SAMP-1"})
    return "SAMP-1"


def _audit(client, case_id):
    return client.post("/api/sampling/audit", json={"case_id": case_id, "order_code": "14050B"})


def test_llm_failure_moves_case_to_failed_not_reviewed(client, sampling_case, monkeypatch, store):
    monkeypatch.setattr(sampling_routes, "run_presubmission_check", lambda *a, **k: _fake_result(None))
    resp = _audit(client, sampling_case)
    assert resp.status_code == 200
    assert resp.get_json()["state_transition"] == "failed"
    rec = store.get(sampling_case)
    assert rec.state == "failed"
    assert "判定服務異常" in rec.failure_reason


def test_retry_after_failure_reaches_reviewed(client, sampling_case, monkeypatch, store):
    monkeypatch.setattr(sampling_routes, "run_presubmission_check", lambda *a, **k: _fake_result(None))
    _audit(client, sampling_case)
    monkeypatch.setattr(sampling_routes, "run_presubmission_check", lambda *a, **k: _fake_result("充分"))
    assert _audit(client, sampling_case).get_json()["state_transition"] == "ok"
    assert store.get(sampling_case).state == "reviewed"


def test_reaudit_of_reviewed_case_is_skipped(client, sampling_case, monkeypatch):
    monkeypatch.setattr(sampling_routes, "run_presubmission_check", lambda *a, **k: _fake_result("充分"))
    _audit(client, sampling_case)
    assert _audit(client, sampling_case).get_json()["state_transition"] == "skipped"


def test_no_judgments_does_not_touch_state(client, sampling_case, monkeypatch, store):
    empty = SimpleNamespace(comparison=SimpleNamespace(order_judgments=(), records_degraded=True))
    monkeypatch.setattr(sampling_routes, "run_presubmission_check", lambda *a, **k: empty)
    assert _audit(client, sampling_case).status_code == 400
    assert store.get(sampling_case).state == "imported"


def test_appeal_case_rejected_by_sampling_audit(client, store):
    store.create(case_id="APP-1", kind="appeal", payload={"id": "APP-1"})
    assert _audit(client, "APP-1").status_code == 409


def test_appeal_with_validation_errors_is_not_appealed(client, store):
    store.create(case_id="APP-2", kind="appeal", case_seq="9", payload={"id": "APP-2"})
    body = {"case_id": "APP-2", "case_seq": "9", "order_code": "64140C", "deduct_amount": 100}
    data = client.post("/api/appeal/generate", json=body).get_json()
    assert data["validation_errors"]
    assert data["state_transition"] == "skipped"
    assert store.get("APP-2").state == "imported"


def test_advance_is_atomic(tmp_path, store):
    store = CaseStore(db_path=str(tmp_path / "c.sqlite3"))
    store.create(case_id="X", kind="sampling")
    with pytest.raises(IllegalTransitionError):
        store.advance("X", ["parsed", "reviewed"])  # 第二步非法
    assert store.get("X").state == "imported"
    assert len(store.history("X")) == 1
