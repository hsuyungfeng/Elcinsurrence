# Phase 41 Plan — Track 4→5 背景自動串接、Encounter Decision Bundle 與統一 SSE/Live API

> **建立日期**：2026-12-16
> **狀態**：**PlanChecker (`w8:p3`) 審查 PASS**，待使用者確認後派工 Executor (`w8:p4`) 實作
> **對應架構規格**：`docs/architecture/ambient_clinical_loop_spec.md`

---

## 1. 目標與範圍

打通「診間錄音結束 → Track 4 產出 SOAP → **自動觸發一次 Track 5（照護計畫安全終檢／跨次交班本／臨床自費互補）** → 打包為單一 `Encounter Decision Bundle` → 透過 **SSE + 統一 REST API** 即時推播給 Windows HIS 懸浮小程式（模式 A）與 Doctor Toolbox（模式 B）」。

### 核心設計原則與硬性不變量
1. **Plan 段聚焦日後照護計畫**：從 Track 4 SOAP 的 `P (Plan)` 段自動抽取照護／追蹤計畫條目，搭配 `icd10` 餵給 Track 5 作為安全提醒與交班依據，不替醫師開立藥物或醫囑。
2. **`patient_key` 與 `visit_date` 來源與缺席語意（絕不偽造病患鍵）**：
   - `recording_cycles` 表本身無獨立 `patient_key`／`visit_date` 欄位，且自動管線 `draft_payload` 產出之 `case_auto_*` 僅為系統佔位 ID，**嚴禁當作真實病患鍵**。
   - 來源優先序：`patient_key` 依序取自 (a) 顯式傳入參數（如 `rerun_brain` 或前端綁定）、(b) `recording_cycles.extras_json["patient_key"]`。`visit_date` 依序取自 (a) 顯式傳入、(b) `extras_json["visit_date"]`、(c) `recording_cycles.created_at` 轉換為台北日期（`YYYY-MM-DD`）。
   - **缺失降級規則**：若 `patient_key` 缺失（或為 `case_auto_*`），仍執行純規則 `extract_care_plan_from_plan(soap["p"])`，但**不呼叫 Track 5 三引擎**，明確寫入 `brain_status: "degraded"`、`error_code: "PATIENT_KEY_MISSING"`，待前端綁定病患後透過 `POST /api/live/encounter/<cycle_id>/action`（`action="rerun_brain"` 帶入 `patient_key`）補跑。
3. **單次自動觸發 + 故障隔離（系統故障 ≠ 業務結論）**：
   - `cycles/pipeline.py` 於 `submit_cycle_draft()` 成功後，先廣播 `soap_ready`，再自動執行一次 `run_cycle_decision_brain()` 並廣播 `brain_ready`。
   - 若 Track 5 任一子引擎失敗、或執行期 `ClinicAssist` 兄弟 repo 無法匯入（`ImportError`），**不得 `raise` 中斷管線**；僅於 Bundle 標記 `brain_status: "degraded"` 與純系統錯誤碼（如 `CLINIC_ASSIST_UNAVAILABLE`、`BRAIN_ENGINE_ERROR`），絕不偽造 `GREEN` 結論，亦絕不影響 Track 4 已完成之 SOAP 草稿。
4. **Zero-PHI SSE 事件流**：SSE 僅傳遞狀態與非敏感識別碼（白名單：`event_type`, `ts`, `cycle_id`, `draft_id`, `machine_id`, `room_id`, `state`, `brain_status`, `audit_light`, `handoff_ready`, `selfpay_count`, `job_id`, `writeback_status`），**嚴禁夾帶病患姓名、身分證、逐字稿或 SOAP 內文**。
5. **零 DB Migration + `extras_json` 原子 Read-Modify-Write**：
   - `cycles/drafts.py:222` 係以整包覆寫 `recording_cycles.extras_json`。為避免互相洗掉（如洗掉 `summary_zh`、`asr_model`、`suggestions` 或既有的 `decision_bundle`），新增原子 `merge_cycle_extras(store, cycle_id, patch)`（`BEGIN IMMEDIATE` 交易內讀→合併→寫），所有 `decision_bundle` 寫入、病患綁定與 `rerun_brain` 一律走此函式。不刪除任何音檔（D-31-29）。
6. **Gunicorn SSE 執行緒安全與 `lan_trust.py` 跨站防線**：
   - `deploy/gunicorn.conf.py` 為 `workers=1`、`gthread`、`threads=8`、`timeout=300`。設定 `ELC_MAX_SSE_SUBSCRIBERS`（預設 `4`），超額回 `503` 附 `Retry-After: 5`。
   - SSE generator **必須以 `try ... finally: unsubscribe()` 包裹**確保斷線（`GeneratorExit`）立即釋放執行緒，且單次連線最長 **240 秒**（低於 Gunicorn `timeout=300`）主動優雅結束並附 `retry: 3000` 供客戶端無縫重連。
   - **安全邊界（不放寬 `lan_trust.py`）**：`src/elc_audit_engine/lan_trust.py` 的 `is_cross_site_read`（由 `api/security.py` 呼叫）會以 `403` 拒絕 `GET` 的 `Sec-Fetch-Site: cross-site`。模式 A（Windows 原生懸浮小程式）於院內 LAN 不帶跨站瀏覽器標頭可直接連線；模式 B（Doctor Toolbox 網頁）須透過**同源反向代理（Reverse Proxy）或 Doctor Toolbox BFF 代理**連線至 `/api/live/*`，絕不削弱既有跨站防禦。

---

## 2. 檔案影響清單

### A. 新增核心模組
| 檔案 | 職責與精確介面 |
| :--- | :--- |
| `src/elc_audit_engine/live_events.py` | 行程內執行緒安全 SSE Event Bus：<br>• `LiveEventBus`（單例 `get_live_event_bus()`）管理訂閱者 `queue.Queue(maxsize=64)` 與 `max_subscribers`（預設 `4`，滿載拋 `TooManySubscribersError` → HTTP 503）。<br>• `publish(event_type, payload, *, machine_id=None)`：**強制白名單欄位過濾**（丟棄任何非白名單欄位以保證 Zero-PHI）。<br>• `subscribe(machine_id=None)`：context manager，保證退出／例外／`GeneratorExit` 時釋放名額。<br>• `reset()`：供單元測試隔離。 |
| `src/elc_audit_engine/cycles/decision_bundle.py` | Track 4→5 自動串接與 Bundle 組裝／持久化：<br>• `extract_care_plan_from_plan(plan_text: str) -> list[str]`：由 SOAP `P` 段拆解日後照護與追蹤重點。<br>• `merge_cycle_extras(store, cycle_id, patch: dict) -> dict`：`BEGIN IMMEDIATE` 原子 read-modify-write 更新 `recording_cycles.extras_json`。<br>• `is_auto_brain_enabled(*, app_config=None) -> bool`：比照 `is_auto_pipeline_enabled()`（生產預設 `True`、`TESTING=True` 預設 `False`）。<br>• `run_cycle_decision_brain(store, cycle_id, *, soap, icd10_codes, patient_key=None, visit_date=None, deployment_mode="his_overlay", actor=..., engine_runner=None) -> dict`：<br>  - 檢核 `patient_key`（缺失或 `case_auto_*` → `brain_status="degraded"`, `error_code="PATIENT_KEY_MISSING"`）。<br>  - 以 `sqlite3.connect(str(store.db_path), timeout=3.0)`（`row_factory = sqlite3.Row`）開啟連線並於 `finally` 關閉。<br>  - 動態匯入並依序呼叫真實 `ClinicAssist` 介面：`build_clinical_snapshot(conn=conn, patient_key=..., visit_date=..., diagnoses=icd10_codes, soap=soap)` → `audit_prescription_rationality(conn=conn, snapshot=snapshot, clinic_id=clinic_id)` → `generate_handoff_sheet(conn=conn, snapshot=snapshot, clinic_id=clinic_id)` → `recommend_clinical_selfpay_companion(conn=conn, clinic_id=clinic_id, rationality_result=..., handoff_sheet=...)`。<br>  - 透過 `merge_cycle_extras()` 原子寫入 `extras_json["decision_bundle"]`（及已綁定之 `patient_key`／`visit_date`），並透過 `get_live_event_bus().publish("brain_ready", ...)` 推播。<br>  - 支援注入 `engine_runner` 便於無兄弟 repo 環境測試。<br>• `load_cycle_decision_bundle(store, cycle_id) -> dict | None`：讀取已儲存之 Bundle；若僅有草稿尚無 Bundle，回傳現有 SOAP 與 `brain_status: "pending"`。 |
| `src/elc_audit_engine/api/routes/live_encounter.py` | 新增 Blueprint `live_encounter`（3 支統一 API）：<br>1. `GET /api/live/events`：SSE (`text/event-stream`, `Cache-Control: no-cache`, `X-Accel-Buffering: no`)；支援 `?machine_id=`、`?mode=his_overlay|doctor_toolbox`、`?once=1`（送一筆 `connected` 事件即結束，便於測試）；每 15s 送 `: keepalive\n\n`；單次最長 240s 優雅結束附 `retry: 3000`；`try/finally` 保證斷線釋放訂閱。<br>2. `GET /api/live/encounter/<cycle_id>/decision-bundle`：回傳統一 `Encounter Decision Bundle` JSON（不存在回 `404`）。<br>3. `POST /api/live/encounter/<cycle_id>/action`：統一動作派發：<br>   • `write_his_soap`：**嚴格經由錄音循環合法確認路徑 `cycles/archive.py` 的 `confirm_cycle(store, *, cycle_id, content_hash, soap, reviewer_id)`**（等同 `POST /api/cycles/<id>/confirm`，由其核對 `content_hash` 後於內部呼叫 `approve_and_enqueue`；不可直接對循環草稿呼叫 `soap_review` 編修／核准以免觸發 409）。呼叫端須顯式帶入已認證醫師身分之 `reviewer_id`（**嚴禁沿用 `confirm_cycle` 預設的 `system_reviewer`**，缺漏或為 `system_reviewer` 一律回 `400`）與前端呈現給醫師檢視之 `presented_content_hash`（若含微調或勾選 `include_handoff`，須直接透過 `confirm_cycle` 的 `soap` 參數傳入，不得另外改寫草稿，確保 `content_hash` 與醫師所見一致，不符時回 `409`），完成後發布 `his_writeback_queued` SSE 事件。<br>   • `commit_toolbox_record`：透過 `merge_cycle_extras` 標記並持久化 Doctor Toolbox 採納狀態（模式 B 鉤子，零強依賴）。<br>   • `audit_decision`：開啟 `sqlite3.Connection` 呼叫 `record_rationality_decision(conn, audit_id, decision, ...)` (`accepted` / `overridden`)。<br>   • `handoff_accept` / `handoff_crm_preschedule`：呼叫既有交班 dispatch（CRM 嚴守 `crm_chart_no` Fail-Closed，缺碼回 `400`）。<br>   • `selfpay_feedback`：呼叫 `record_selfpay_clinical_feedback(...)`。<br>   • `rerun_brain`：接受可選 `patient_key`、`visit_date`、`soap`、`icd10_codes`，經 `merge_cycle_extras` 更新並重跑 `run_cycle_decision_brain()`。 |

### B. 修改既有模組
| 檔案 | 變更內容 |
| :--- | :--- |
| `src/elc_audit_engine/cycles/pipeline.py` | 在 `submit_cycle_draft()` 成功後（約 line 404）：<br>1. 發布 `get_live_event_bus().publish("soap_ready", ...)`（僅含非 PHI 識別碼）。<br>2. 若 `is_auto_brain_enabled()` 為真，呼叫 `run_cycle_decision_brain(...)`（包於 `try/except`，任何例外僅記錄系統錯誤碼，絕不影響 `run_cycle_auto_pipeline` 回傳 `"completed"`）。 |
| `src/elc_audit_engine/api/routes/__init__.py` | 匯入並註冊 `live_encounter_bp` 至 `ALL_BLUEPRINTS`。 |

### C. 新增測試
| 檔案 | 測試範圍 |
| :--- | :--- |
| `tests/test_phase41_live_decision_bundle.py` | **獨立於 `ClinicAssist` 兄弟 repo（以 mock 覆蓋，任何環境皆可執行不 skip）**：<br>1. **Zero-PHI SSE 測試**：驗證白名單剝除 `patient_name`/`id_card`/`soap`/`transcript`、`machine_id` 過濾、滿載回 `503`、斷線 `finally` 正確釋放名額、`GET /api/live/events?once=1` 回 `text/event-stream`。<br>2. **Track 4→5 自動串接與缺失降級**：驗證 `patient_key` 缺失（含 `case_auto_*`）回 `brain_status == "degraded"` + `PATIENT_KEY_MISSING` 且保留 `extracted_care_plan`；驗證綁定 `patient_key` 後自動／`rerun_brain` 成功寫入 Bundle 並發布 `soap_ready` → `brain_ready`。<br>3. **故障隔離測試**：模擬 `ImportError` 與三引擎拋例外，驗證 SOAP 草稿完好、`brain_status == "degraded"` 不偽造 `GREEN`。<br>4. **`extras_json` 原子合併測試**：驗證 `merge_cycle_extras` 不洗掉既有 `summary_zh`/`asr_model`/`suggestions`。<br>5. **統一 Action 測試**：驗證 `write_his_soap` 經由 `cycles/archive.py` 的 `confirm_cycle` 合法核准入列（含顯式 `reviewer_id` 檢核、拒絕 `system_reviewer` 回 `400`、`content_hash` 不符回 `409` 衝突測試）、`handoff_crm_preschedule` 缺 `crm_chart_no` 回 `400`、`commit_toolbox_record`、以及不存在 `cycle_id` 回 `404`。 |
| `tests/test_clinic_assist_phase41_integration.py` | **真實 `ClinicAssist` 整合測試（以 `test_clinic_assist_` 開頭，自動受 `conftest.py` 兄弟 repo 缺席略過保護）**：以真實 `build_clinical_snapshot` + `audit_prescription_rationality` + `generate_handoff_sheet` + `recommend_clinical_selfpay_companion` 端到端驗證 `run_cycle_decision_brain` 與 `GET /api/live/encounter/<cycle_id>/decision-bundle`。 |

---

## 3. 實作步驟（待複審 PASS 且使用者確認後交由 Herdr Executor 執行）

1. 建立 `src/elc_audit_engine/live_events.py`。
2. 建立 `src/elc_audit_engine/cycles/decision_bundle.py`（含 `merge_cycle_extras`、`extract_care_plan_from_plan`、`run_cycle_decision_brain`、`load_cycle_decision_bundle`）。
3. 更新 `src/elc_audit_engine/cycles/pipeline.py` 掛載 `soap_ready` 與 `run_cycle_decision_brain()`。
4. 建立 `src/elc_audit_engine/api/routes/live_encounter.py`（`write_his_soap` 走 `cycles/archive.py` `confirm_cycle`）並於 `api/routes/__init__.py` 註冊。
5. 撰寫 `tests/test_phase41_live_decision_bundle.py` 與 `tests/test_clinic_assist_phase41_integration.py`，跑完 `pytest` 與 `ruff check .`。

---

## 4. 驗收標準（供 Herdr Tester 驗證）

- [ ] `ELC_ALLOW_NO_AUTH_FOR_TESTS=1 uv run pytest -q tests doc/tests` 全數通過（0 failed）。
- [ ] `uv run ruff check .` 零錯誤、零警告。
- [ ] `systemctl --user restart elc-audit-engine.service` 後：
  - `GET /api/health` 回 `200`。
  - `GET /api/live/events?once=1` 回 `200` 且 `Content-Type: text/event-stream`。
  - `GET /api/live/encounter/nonexistent/decision-bundle` 與 `POST /api/live/encounter/nonexistent/action` 回 `404`。
- [ ] 確認 `data/audit/access.log` 與 SSE 事件流零 PHI 外洩。

---

## 5. Herdr 團隊分工規劃

1. **Planner（`w8:p2`）**：完成 `41-PLAN.md` 撰寫與審查修訂。
2. **PlanChecker（`w8:p3` / Claude Code）**：審查並複審 `41-PLAN.md` 至 **PASS**。
3. **Executor（`w8:p4` / agy）**：待使用者確認定案計畫後逐項實作（不自行 commit）。
4. **Tester（`w8:p5` / hermes）**：獨立執行全套 `pytest`、`ruff check .` 與本機服務端點實測，產出 `QA_REPORT.md`。
5. **Final Check & Commit**：Planner 最終核對 diff 與測試數字，經使用者確認後提交。
