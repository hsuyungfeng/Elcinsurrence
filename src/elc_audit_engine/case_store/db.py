"""案件狀態機 SQLite schema 定義與連線輔助函式。

沿用 `rule_repository/db.py` 既有慣例：schema 以模組層常數字串定義、
表名以白名單管控（不動態組裝 SQL 表名）、查詢一律走 `?` 參數化。
"""

from __future__ import annotations

import os
import sqlite3

# cases：案件目前狀態與最新 payload 快照。
#
# 欄位說明：
# - `kind`：`"sampling"`（抽樣預審）、`"appeal"`（核減申復）或 `"monthly"`
#   （當月申報檔預審，case_id 為內容雜湊 `MON-...`，批次見 payload.batch）。
# - `payload_json`：案件資料原樣 JSON（含 PHI：SOAP／病歷號／姓名等）；
#   因此 `data/db/cases.sqlite3` 必須被 `.gitignore` 排除，絕不進版控。
# - `failure_reason`：**只在 state='failed' 時有值**。與 `payload_json`
#   內的業務結論（如 `support_level`）分屬不同欄位，不可用同一欄表達
#   「系統失敗」與「判定裸奔」——此為 P1-1 教訓的直接延伸：系統故障
#   必須與業務結論可區分，不得混在一起讓下游誤判。
SCHEMA_CASES = (
    "CREATE TABLE IF NOT EXISTS cases ("
    "case_id TEXT PRIMARY KEY, "
    "kind TEXT NOT NULL, "
    "state TEXT NOT NULL, "
    "case_seq TEXT, "
    "order_code TEXT, "
    "payload_json TEXT, "
    "created_at TEXT NOT NULL, "
    "updated_at TEXT NOT NULL, "
    "failure_reason TEXT"
    ")"
)

# case_transitions：每次成功轉換留一列，供申復流程可追溯。
#
# - `from_state` 為 NULL 代表建案（初始寫入 imported 的那一列）。
# - `actor` 記錄推進者識別（09-03 會傳入 `g.caller_id`）；**不記 PHI**，
#   與審計日誌（`AUDIT_LOG_PATH`）同一原則：只記識別碼層級的存取事實。
SCHEMA_TRANSITIONS = (
    "CREATE TABLE IF NOT EXISTS case_transitions ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, "
    "case_id TEXT NOT NULL, "
    "from_state TEXT, "
    "to_state TEXT NOT NULL, "
    "reason TEXT, "
    "actor TEXT, "
    "created_at TEXT NOT NULL"
    ")"
)

# case_artifacts：案件衍生產物（目前為 appeal_draft：/api/appeal/generate
# 產出的 render_appeal_json 契約），供佐證包列印等下游讀取（A-CR-04）。
# 每案每種產物一列，重新生成即覆寫（updated_at 記最後生成時間）。
# 內容含 PHI，與 cases.payload_json 同屬 cases.sqlite3，不進版控。
SCHEMA_ARTIFACTS = (
    "CREATE TABLE IF NOT EXISTS case_artifacts ("
    "case_id TEXT NOT NULL, "
    "name TEXT NOT NULL, "
    "content_json TEXT NOT NULL, "
    "updated_at TEXT NOT NULL, "
    "PRIMARY KEY (case_id, name)"
    ")"
)

# 同步版任務佇列的主查詢路徑：依 (state, kind) 取件。
SCHEMA_INDEX_CASES_STATE_KIND = (
    "CREATE INDEX IF NOT EXISTS idx_cases_state_kind ON cases (state, kind)"
)
# 依 case_id 取歷史，依 id 升冪即為時間順序。
SCHEMA_INDEX_TRANSITIONS_CASE = (
    "CREATE INDEX IF NOT EXISTS idx_transitions_case ON case_transitions (case_id, id)"
)
# 地端橋接任務查詢（kind='bridge'，依 payload.status 篩選後按 created_at 排序）。
# 取代舊的「讀 1000 筆再於 Python 過濾」寫法（P1-1），避免歷史紀錄超過上限時靜默丟件。
SCHEMA_INDEX_CASES_BRIDGE_STATUS = (
    "CREATE INDEX IF NOT EXISTS idx_cases_bridge_status "
    "ON cases (kind, json_extract(payload_json, '$.status'), created_at)"
)
# 當月申報批次查詢（kind='monthly'，payload.batch 如 MONTHLY-202307）。
# 表達式索引不需遷移既有資料表；IF NOT EXISTS 對舊 DB 冪等。
SCHEMA_INDEX_CASES_BATCH = (
    "CREATE INDEX IF NOT EXISTS idx_cases_batch "
    "ON cases (kind, json_extract(payload_json, '$.batch'))"
)

# SQL 表名一律寫死於靜態語句，不動態組裝——與 rule_repository 同慣例
# （T-09-13 mitigation）。若日後新增依表名查詢的介面，再比照
# rule_repository 加白名單。


# soap_templates：通用處置／手術範例病歷快取（Plan 15-04）。
# 鍵為 (order_code, primary_diagnosis)：同一醫令＋同一主診斷共用一份範本，避免重複呼叫 LLM。
# `soap_json` 為 {"s","o","a","p"}；`source` 記錄來源（llm_validated／physician_edited）。
SCHEMA_SOAP_TEMPLATES = (
    "CREATE TABLE IF NOT EXISTS soap_templates ("
    "order_code TEXT NOT NULL, "
    "primary_diagnosis TEXT NOT NULL, "
    "soap_json TEXT NOT NULL, "
    "source TEXT NOT NULL, "
    "quality_score INTEGER, "
    "created_at TEXT NOT NULL, "
    "PRIMARY KEY (order_code, primary_diagnosis)"
    ")"
)

# Phase 29: soap_drafts（LLM 預生成 SOAP 草稿、醫師審核與 HIS 回填進度）
SCHEMA_SOAP_DRAFTS = (
    "CREATE TABLE IF NOT EXISTS soap_drafts ("
    "draft_id TEXT PRIMARY KEY, "
    "case_id TEXT NOT NULL, "
    "order_code TEXT, "
    "version INTEGER NOT NULL DEFAULT 1, "
    "state TEXT NOT NULL, "
    "soap_json TEXT NOT NULL, "
    "content_hash TEXT NOT NULL, "
    "quality_score INTEGER, "
    "quality_issues_json TEXT, "
    "comparison_json TEXT, "
    "reviewer_id TEXT, "
    "review_decision TEXT, "
    "review_reason TEXT, "
    "reviewed_at TEXT, "
    "pushed_at TEXT, "
    "agent_id TEXT, "
    "failure_reason TEXT, "
    "his_job_id TEXT, "
    "his_machine_id TEXT, "
    "created_at TEXT NOT NULL, "
    "updated_at TEXT NOT NULL"
    ")"
)
SCHEMA_INDEX_SOAP_DRAFTS_CASE = (
    "CREATE INDEX IF NOT EXISTS idx_soap_drafts_case ON soap_drafts (case_id)"
)
SCHEMA_INDEX_SOAP_DRAFTS_STATE = (
    "CREATE INDEX IF NOT EXISTS idx_soap_drafts_state ON soap_drafts (state)"
)
SCHEMA_INDEX_SOAP_DRAFTS_CASE_HASH = (
    "CREATE INDEX IF NOT EXISTS idx_soap_drafts_case_hash ON soap_drafts (case_id, content_hash)"
)

# soap_draft_history：醫師編修歷史與版本追蹤
SCHEMA_SOAP_DRAFT_HISTORY = (
    "CREATE TABLE IF NOT EXISTS soap_draft_history ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, "
    "draft_id TEXT NOT NULL, "
    "version INTEGER NOT NULL, "
    "state TEXT NOT NULL, "
    "soap_json TEXT NOT NULL, "
    "content_hash TEXT NOT NULL, "
    "reviewer_id TEXT, "
    "review_decision TEXT, "
    "review_reason TEXT, "
    "created_at TEXT NOT NULL"
    ")"
)
SCHEMA_INDEX_SOAP_DRAFT_HIST = (
    "CREATE INDEX IF NOT EXISTS idx_soap_draft_hist ON soap_draft_history (draft_id, version)"
)

# agent_heartbeats：Windows Agent 心跳登記表
SCHEMA_AGENT_HEARTBEATS = (
    "CREATE TABLE IF NOT EXISTS agent_heartbeats ("
    "agent_id TEXT PRIMARY KEY, "
    "version TEXT, "
    "his_status TEXT, "
    "client_timestamp TEXT, "
    "last_heartbeat_at TEXT NOT NULL"
    ")"
)

# soap_recording_sessions：SoapVoice 錄音接收冪等登記表（Phase 30）
SCHEMA_SOAP_RECORDING_SESSIONS = (
    "CREATE TABLE IF NOT EXISTS soap_recording_sessions ("
    "session_id TEXT PRIMARY KEY, "
    "draft_id TEXT NOT NULL, "
    "caller TEXT, "
    "created_at TEXT NOT NULL"
    ")"
)

# soap_settings：全域與診所層 SOAP 設定鍵值表（Phase 30：自動接入開關等）
SCHEMA_SOAP_SETTINGS = (
    "CREATE TABLE IF NOT EXISTS soap_settings ("
    "key TEXT PRIMARY KEY, "
    "value TEXT NOT NULL, "
    "updated_at TEXT NOT NULL, "
    "updated_by TEXT"
    ")"
)

# ── Phase 31: 循環狀態機與多連線監控資料表 ─────────────────────────────

SCHEMA_RECORDING_CYCLES = (
    "CREATE TABLE IF NOT EXISTS recording_cycles ("
    "cycle_id TEXT PRIMARY KEY, "
    "machine_id TEXT NOT NULL, "
    "room_id TEXT, "
    "state TEXT NOT NULL, "
    "command_id TEXT UNIQUE NOT NULL, "
    "stop_command_id TEXT, "
    "session_id TEXT UNIQUE, "
    "draft_id TEXT, "
    "total_chunks INTEGER, "
    "audio_sha256 TEXT, "
    "upload_complete INTEGER NOT NULL DEFAULT 0, "
    "audio_path TEXT, "
    "transcript_path TEXT, "
    "extras_json TEXT, "
    "last_error TEXT, "
    "created_by TEXT, "
    "created_at TEXT NOT NULL, "
    "updated_at TEXT NOT NULL, "
    "archived_at TEXT, "
    "trigger_mode TEXT NOT NULL DEFAULT 'manual', "
    "preroll_sec REAL NOT NULL DEFAULT 0.0"
    ")"
)

SCHEMA_INDEX_RECORDING_CYCLES_ACTIVE = (
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_recording_cycles_machine_active "
    "ON recording_cycles (machine_id) "
    "WHERE state NOT IN ('ARCHIVED', 'ABANDONED')"
)

SCHEMA_CYCLE_EVENTS = (
    "CREATE TABLE IF NOT EXISTS cycle_events ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, "
    "cycle_id TEXT NOT NULL, "
    "from_state TEXT, "
    "to_state TEXT NOT NULL, "
    "actor TEXT, "
    "reason_code TEXT, "
    "created_at TEXT NOT NULL"
    ")"
)

SCHEMA_CYCLE_CHUNKS = (
    "CREATE TABLE IF NOT EXISTS cycle_chunks ("
    "cycle_id TEXT NOT NULL, "
    "seq INTEGER NOT NULL, "
    "sha256 TEXT NOT NULL, "
    "size_bytes INTEGER NOT NULL, "
    "path TEXT NOT NULL, "
    "received_at TEXT NOT NULL, "
    "PRIMARY KEY (cycle_id, seq)"
    ")"
)

SCHEMA_CYCLE_CONFIRMATIONS = (
    "CREATE TABLE IF NOT EXISTS cycle_confirmations ("
    "cycle_id TEXT PRIMARY KEY, "
    "draft_id TEXT NOT NULL, "
    "version INTEGER NOT NULL, "
    "content_hash TEXT NOT NULL, "
    "soap_json TEXT NOT NULL, "
    "extras_json TEXT, "
    "reviewer_id TEXT, "
    "confirmed_at TEXT NOT NULL"
    ")"
)

SCHEMA_CLIENT_PRESENCE = (
    "CREATE TABLE IF NOT EXISTS client_presence ("
    "machine_id TEXT PRIMARY KEY, "
    "machine_name TEXT, "
    "room_id TEXT, "
    "bar_state TEXT, "
    "soapvoice_state TEXT, "
    "chunks_pending INTEGER, "
    "app_version TEXT, "
    "client_subnet TEXT, "
    "caller_id TEXT, "
    "last_seen_at TEXT NOT NULL, "
    "vad_listening INTEGER NOT NULL DEFAULT 0"
    ")"
)


SCHEMA_CLINIC_ASSIST_PRE_INTAKES = """
CREATE TABLE IF NOT EXISTS clinic_assist_pre_intakes (
    intake_id TEXT PRIMARY KEY,
    visit_date TEXT NOT NULL,
    patient_key TEXT NOT NULL,
    identity_type TEXT NOT NULL,
    chart_no TEXT,
    patient_profile_json TEXT NOT NULL,
    cloud_records_json TEXT NOT NULL,
    clinic_history_json TEXT NOT NULL,
    source_machine_id TEXT,
    status TEXT NOT NULL DEFAULT 'ready',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(visit_date, patient_key)
)
"""

SCHEMA_INDEX_CA_PRE_INTAKES_DATE_STATUS = """
CREATE INDEX IF NOT EXISTS idx_ca_pre_intakes_date_status
    ON clinic_assist_pre_intakes (visit_date, status, updated_at)
"""

SCHEMA_INDEX_CA_PRE_INTAKES_CHART_IDENTITY = """
CREATE INDEX IF NOT EXISTS idx_ca_pre_intakes_chart_identity
    ON clinic_assist_pre_intakes (chart_no, identity_type)
"""

SCHEMA_CLINIC_ASSIST_SCORES = """
CREATE TABLE IF NOT EXISTS clinic_assist_scores (
    intake_id TEXT PRIMARY KEY,
    total_score INTEGER NOT NULL,
    tier TEXT NOT NULL,
    visit_count INTEGER NOT NULL DEFAULT 0,
    top_diagnoses_json TEXT NOT NULL,
    red_flags_json TEXT NOT NULL,
    cloud_summary_json TEXT NOT NULL,
    selfpay_signals_json TEXT NOT NULL,
    scored_at TEXT NOT NULL
)
"""

SCHEMA_INDEX_CA_SCORES_TIER_SCORE = """
CREATE INDEX IF NOT EXISTS idx_ca_scores_tier_score
    ON clinic_assist_scores (tier, total_score DESC)
"""

SCHEMA_CLINIC_ASSIST_SELFPAY_LEADS = """
CREATE TABLE IF NOT EXISTS clinic_assist_selfpay_leads (
    lead_id TEXT PRIMARY KEY,
    intake_id TEXT NOT NULL UNIQUE,
    patient_key TEXT NOT NULL,
    is_selfpay_patient INTEGER NOT NULL DEFAULT 0,
    lead_status TEXT NOT NULL DEFAULT 'new',
    recommended_items_json TEXT NOT NULL DEFAULT '[]',
    notes TEXT,
    synced_to_cloud INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""

SCHEMA_INDEX_CA_LEADS_STATUS = """
CREATE INDEX IF NOT EXISTS idx_ca_leads_status
    ON clinic_assist_selfpay_leads (lead_status, is_selfpay_patient)
"""

SCHEMA_CLINIC_ASSIST_SELFPAY_OUTCOMES = """
CREATE TABLE IF NOT EXISTS clinic_assist_selfpay_outcomes (
    outcome_id TEXT PRIMARY KEY,
    clinic_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    patient_key TEXT NOT NULL,
    lead_id TEXT,
    crm_chart_no TEXT NOT NULL,
    outcome_type TEXT NOT NULL,
    amount_ntd INTEGER NOT NULL DEFAULT 0,
    occurred_at TEXT NOT NULL,
    source_system TEXT NOT NULL DEFAULT 'crm_schedule',
    note TEXT,
    raw_payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(clinic_id, idempotency_key)
)
"""

SCHEMA_INDEX_CA_OUTCOMES_PATIENT_OCCURRED = """
CREATE INDEX IF NOT EXISTS idx_ca_outcomes_patient_occurred
    ON clinic_assist_selfpay_outcomes (patient_key, occurred_at DESC)
"""

SCHEMA_INDEX_CA_OUTCOMES_LEAD = """
CREATE INDEX IF NOT EXISTS idx_ca_outcomes_lead
    ON clinic_assist_selfpay_outcomes (lead_id)
"""

SCHEMA_CLINIC_ASSIST_LEARNING_EVENTS = """
CREATE TABLE IF NOT EXISTS clinic_assist_learning_events (
    event_id TEXT PRIMARY KEY,
    clinic_id TEXT NOT NULL DEFAULT 'default',
    event_domain TEXT NOT NULL,
    source_ref_id TEXT NOT NULL,
    item_key TEXT NOT NULL,
    context_key TEXT NOT NULL,
    features_json TEXT NOT NULL,
    label INTEGER NOT NULL,
    occurred_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(clinic_id, event_domain, source_ref_id, item_key)
)
"""

SCHEMA_INDEX_CA_LEARNING_EVENTS_DOMAIN_CTX = """
CREATE INDEX IF NOT EXISTS idx_ca_learning_events_domain_ctx
    ON clinic_assist_learning_events (clinic_id, event_domain, context_key, item_key)
"""

SCHEMA_INDEX_CA_LEARNING_EVENTS_TIME = """
CREATE INDEX IF NOT EXISTS idx_ca_learning_events_time
    ON clinic_assist_learning_events (clinic_id, event_domain, occurred_at DESC)
"""

SCHEMA_CLINIC_ASSIST_MODEL_REGISTRY = """
CREATE TABLE IF NOT EXISTS clinic_assist_model_registry (
    model_id TEXT PRIMARY KEY,
    clinic_id TEXT NOT NULL DEFAULT 'default',
    task_name TEXT NOT NULL,
    algorithm TEXT NOT NULL,
    hyperparams_json TEXT NOT NULL,
    selected_features_json TEXT NOT NULL,
    metrics_json TEXT NOT NULL,
    artifact_json TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    activated_at TEXT
)
"""

SCHEMA_INDEX_CA_MODEL_REGISTRY_ACTIVE = """
CREATE INDEX IF NOT EXISTS idx_ca_model_registry_active
    ON clinic_assist_model_registry (clinic_id, task_name, status, activated_at DESC)
"""

SCHEMA_INDEX_CA_MODEL_REGISTRY_ONE_ACTIVE = """
CREATE UNIQUE INDEX IF NOT EXISTS idx_ca_model_registry_one_active
    ON clinic_assist_model_registry (clinic_id, task_name)
    WHERE status = 'active'
"""

SCHEMA_CLINIC_ASSIST_TRAINING_JOBS = """
CREATE TABLE IF NOT EXISTS clinic_assist_training_jobs (
    job_id TEXT PRIMARY KEY,
    clinic_id TEXT NOT NULL DEFAULT 'default',
    task_name TEXT NOT NULL,
    status TEXT NOT NULL,
    pid INTEGER,
    result_json TEXT,
    error_message TEXT,
    started_at TEXT NOT NULL,
    heartbeat_at TEXT NOT NULL,
    finished_at TEXT
)
"""

SCHEMA_INDEX_CA_TRAINING_JOBS_CLINIC_STATUS = """
CREATE INDEX IF NOT EXISTS idx_ca_training_jobs_clinic_status
    ON clinic_assist_training_jobs (clinic_id, status, heartbeat_at DESC)
"""

SCHEMA_CLINIC_ASSIST_FEATURE_RECIPES = """
CREATE TABLE IF NOT EXISTS clinic_assist_feature_recipes (
    recipe_id TEXT PRIMARY KEY,
    clinic_id TEXT NOT NULL,
    specialty TEXT NOT NULL DEFAULT 'general',
    name TEXT NOT NULL,
    recipe_hash TEXT NOT NULL,
    operators_json TEXT NOT NULL,
    hyperparams_hint_json TEXT NOT NULL DEFAULT '{}',
    source_type TEXT NOT NULL DEFAULT 'local',
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    UNIQUE (clinic_id, recipe_hash)
)
"""

SCHEMA_INDEX_CA_RECIPES_CLINIC_ACTIVE = """
CREATE INDEX IF NOT EXISTS idx_ca_recipes_clinic_active
    ON clinic_assist_feature_recipes (clinic_id, is_active, created_at DESC)
"""

SCHEMA_CLINIC_ASSIST_TRIAL_HISTORY = """
CREATE TABLE IF NOT EXISTS clinic_assist_trial_history (
    trial_id TEXT PRIMARY KEY,
    job_id TEXT,
    clinic_id TEXT NOT NULL,
    task_name TEXT NOT NULL DEFAULT 'selfpay_conversion',
    algorithm TEXT NOT NULL,
    config_hash TEXT NOT NULL,
    hyperparams_json TEXT NOT NULL,
    recipe_operators_json TEXT NOT NULL,
    sample_count INTEGER NOT NULL,
    val_sample_count INTEGER NOT NULL DEFAULT 0,
    val_auc REAL,
    val_auc_ci_high REAL,
    val_logloss REAL,
    status TEXT NOT NULL,
    reject_reason TEXT,
    created_at TEXT NOT NULL
)
"""

SCHEMA_INDEX_CA_TRIAL_HISTORY_LOOKUP = """
CREATE INDEX IF NOT EXISTS idx_ca_trial_history_lookup
    ON clinic_assist_trial_history (clinic_id, task_name, config_hash, created_at DESC)
"""

SCHEMA_CLINIC_ASSIST_CONSULTS = """
CREATE TABLE IF NOT EXISTS clinic_assist_consults (
    consult_id TEXT PRIMARY KEY,
    intake_id TEXT,
    cycle_id TEXT,
    visit_date TEXT NOT NULL,
    soap_json TEXT NOT NULL,
    proposed_json TEXT NOT NULL,
    advice_json TEXT NOT NULL,
    confirmed_json TEXT,
    state TEXT NOT NULL DEFAULT 'advised',
    his_job_id TEXT,
    target_machine_id TEXT,
    llm_used INTEGER NOT NULL DEFAULT 0,
    llm_degraded INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""

SCHEMA_INDEX_CA_CONSULTS_INTAKE_DATE = """
CREATE INDEX IF NOT EXISTS idx_ca_consults_intake_date
    ON clinic_assist_consults (intake_id, visit_date, updated_at)
"""

SCHEMA_INDEX_CA_CONSULTS_STATE_JOB = """
CREATE INDEX IF NOT EXISTS idx_ca_consults_state_job
    ON clinic_assist_consults (state, his_job_id)
"""


SCHEMA_CLINIC_ASSIST_SELFPAY_ANALYSES = """
CREATE TABLE IF NOT EXISTS clinic_assist_selfpay_analyses (
    analysis_id TEXT PRIMARY KEY,
    consult_id TEXT,
    intake_id TEXT NOT NULL,
    patient_key TEXT NOT NULL,
    visit_date TEXT NOT NULL,
    recommended_items_json TEXT NOT NULL,
    followups_json TEXT NOT NULL,
    physician_script TEXT NOT NULL,
    counter_script TEXT NOT NULL,
    estimated_tier TEXT NOT NULL,
    context_hash TEXT NOT NULL,
    llm_used INTEGER NOT NULL DEFAULT 0,
    llm_degraded INTEGER NOT NULL DEFAULT 0,
    degrade_reason TEXT,
    model_name TEXT,
    created_at TEXT NOT NULL
)
"""

SCHEMA_INDEX_CA_SELFPAY_ANALYSES_INTAKE_CREATED = """
CREATE INDEX IF NOT EXISTS idx_ca_selfpay_analyses_intake_created
    ON clinic_assist_selfpay_analyses (intake_id, created_at DESC)
"""

SCHEMA_INDEX_CA_SELFPAY_ANALYSES_CONSULT = """
CREATE INDEX IF NOT EXISTS idx_ca_selfpay_analyses_consult
    ON clinic_assist_selfpay_analyses (consult_id)
"""

SCHEMA_CLINIC_ASSIST_SYNC_OUTBOX = """
CREATE TABLE IF NOT EXISTS clinic_assist_sync_outbox (
    outbox_id TEXT PRIMARY KEY,
    target_system TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    intake_id TEXT,
    consult_id TEXT,
    lead_id TEXT,
    patient_key TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending',
    locked_until TEXT,
    http_status INTEGER,
    response_summary_json TEXT,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    sent_at TEXT,
    UNIQUE(target_system, idempotency_key)
)
"""

SCHEMA_INDEX_CA_SYNC_OUTBOX_STATE_LOCKED = """
CREATE INDEX IF NOT EXISTS idx_ca_sync_outbox_state_locked
    ON clinic_assist_sync_outbox (state, locked_until, updated_at)
"""

SCHEMA_INDEX_CA_SYNC_OUTBOX_LEAD = """
CREATE INDEX IF NOT EXISTS idx_ca_sync_outbox_lead
    ON clinic_assist_sync_outbox (lead_id, target_system)
"""

SCHEMA_CLINIC_ASSIST_SELFPAY_CATALOG = """
CREATE TABLE IF NOT EXISTS clinic_assist_selfpay_catalog (
    item_code TEXT PRIMARY KEY,
    clinic_id TEXT NOT NULL DEFAULT 'default',
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    anatomy_regions_json TEXT NOT NULL,
    unit_price INTEGER NOT NULL DEFAULT 0,
    treatment_tag TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    pageindex_doc_id TEXT,
    is_active INTEGER NOT NULL DEFAULT 1,
    source_version TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
)
"""

SCHEMA_INDEX_CA_SELFPAY_CATALOG_ACTIVE_CAT = """
CREATE INDEX IF NOT EXISTS idx_ca_selfpay_catalog_active_cat
    ON clinic_assist_selfpay_catalog (is_active, category, item_code)
"""

SCHEMA_CLINIC_ASSIST_CATALOG_SYNC_RUNS = """
CREATE TABLE IF NOT EXISTS clinic_assist_catalog_sync_runs (
    run_id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    state TEXT NOT NULL,
    items_upserted INTEGER NOT NULL DEFAULT 0,
    items_deactivated INTEGER NOT NULL DEFAULT 0,
    content_hash TEXT,
    error_message TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL
)
"""

SCHEMA_INDEX_CA_CATALOG_SYNC_RUNS_STARTED = """
CREATE INDEX IF NOT EXISTS idx_ca_catalog_sync_runs_started
    ON clinic_assist_catalog_sync_runs (started_at DESC)
"""

SCHEMA_CLINIC_ASSIST_RATIONALITY_AUDITS = """
CREATE TABLE IF NOT EXISTS clinic_assist_rationality_audits (
    audit_id TEXT PRIMARY KEY,
    clinic_id TEXT NOT NULL DEFAULT 'default',
    patient_key TEXT NOT NULL,
    consult_id TEXT,
    intake_id TEXT,
    visit_date TEXT NOT NULL,
    snapshot_hash TEXT NOT NULL,
    overall_light TEXT NOT NULL,
    rule_findings_json TEXT NOT NULL DEFAULT '[]',
    llm_findings_json TEXT NOT NULL DEFAULT '[]',
    physician_decision TEXT NOT NULL DEFAULT 'pending',
    override_reason TEXT,
    llm_used INTEGER NOT NULL DEFAULT 0,
    llm_degraded INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""

SCHEMA_INDEX_CA_RATIONALITY_PATIENT_DATE = """
CREATE INDEX IF NOT EXISTS idx_ca_rationality_patient_date
    ON clinic_assist_rationality_audits (patient_key, visit_date, created_at DESC)
"""

SCHEMA_INDEX_CA_RATIONALITY_CONSULT = """
CREATE INDEX IF NOT EXISTS idx_ca_rationality_consult
    ON clinic_assist_rationality_audits (consult_id)
"""

SCHEMA_CLINIC_ASSIST_HANDOFFS = """
CREATE TABLE IF NOT EXISTS clinic_assist_handoffs (
    handoff_id TEXT PRIMARY KEY,
    clinic_id TEXT NOT NULL DEFAULT 'default',
    patient_key TEXT NOT NULL,
    consult_id TEXT,
    intake_id TEXT,
    visit_date TEXT NOT NULL,
    today_procedures_json TEXT NOT NULL DEFAULT '[]',
    future_plan_json TEXT NOT NULL DEFAULT '[]',
    plan_rationality_json TEXT NOT NULL DEFAULT '{}',
    next_visit_checklist_json TEXT NOT NULL DEFAULT '[]',
    red_flag_warnings_json TEXT NOT NULL DEFAULT '[]',
    guideline_refs_json TEXT NOT NULL DEFAULT '[]',
    his_writeback_state TEXT NOT NULL DEFAULT 'none',
    crm_preschedule_outbox_id TEXT,
    llm_used INTEGER NOT NULL DEFAULT 0,
    llm_degraded INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""

SCHEMA_INDEX_CA_HANDOFFS_PATIENT_DATE = """
CREATE INDEX IF NOT EXISTS idx_ca_handoffs_patient_date
    ON clinic_assist_handoffs (patient_key, visit_date DESC, created_at DESC)
"""

SCHEMA_INDEX_CA_HANDOFFS_CONSULT = """
CREATE INDEX IF NOT EXISTS idx_ca_handoffs_consult
    ON clinic_assist_handoffs (consult_id)
"""

SCHEMA_CLINIC_ASSIST_GUIDELINE_VERSIONS = """
CREATE TABLE IF NOT EXISTS clinic_assist_guideline_versions (
    guideline_id TEXT PRIMARY KEY,
    file_name TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    status TEXT NOT NULL,
    approved_by TEXT,
    version TEXT,
    indexed_at TEXT NOT NULL
)
"""

SCHEMA_INDEX_CA_GUIDELINE_VERSIONS_STATUS = """
CREATE INDEX IF NOT EXISTS idx_ca_guideline_versions_status
    ON clinic_assist_guideline_versions (status, indexed_at DESC)
"""


def get_connection(db_path: str) -> sqlite3.Connection:
    """建立（或開啟）SQLite 連線，回傳前確保父目錄存在。

    Args:
        db_path: SQLite 檔案路徑。

    Returns:
        `row_factory` 設為 `sqlite3.Row` 的連線物件，並已啟用外鍵約束。
    """
    parent_dir = os.path.dirname(db_path)
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_schema(db_path: str) -> None:
    """在 `db_path` 指向的資料庫建立各業務表與索引（冪等）。"""
    conn = get_connection(db_path)
    try:
        conn.execute(SCHEMA_CASES)
        conn.execute(SCHEMA_TRANSITIONS)
        conn.execute(SCHEMA_ARTIFACTS)
        conn.execute(SCHEMA_INDEX_CASES_STATE_KIND)
        conn.execute(SCHEMA_INDEX_TRANSITIONS_CASE)
        conn.execute(SCHEMA_INDEX_CASES_BATCH)
        conn.execute(SCHEMA_INDEX_CASES_BRIDGE_STATUS)
        conn.execute(SCHEMA_SOAP_TEMPLATES)
        conn.execute(SCHEMA_SOAP_DRAFTS)
        conn.execute(SCHEMA_INDEX_SOAP_DRAFTS_CASE)
        conn.execute(SCHEMA_INDEX_SOAP_DRAFTS_STATE)
        conn.execute(SCHEMA_INDEX_SOAP_DRAFTS_CASE_HASH)
        conn.execute(SCHEMA_SOAP_DRAFT_HISTORY)
        conn.execute(SCHEMA_INDEX_SOAP_DRAFT_HIST)
        conn.execute(SCHEMA_AGENT_HEARTBEATS)
        conn.execute(SCHEMA_SOAP_RECORDING_SESSIONS)
        conn.execute(SCHEMA_SOAP_SETTINGS)
        conn.execute(SCHEMA_RECORDING_CYCLES)
        conn.execute(SCHEMA_INDEX_RECORDING_CYCLES_ACTIVE)
        conn.execute(SCHEMA_CYCLE_EVENTS)
        conn.execute(SCHEMA_CYCLE_CHUNKS)
        conn.execute(SCHEMA_CYCLE_CONFIRMATIONS)
        conn.execute(SCHEMA_CLIENT_PRESENCE)
        conn.execute(SCHEMA_CLINIC_ASSIST_PRE_INTAKES)
        conn.execute(SCHEMA_INDEX_CA_PRE_INTAKES_DATE_STATUS)
        conn.execute(SCHEMA_INDEX_CA_PRE_INTAKES_CHART_IDENTITY)
        conn.execute(SCHEMA_CLINIC_ASSIST_SCORES)
        conn.execute(SCHEMA_INDEX_CA_SCORES_TIER_SCORE)
        conn.execute(SCHEMA_CLINIC_ASSIST_SELFPAY_LEADS)
        conn.execute(SCHEMA_INDEX_CA_LEADS_STATUS)
        conn.execute(SCHEMA_CLINIC_ASSIST_SELFPAY_OUTCOMES)
        conn.execute(SCHEMA_INDEX_CA_OUTCOMES_PATIENT_OCCURRED)
        conn.execute(SCHEMA_INDEX_CA_OUTCOMES_LEAD)
        conn.execute(SCHEMA_CLINIC_ASSIST_LEARNING_EVENTS)
        conn.execute(SCHEMA_INDEX_CA_LEARNING_EVENTS_DOMAIN_CTX)
        conn.execute(SCHEMA_INDEX_CA_LEARNING_EVENTS_TIME)
        conn.execute(SCHEMA_CLINIC_ASSIST_MODEL_REGISTRY)
        conn.execute(SCHEMA_INDEX_CA_MODEL_REGISTRY_ACTIVE)
        conn.execute(SCHEMA_INDEX_CA_MODEL_REGISTRY_ONE_ACTIVE)
        conn.execute(SCHEMA_CLINIC_ASSIST_TRAINING_JOBS)
        conn.execute(SCHEMA_INDEX_CA_TRAINING_JOBS_CLINIC_STATUS)
        conn.execute(SCHEMA_CLINIC_ASSIST_FEATURE_RECIPES)
        conn.execute(SCHEMA_INDEX_CA_RECIPES_CLINIC_ACTIVE)
        conn.execute(SCHEMA_CLINIC_ASSIST_TRIAL_HISTORY)
        conn.execute(SCHEMA_INDEX_CA_TRIAL_HISTORY_LOOKUP)
        conn.execute(SCHEMA_CLINIC_ASSIST_CONSULTS)
        conn.execute(SCHEMA_INDEX_CA_CONSULTS_INTAKE_DATE)
        conn.execute(SCHEMA_INDEX_CA_CONSULTS_STATE_JOB)
        conn.execute(SCHEMA_CLINIC_ASSIST_SELFPAY_ANALYSES)
        conn.execute(SCHEMA_INDEX_CA_SELFPAY_ANALYSES_INTAKE_CREATED)
        conn.execute(SCHEMA_INDEX_CA_SELFPAY_ANALYSES_CONSULT)
        conn.execute(SCHEMA_CLINIC_ASSIST_SYNC_OUTBOX)
        conn.execute(SCHEMA_INDEX_CA_SYNC_OUTBOX_STATE_LOCKED)
        conn.execute(SCHEMA_INDEX_CA_SYNC_OUTBOX_LEAD)
        conn.execute(SCHEMA_CLINIC_ASSIST_SELFPAY_CATALOG)
        conn.execute(SCHEMA_INDEX_CA_SELFPAY_CATALOG_ACTIVE_CAT)
        conn.execute(SCHEMA_CLINIC_ASSIST_RATIONALITY_AUDITS)
        conn.execute(SCHEMA_INDEX_CA_RATIONALITY_PATIENT_DATE)
        conn.execute(SCHEMA_INDEX_CA_RATIONALITY_CONSULT)
        conn.execute(SCHEMA_CLINIC_ASSIST_HANDOFFS)
        conn.execute(SCHEMA_INDEX_CA_HANDOFFS_PATIENT_DATE)
        conn.execute(SCHEMA_INDEX_CA_HANDOFFS_CONSULT)
        conn.execute(SCHEMA_CLINIC_ASSIST_GUIDELINE_VERSIONS)
        conn.execute(SCHEMA_INDEX_CA_GUIDELINE_VERSIONS_STATUS)
        conn.execute(SCHEMA_CLINIC_ASSIST_CATALOG_SYNC_RUNS)
        conn.execute(SCHEMA_INDEX_CA_CATALOG_SYNC_RUNS_STARTED)

        # 冪等加欄：Phase 31 his_job_id, his_machine_id
        cursor = conn.cursor()
        cursor.execute("PRAGMA table_info(soap_drafts)")
        existing_cols = {row[1] for row in cursor.fetchall()}
        if "his_job_id" not in existing_cols:
            conn.execute("ALTER TABLE soap_drafts ADD COLUMN his_job_id TEXT")
        if "his_machine_id" not in existing_cols:
            conn.execute("ALTER TABLE soap_drafts ADD COLUMN his_machine_id TEXT")

        # 冪等加欄：Phase 39 trigger_mode, preroll_sec, vad_listening
        cursor.execute("PRAGMA table_info(recording_cycles)")
        cycle_cols = {row[1] for row in cursor.fetchall()}
        if "trigger_mode" not in cycle_cols:
            conn.execute("ALTER TABLE recording_cycles ADD COLUMN trigger_mode TEXT NOT NULL DEFAULT 'manual'")
        if "preroll_sec" not in cycle_cols:
            conn.execute("ALTER TABLE recording_cycles ADD COLUMN preroll_sec REAL NOT NULL DEFAULT 0.0")

        cursor.execute("PRAGMA table_info(client_presence)")
        presence_cols = {row[1] for row in cursor.fetchall()}
        if "vad_listening" not in presence_cols:
            conn.execute("ALTER TABLE client_presence ADD COLUMN vad_listening INTEGER NOT NULL DEFAULT 0")

        # 冪等加欄：Phase 3 clinic_assist_selfpay_leads
        cursor.execute("PRAGMA table_info(clinic_assist_selfpay_leads)")
        ca_leads_cols = {row[1] for row in cursor.fetchall()}
        if "cloud_patient_id" not in ca_leads_cols:
            conn.execute("ALTER TABLE clinic_assist_selfpay_leads ADD COLUMN cloud_patient_id TEXT")
        if "cloud_synced_at" not in ca_leads_cols:
            conn.execute("ALTER TABLE clinic_assist_selfpay_leads ADD COLUMN cloud_synced_at TEXT")
        if "latest_analysis_id" not in ca_leads_cols:
            conn.execute("ALTER TABLE clinic_assist_selfpay_leads ADD COLUMN latest_analysis_id TEXT")
        if "crm_chart_no" not in ca_leads_cols:
            conn.execute("ALTER TABLE clinic_assist_selfpay_leads ADD COLUMN crm_chart_no TEXT")
        if "clinic_id" not in ca_leads_cols:
            conn.execute(
                "ALTER TABLE clinic_assist_selfpay_leads ADD COLUMN clinic_id TEXT NOT NULL DEFAULT 'default'"
            )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_ca_leads_clinic_crm_chart ON clinic_assist_selfpay_leads (clinic_id, crm_chart_no)"
        )

        # 冪等遷移：統一 lead_status 預設值為 'new'
        conn.execute(
            "UPDATE clinic_assist_selfpay_leads SET lead_status = 'new' WHERE lead_status = 'candidate'"
        )

        # 冪等加欄：Phase 3.5 clinic_assist_pre_intakes
        cursor.execute("PRAGMA table_info(clinic_assist_pre_intakes)")
        ca_pre_intake_cols = {row[1] for row in cursor.fetchall()}
        if "cloud_purged_at" not in ca_pre_intake_cols:
            conn.execute("ALTER TABLE clinic_assist_pre_intakes ADD COLUMN cloud_purged_at TEXT")

        # 冪等加欄：Phase 3.5 clinic_assist_scores
        cursor.execute("PRAGMA table_info(clinic_assist_scores)")
        ca_scores_cols = {row[1] for row in cursor.fetchall()}
        if "reconciliation_json" not in ca_scores_cols:
            conn.execute(
                "ALTER TABLE clinic_assist_scores ADD COLUMN reconciliation_json TEXT NOT NULL DEFAULT '{}'"
            )

        # 冪等加欄：Phase 3.5 clinic_assist_selfpay_analyses
        cursor.execute("PRAGMA table_info(clinic_assist_selfpay_analyses)")
        ca_analyses_cols = {row[1] for row in cursor.fetchall()}
        if "acceptance_score" not in ca_analyses_cols:
            conn.execute(
                "ALTER TABLE clinic_assist_selfpay_analyses ADD COLUMN acceptance_score INTEGER NOT NULL DEFAULT 0"
            )
        if "acceptance_reasons_json" not in ca_analyses_cols:
            conn.execute(
                "ALTER TABLE clinic_assist_selfpay_analyses ADD COLUMN acceptance_reasons_json TEXT NOT NULL DEFAULT '[]'"
            )
        if "clinical_tier" not in ca_analyses_cols:
            conn.execute(
                "ALTER TABLE clinic_assist_selfpay_analyses ADD COLUMN clinical_tier TEXT NOT NULL DEFAULT 'routine'"
            )

        conn.commit()
    finally:
        conn.close()
