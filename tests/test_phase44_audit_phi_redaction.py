"""Phase 44 (O-1) 審計與存取日誌雙層 PHI 脫敏測試。

測試案例一律使用合成假 ID（如 A123456789、F229871234、FA12345678），
絕不引用任何真實病患資料。
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
from types import SimpleNamespace

from elc_audit_engine import audit_log
from elc_audit_engine.gunicorn_logging import SanitizingGunicornLogger


def test_sanitize_roc_id_and_new_arc_and_preserve_suffix():
    p1 = audit_log.sanitize_audit_path("/api/vault/A123456789-2307")
    assert "A123456789" not in p1
    assert p1.startswith("/api/vault/redacted:")
    assert p1.endswith("-2307")
    assert re.fullmatch(r"/api/vault/redacted:[0-9a-f]{12}-2307", p1)

    p2 = audit_log.sanitize_audit_path("/api/vault/F829871234")
    assert "F829871234" not in p2
    assert re.fullmatch(r"/api/vault/redacted:[0-9a-f]{12}", p2)


def test_sanitize_url_encoded_and_preserve_unrelated_percent_segments():
    # %41 = 'A'，應還原比對並脫敏 ID，但保留 -2307 與無關的 /%62ook
    p = audit_log.sanitize_audit_path("/api/vault/%41123456789-2307/%62ook")
    assert "A123456789" not in p
    assert "%41123456789" not in p
    assert p.endswith("-2307/%62ook")
    assert re.fullmatch(r"/api/vault/redacted:[0-9a-f]{12}-2307/%62ook", p)

    # 無 ID 之一般百分號路徑原樣保留
    assert audit_log.sanitize_audit_path("/static/%62ook.css") == "/static/%62ook.css"


def test_no_false_positive_on_nhi_drug_codes_or_non_id_tokens():
    assert audit_log.sanitize_audit_path("/api/rules/drug/AC45123100") == "/api/rules/drug/AC45123100"
    assert audit_log.sanitize_audit_text("order=14050B date=20261217 cyc=CYC-20261217-001") == (
        "order=14050B date=20261217 cyc=CYC-20261217-001"
    )


def test_old_arc_only_redacted_on_patient_path_whitelist():
    # 明確病患路徑下之舊式居留證（2 英 + 8 數，第二碼 A-D）應脫敏
    p_vault = audit_log.sanitize_audit_path("/api/vault/FA12345678-2307")
    assert "FA12345678" not in p_vault
    assert re.fullmatch(r"/api/vault/redacted:[0-9a-f]{12}-2307", p_vault)

    p_handoff = audit_log.sanitize_audit_path("/api/clinic-assist/handoffs/patient/FB12345678")
    assert "FB12345678" not in p_handoff

    # 非病患路徑下不誤殺（與健保藥品代碼格式重疊）
    assert audit_log.sanitize_audit_path("/api/rules/drug/FA12345678") == "/api/rules/drug/FA12345678"


def test_hmac_key_separation_and_auto_create_0600(tmp_path, monkeypatch):
    key_file = tmp_path / "custom" / "audit-redaction.key"
    monkeypatch.delenv("ELC_AUDIT_REDACTION_SECRET", raising=False)
    monkeypatch.setenv("ELC_AUDIT_REDACTION_KEY_FILE", str(key_file))

    out1 = audit_log.sanitize_audit_path("/api/vault/F229871234")
    assert key_file.is_file()
    assert (os.stat(key_file).st_mode & 0o777) == 0o600
    # 同金鑰下具確定性
    assert audit_log.sanitize_audit_path("/api/vault/F229871234") == out1

    # 更換 ELC_AUDIT_REDACTION_SECRET 應產出不同雜湊
    monkeypatch.setenv("ELC_AUDIT_REDACTION_SECRET", "secret-alpha-1")
    h_alpha = audit_log.sanitize_audit_path("/api/vault/F229871234")
    monkeypatch.setenv("ELC_AUDIT_REDACTION_SECRET", "secret-beta-2")
    h_beta = audit_log.sanitize_audit_path("/api/vault/F229871234")
    assert h_alpha != h_beta


def test_record_access_redacts_path_and_detail_with_monkeypatched_audit_log_path(
    tmp_path, monkeypatch
):
    target = tmp_path / "access.log"
    monkeypatch.setattr(audit_log, "AUDIT_LOG_PATH", str(target))

    line = audit_log.record_access(
        caller_id="127.0.0.1",
        method="GET",
        path="/api/vault/A123456789-2307",
        status=200,
        detail={"vault_key": "A123456789-2307", "count": 3},
    )
    assert "A123456789" not in line
    parsed = json.loads(line)
    assert parsed["path"].startswith("/api/vault/redacted:")
    assert parsed["path"].endswith("-2307")
    assert parsed["detail"]["vault_key"].startswith("redacted:")
    assert parsed["detail"]["vault_key"].endswith("-2307")
    assert parsed["detail"]["count"] == 3
    assert target.read_text(encoding="utf-8").strip() == line


def test_flask_vault_and_security_403_logs_have_zero_plaintext_phi(
    make_api_app, tmp_path, monkeypatch, caplog
):
    iso_audit = tmp_path / "flask_access.log"
    monkeypatch.setattr(audit_log, "AUDIT_LOG_PATH", str(iso_audit))
    app = make_api_app()
    client = app.test_client()

    # 1. 正常存取 /api/vault/<ROC_ID>-2307
    resp = client.get("/api/vault/A123456789-2307")
    assert resp.status_code in (200, 404)
    if iso_audit.is_file():
        assert "A123456789" not in iso_audit.read_text(encoding="utf-8")

    # 2. 觸發 security.py 403 警告日誌（轉發標頭）
    with caplog.at_level(logging.WARNING):
        resp_403 = client.get(
            "/api/vault/A123456789-2307",
            headers={"X-Forwarded-For": "10.0.0.99"},
        )
    assert resp_403.status_code == 403
    assert "A123456789" not in caplog.text
    assert "redacted:" in caplog.text


def test_gunicorn_logger_atoms_sanitizes_r_u_q():
    cfg = SimpleNamespace(
        access_log_format='%(t)s %(h)s "%(r)s" %(s)s %(L)ss',
        errorlog="-",
        accesslog="-",
        loglevel="info",
        logconfig=None,
        logconfig_dict={},
        logconfig_json=None,
        syslog=False,
        syslog_addr="udp://localhost:514",
        syslog_prefix=None,
        syslog_facility="user",
        enable_stdio_inheritance=False,
        disable_redirect_access_to_syslog=False,
        capture_output=False,
    )
    logger = SanitizingGunicornLogger(cfg)
    environ = {
        "REQUEST_METHOD": "GET",
        "RAW_URI": "/api/vault/A123456789-2307?patient=F229871234",
        "PATH_INFO": "/api/vault/A123456789-2307",
        "QUERY_STRING": "patient=F229871234",
        "SERVER_PROTOCOL": "HTTP/1.1",
        "REMOTE_ADDR": "127.0.0.1",
    }
    resp = SimpleNamespace(status="200 OK", response_length=0, headers=[])
    req = SimpleNamespace(headers={})
    atoms = logger.atoms(resp, req, environ, SimpleNamespace(seconds=0, microseconds=1000))
    for k in ("r", "U", "q"):
        assert "A123456789" not in atoms[k]
        assert "F229871234" not in atoms[k]
    assert "-2307" in atoms["r"]


def test_sanitize_log_file_atomic_idempotent_and_cli(tmp_path):
    jsonl_log = tmp_path / "audit.log"
    jsonl_log.write_text(
        json.dumps(
            {
                "ts": "2026-12-17T00:00:00+00:00",
                "caller_id": "127.0.0.1",
                "method": "GET",
                "path": "/api/vault/A123456789-2307",
                "status": 200,
                "detail": {"note": "id=F229871234"},
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    plain_log = tmp_path / "gunicorn_access.log"
    plain_log.write_text(
        '[17/Dec/2026:10:00:00 +0800] 127.0.0.1 "GET /api/vault/A123456789-2307 HTTP/1.1" 200 0.01s\n',
        encoding="utf-8",
    )

    res1 = audit_log.sanitize_log_file(jsonl_log)
    assert res1["lines_total"] == 1
    assert res1["lines_redacted"] == 1
    assert res1["tokens_redacted"] == 2
    assert "A123456789" not in jsonl_log.read_text(encoding="utf-8")
    assert "F229871234" not in jsonl_log.read_text(encoding="utf-8")

    # 冪等性檢查
    res2 = audit_log.sanitize_log_file(jsonl_log)
    assert res2["lines_redacted"] == 0
    assert res2["tokens_redacted"] == 0

    # CLI 執行檢查（零 PHI 輸出）
    proc = subprocess.run(
        [sys.executable, "-m", "elc_audit_engine.audit_log", "sanitize-file", str(plain_log)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "A123456789" not in proc.stdout
    assert "A123456789" not in plain_log.read_text(encoding="utf-8")
    cli_summary = json.loads(proc.stdout)
    assert cli_summary[0]["lines_redacted"] == 1
    assert cli_summary[0]["tokens_redacted"] == 1
