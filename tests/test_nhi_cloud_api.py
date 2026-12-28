"""測試 /api/nhi-cloud/* API 路由與擴充窄口安全邊界。"""

from __future__ import annotations

from pathlib import Path

import pytest

from elc_audit_engine.api import create_app
from elc_audit_engine.nhi_cloud import NhiCloudStore, NhiCloudSummaryWorker


@pytest.fixture()
def nhi_app(tmp_path: Path):
    app = create_app()
    app.config["TESTING"] = True
    store = NhiCloudStore(db_path=tmp_path / "nhi.sqlite3", hmac_key="api-test-hmac-key")
    worker = NhiCloudSummaryWorker(store, summarizer=lambda _r: ("測試摘要完成", "local_llm", "ready"))
    app.config["NHI_CLOUD_STORE"] = store
    app.config["NHI_CLOUD_WORKER"] = worker
    app.config["ELC_NHI_CLOUD_EXTENSION_TOKEN"] = "ext-secret-token-123"
    yield app
    worker.shutdown(wait=True)


def test_extension_gate_requires_valid_token(nhi_app):
    client = nhi_app.test_client()
    # 無 token -> 403
    r_bad = client.get(
        "/api/nhi-cloud/health",
        headers={"Origin": "chrome-extension://abcdefghijklmnop"},
    )
    assert r_bad.status_code == 403

    # 正確 token -> 200 且回填 CORS Origin
    r_ok = client.get(
        "/api/nhi-cloud/health",
        headers={
            "Origin": "chrome-extension://abcdefghijklmnop",
            "X-Elc-Extension-Token": "ext-secret-token-123",
        },
    )
    assert r_ok.status_code == 200
    assert r_ok.headers.get("Access-Control-Allow-Origin") == "chrome-extension://abcdefghijklmnop"

    # 非 /api/nhi-cloud/ingest|health 路由即使帶 token 也必須擋住跨站
    r_other = client.post(
        "/api/nhi-cloud/match",
        json={"name": "王大明", "dob": "1980-05-09"},
        headers={
            "Origin": "chrome-extension://abcdefghijklmnop",
            "X-Elc-Extension-Token": "ext-secret-token-123",
        },
    )
    assert r_other.status_code == 403


def test_ingest_match_recent_and_snapshot(nhi_app):
    client = nhi_app.test_client()
    r = client.post(
        "/api/nhi-cloud/ingest",
        json={
            "patient": {"name": "王大明", "national_id": "A123456789", "dob": "069-05-09"},
            "source_pc": "REG-01",
            "records": {"diagnoses": ["高血壓"]},
        },
        headers={
            "Origin": "chrome-extension://abcdefghijklmnop",
            "X-Elc-Extension-Token": "ext-secret-token-123",
        },
    )
    assert r.status_code == 201
    sid = r.get_json()["snapshot_id"]

    # 等 worker 完成
    nhi_app.config["NHI_CLOUD_WORKER"].shutdown(wait=True)

    r_snap = client.get(f"/api/nhi-cloud/snapshots/{sid}")
    assert r_snap.status_code == 200
    assert r_snap.get_json()["snapshot"]["summary_status"] == "ready"
    assert "A123456789" not in str(r_snap.get_json())

    r_match = client.post("/api/nhi-cloud/match", json={"name": "王大明", "dob": "1980-05-09"})
    assert r_match.status_code == 200
    assert r_match.get_json()["matched"] is True

    r_recent = client.get("/api/nhi-cloud/recent")
    assert r_recent.status_code == 200
    assert len(r_recent.get_json()["items"]) == 1
