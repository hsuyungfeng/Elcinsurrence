import sys
import os
import json

import pytest

# Insert project root to sys.path so `config` package resolves during collection
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

# Phase 32-A：院內信任模式取代 API key 認證，故不再需要 ELC_API_KEYS。
# Flask 測試客戶端的 request.remote_addr 預設為 127.0.0.1（loopback），
# `is_trusted_source` 一律放行，因此測試無需額外設定信任網段。
# 需驗證「非信任來源被拒」的測試請以 environ_base={"REMOTE_ADDR": ...}
# 指定來源位址（見 tests/test_lan_trust.py）。


@pytest.fixture
def tmp_rule_db_path(tmp_path) -> str:
    """回傳一個尚未建立的暫存 SQLite DB 路徑（str），供規則庫測試使用。

    只回傳路徑，不建立檔案 — 實際建表由 rule_repository.db 負責
    （Plan 02）。使用 pytest 的 tmp_path，確保測試執行不會寫入
    專案正式的 data/db/rules.sqlite3。
    """
    return str(tmp_path / "test_rules.sqlite3")


# ── Phase 11 (appeal_print) fixtures ───────────────────────────


@pytest.fixture
def facility_config(tmp_path, monkeypatch):
    """測試用院所設定（D-04）：寫入 tmp_path/facility.json 並以
    monkeypatch 把 `settings.FACILITY_CONFIG_PATH` 指向該檔，回傳 dict。

    比照 test_config.py 的 monkeypatch 缺檔測試模式；11-03 才新增
    `FACILITY_CONFIG_PATH`／`load_facility_config()`，本 fixture 先行
    提供，供 11-02/11-03 的 render/write 與 config 測試使用。
    """
    from config import settings

    cfg = {
        "code": "3503250461",
        "name": "測試醫療院所",
        "address": "測試市測試區測試路1號",
        "physician_name": "測試醫師",
    }
    path = tmp_path / "facility.json"
    path.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(settings, "FACILITY_CONFIG_PATH", str(path), raising=False)
    return cfg


@pytest.fixture
def sample_appeal_draft():
    """構造 AppealDraft 的共用 factory（比照 test_appeal.py `_draft(**kwargs)`）。

    回傳一個閉包：`sample_appeal_draft(**overrides) -> AppealDraft`。
    缺省值含 case_class/case_seq/order_seq/order_code/visit_date/
    fee_year_month/reason1/reason2/p6_points；各測試只覆寫差異欄位。
    """
    from elc_audit_engine.generators.appeal import AppealDraft

    def _make(**kwargs):
        base = dict(
            case_class="D2",
            case_seq="18",
            order_seq="1",
            order_code="E5002C",
            visit_date="2021-06-23",
            fee_year_month="202106",
            reason1="申復理由一",
            reason2="申復理由二",
            p6_points=300,
        )
        base.update(kwargs)
        return AppealDraft(**base)

    return _make


# ── API（app factory）fixtures ───────────────────────────────────


@pytest.fixture(autouse=True)
def _isolate_prod_runtime_paths(tmp_path, monkeypatch):
    """全套件防呆隔離（Phase 35）：所有測試預設將 CASES_DB_PATH 與 AUDIT_LOG_PATH 導向 tmp_path，
    嚴禁任一測試寫入正式 data/db/cases.sqlite3 或 data/audit/access.log。
    """
    from config import settings
    from elc_audit_engine import audit_log
    from elc_audit_engine.case_store import store as case_store_mod

    iso_db = str(tmp_path / "_isolated_cases.sqlite3")
    iso_audit = str(tmp_path / "_isolated_audit" / "access.log")

    monkeypatch.setenv("CASES_DB_PATH", iso_db)
    monkeypatch.setenv("AUDIT_LOG_PATH", iso_audit)
    monkeypatch.setattr(settings, "CASES_DB_PATH", iso_db)
    monkeypatch.setattr(case_store_mod, "CASES_DB_PATH", iso_db)
    monkeypatch.setattr(settings, "AUDIT_LOG_PATH", iso_audit)
    monkeypatch.setattr(audit_log, "AUDIT_LOG_PATH", iso_audit)

    prod_data = os.path.abspath(os.path.join(PROJECT_ROOT, "data"))
    assert not os.path.abspath(audit_log.AUDIT_LOG_PATH).startswith(prod_data)
    assert not os.path.abspath(case_store_mod.CASES_DB_PATH).startswith(prod_data)


@pytest.fixture
def make_api_app(tmp_path, monkeypatch):
    """以 create_app 建立隔離的 API app：暫存 CaseStore、暫存上傳目錄、暫存審計日誌。

    取代舊寫法（monkeypatch server 模組全域 `_case_store`／`_UPLOAD_DIR`），
    避免測試寫入專案 data/db/cases.sqlite3 或 data/audit/access.log。
    """
    def _make(api_keys: dict | None = None, *, case_store=None, **config):
        """建立測試 app。

        `api_keys` 保留為相容參數（Phase 32-A 後已無作用，院內信任模式不使用
        金鑰）；既有測試仍以位置引數傳入，故不移除簽章。
        """
        import ipaddress

        from config import settings
        from elc_audit_engine import audit_log
        from elc_audit_engine.api import create_app
        from elc_audit_engine.case_store import CaseStore

        iso_audit = str(tmp_path / "audit" / "access.log")
        monkeypatch.setattr(settings, "AUDIT_LOG_PATH", iso_audit)
        monkeypatch.setattr(audit_log, "AUDIT_LOG_PATH", iso_audit)

        cfg = {
            "TESTING": True,
            # 固定信任網段，避免測試結果隨執行主機的實際網路環境變動。
            "ELC_TRUSTED_SUBNETS": [ipaddress.ip_network("192.168.0.0/24")],
            "ELC_UPLOAD_DIR": str(tmp_path / "uploads"),
            "ELC_RAW_DIR": str(tmp_path / "uploads" / "raw"),
            "AUDIT_LOG_PATH": iso_audit,
        }
        cfg.update(config)
        return create_app(
            cfg,
            case_store=case_store or CaseStore(db_path=str(tmp_path / "cases.sqlite3")),
            migrate_legacy=False,
        )

    return _make



# ── LLM 隔離：全套 regression 不依賴 live 本機 LLM 服務 ─────────────────
# 三個模組以名字匯入 chat_completion，必須在各自模組上替換才會生效。
# 替換後的假函式立即拋出 requests.ConnectionError，服務層走既有的降級路徑
# （與 LLM 服務離線時行為相同），不再等待生成逾時。
# 需要真實 LLM 的測試請標記 @pytest.mark.live_llm（預設 `-m "not live_llm"` 排除）。
_LLM_CALL_SITES = (
    "elc_audit_engine.rule_repository.mapping.llm_client",
    "elc_audit_engine.comparator.soap_advice",
    "elc_audit_engine.comparator.judger",
    "elc_audit_engine.comparator.narratives",
)


@pytest.fixture(autouse=True)
def _isolate_audit_redaction_key(tmp_path, monkeypatch):
    """將審計脫敏金鑰檔隔離至 tmp_path，避免測試觸碰真實 ~/.config/elc-audit-engine/。"""
    monkeypatch.setenv("ELC_AUDIT_REDACTION_KEY_FILE", str(tmp_path / "audit-redaction.key"))


@pytest.fixture(autouse=True)
def _offline_llm(request, monkeypatch):
    if request.node.get_closest_marker("live_llm"):
        yield
        return

    import importlib

    import requests

    def _offline(*args, **kwargs):
        raise requests.ConnectionError("測試環境：LLM 已隔離（請以 live_llm 標記執行真實呼叫）")

    for module_name in _LLM_CALL_SITES:
        module = importlib.import_module(module_name)
        if hasattr(module, "chat_completion"):
            monkeypatch.setattr(module, "chat_completion", _offline)
    yield



def pytest_collection_modifyitems(config, items):
    """若環境未提供 ClinicAssist 兄弟儲存庫（例如獨立 CI runner），自動略過其整合測試。"""
    from pathlib import Path

    ca_root = Path(
        os.environ.get("CLINIC_ASSIST_ROOT")
        or (Path(PROJECT_ROOT).parent / "ClinicAssist")
    )
    if (ca_root / "src" / "clinic_assist").is_dir():
        return

    skip_marker = pytest.mark.skip(
        reason=f"ClinicAssist sibling repo not available at {ca_root}"
    )
    for item in items:
        if Path(str(item.fspath)).name.startswith("test_clinic_assist"):
            item.add_marker(skip_marker)
