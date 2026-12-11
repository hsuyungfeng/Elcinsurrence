"""Phase 4 API, chunked >1MB 413, origin 403, and CSP static scan tests."""

from __future__ import annotations

import io
import json
from pathlib import Path

from elc_audit_engine.api.app import create_app


def test_phase4_endpoints_and_security(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CLINIC_ASSIST_HMAC_KEY", "test-hmac-key")
    monkeypatch.setenv("ELC_DATA_DIR", str(tmp_path))
    app = create_app()
    client = app.test_client()

    # 1. GET /nhi6/health
    r_nhi = client.get("/api/clinic-assist/nhi6/health")
    assert r_nhi.status_code == 200
    assert r_nhi.get_json()["enabled"] is False

    # 2. POST /catalog/sync (forbidden body url)
    r_url = client.post("/api/clinic-assist/catalog/sync", json={"mode": "cloud_inbound", "url": "https://evil.com"})
    assert r_url.status_code == 400

    # 3. POST /catalog/sync manual_json + GET /catalog/selfpay
    r_sync = client.post(
        "/api/clinic-assist/catalog/sync",
        json={
            "mode": "manual_json",
            "items": [
                {
                    "item_code": "PRP_01",
                    "name": "PRP",
                    "category": "ORDER",
                    "anatomy_regions": ["EXTREMITIES_MSK"],
                    "unit_price": 10000,
                }
            ],
        },
    )
    assert r_sync.status_code == 200
    assert r_sync.get_json()["items_upserted"] == 1

    r_cat = client.get("/api/clinic-assist/catalog/selfpay")
    assert r_cat.status_code == 200
    assert r_cat.get_json()["count"] == 1

    # 4. POST /pre-intake/fhir
    r_fhir = client.post(
        "/api/clinic-assist/pre-intake/fhir",
        json={
            "resourceType": "Bundle",
            "entry": [
                {
                    "resource": {
                        "resourceType": "Patient",
                        "identifier": [{"value": "A123456789"}],
                        "name": [{"text": "測試病患"}],
                    }
                }
            ],
        },
    )
    assert r_fhir.status_code == 200
    assert r_fhir.get_json()["visit_date_warning"] is True

    # 5. Cross-site 403
    r_403 = client.post(
        "/api/clinic-assist/catalog/sync",
        headers={"Origin": "https://evil.example.com"},
        json={"mode": "cloud_inbound"},
    )
    assert r_403.status_code == 403


def test_chunked_1mb_limit_413_on_pre_intake_and_fhir(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CLINIC_ASSIST_HMAC_KEY", "test-hmac-key")
    monkeypatch.setenv("ELC_DATA_DIR", str(tmp_path))
    app = create_app()
    client = app.test_client()

    oversized = b'{"pad":"' + (b"a" * 1_050_000) + b'"}'
    for path in ("/api/clinic-assist/pre-intake", "/api/clinic-assist/pre-intake/fhir"):
        resp = client.post(path, data=io.BytesIO(oversized), content_type="application/json")
        assert resp.status_code == 413


def test_frontend_csp_static_scan() -> None:
    root = Path(__file__).resolve().parents[1]
    html = (root / "static" / "clinic_assist.html").read_text(encoding="utf-8")
    js = (root / "static" / "js" / "clinic_assist.js").read_text(encoding="utf-8")
    assert "on" + "click=" not in html.lower()
    assert "innerHTML" not in js
    assert "outerHTML" not in js
    assert "insertAdjacentHTML" not in js
