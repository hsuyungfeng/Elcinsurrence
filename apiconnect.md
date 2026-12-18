# Elcinsurrence API 串接與系統整合指南 (`apiconnect.md`)

> **版本**：v5.3（Phase 40–45，2026-12-18）
> **適用對象**：Windows HIS 懸浮小程式（`ElcAgent` / `SoapVoice`）、Doctor Toolbox（`/toolbox` 及階段 B1→B2 整合）、院內整合端點開發者
> **預設位址**：`http://127.0.0.1:5000`（院內區域網路部署為 `http://<clinic-server-lan-ip>:5000`）
> **架構總覽**：[`docs/architecture/ambient_clinical_loop_spec.md`](docs/architecture/ambient_clinical_loop_spec.md)

---

## 1. 網路安全邊界與認證規則（LAN Trust，必讀）

本系統採用 **院內網路信任模型（LAN Trust, Phase 32-A）**，已移除 `X-API-Key`，所有端點統一由 [`src/elc_audit_engine/api/security.py`](src/elc_audit_engine/api/security.py) 與 [`src/elc_audit_engine/lan_trust.py`](src/elc_audit_engine/lan_trust.py) 把關：

| 檢查項目 | 規則與行為 | 失敗狀態碼 |
| :--- | :--- | :--- |
| **來源位址** | 僅放行 `loopback`（`127.0.0.1` / `::1`）與 `ELC_TRUSTED_SUBNETS`（未設定時自動偵測本機 `/24` 子網） | `403` |
| **反向代理禁止** | 禁止帶 `X-Forwarded-For`、`Forwarded`、`X-Real-IP` 標頭（防同機反代繞過 loopback 信任） | `403` |
| **Host 標頭** | 須為合法私有 IP、`localhost` 或 `*.local`（防 DNS rebinding） | `400` |
| **跨站防護（CSRF / 讀取）** | 拒絕跨站寫入與 `Sec-Fetch-Site: cross-site` GET 讀取；瀏覽器端必須**同源呼叫** | `403` |
| **安全標頭與 CSP** | 嚴格 `default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'` | — |
| **Zero-PHI 審計日誌（Phase 44）** | 審計日誌（`data/audit/access.log`）、警告日誌與 Gunicorn `logs/access.log` 自動以 keyed HMAC-SHA256 12 碼（`redacted:<12hex>`）脫敏台灣身分證與居留證號；金鑰位於 `~/.config/elc-audit-engine/audit-redaction.key`（`0o600`，或環境變數 `ELC_AUDIT_REDACTION_SECRET`） | — |

> **桌面／非瀏覽器客戶端（如 Windows `ElcAgent`）注意**：請勿附加 `Sec-Fetch-Site: cross-site` 或 `X-Forwarded-For` 標頭。

---

## 2. Track 4→5 無感看診閉環統一核心 API（Phase 41–43）

模式 A（傳統 HIS 懸浮小程式）與模式 B（Doctor Toolbox 階段 B1 自費先行 → B2 健保＋自費並行）**100% 共用以下 5 支核心端點**。

### 2.1 即時狀態串流（Zero-PHI SSE）
- **端點**：`GET /api/live/events`
- **Query 參數**：
  - `machine_id`（選填）：過濾指定工作站事件；省略時接收全院事件。
  - `mode`（選填）：`his_overlay`（預設）或 `doctor_toolbox`。
  - `once=1`（選填）：僅接收一次 `connected` 事件即結束（健康探測與測試用）。
- **回應標頭**：`Content-Type: text/event-stream; charset=utf-8`、`Cache-Control: no-cache`、`X-Accel-Buffering: no`。
- **連線保護**：
  - 預設最多 `ELC_MAX_SSE_SUBSCRIBERS=4` 個並行訂閱，超限回傳 `503`（`{"code": "SSE_BUSY"}` 附 `Retry-After: 5`）。
  - 每 15 秒送 `: keepalive`，單次連線最長 240 秒送 `event: reconnect`（`retry: 3000`）通知優雅重連。
  - **客戶端 read timeout 必須 ≥ 35 秒**（大於 2 倍 keepalive 週期），瀏覽器端請於 `beforeunload` 主動呼叫 `eventSource.close()`。
- **事件類型與 Zero-PHI 白名單欄位**（嚴禁出現病患姓名、身分證字號、SOAP 內文）：
  - `connected`、`cycle_recording`、`patient_changed`、`soap_ready`、`brain_ready`、`his_writeback_queued`、`toolbox_committed`、`reconnect`
  - 允許欄位：`event_type`, `ts`, `cycle_id`, `draft_id`, `machine_id`, `room_id`, `state`, `brain_status`, `audit_light`, `handoff_ready`, `selfpay_count`, `job_id`, `writeback_status`, `toolbox_stage`, `record_scope`, `archive_version`, `archive_state`, `visit_date`。

### 2.2 近期看診循環輕量列表（Zero-PHI）
- **端點**：`GET /api/live/encounters?limit=20`（`limit` 夾緊 `1..50`）
- **用途**：供 `/toolbox` 左側即時佇列使用，僅回傳 14 個安全摘要欄位（`cycle_id`, `state`, `machine_id`, `room_id`, `draft_id`, `created_at`, `updated_at`, `brain_status`, `audit_light`, `handoff_ready`, `selfpay_count`, `toolbox_committed`, `toolbox_record_scope`, `toolbox_stage`），**絕不含 `patient_key` 或 SOAP 內文**。

### 2.3 單一彙整決策包（Encounter Decision Bundle）
- **端點**：`GET /api/live/encounter/<cycle_id>/decision-bundle`
- **用途**：前端收到 `brain_ready` 或點選特定循環後，拉取完整 SOAP、照護計畫終檢、跨次交班本與自費互補建議。
- **關鍵欄位（對齊真實 `ClinicAssist` 結構）**：
  - 頂層：`cycle_id`, `draft_id`, `content_hash`（醫師確認寫回 HIS 必帶）, `brain_status`（`ready` | `degraded` | `pending`）, `error_code`, `patient_key`, `visit_date`, `extracted_care_plan`
  - `soap`：`{ s, o, a, p }`
  - `rationality`：`{ audit_id, overall_light: "GREEN"|"YELLOW"|"RED", rule_findings, llm_findings }`
  - `handoff`：`{ handoff_id, today_procedures, future_plan, plan_rationality, next_visit_checklist, red_flag_warnings }`
  - `selfpay`：`{ catalog_recommendations, literature_recommendations }`

### 2.4 統一看診動作派發（Action API）
- **端點**：`POST /api/live/encounter/<cycle_id>/action`
- **完整 Action Payload 契約表**：

| `action` | 必填欄位 | 選填欄位 | 狀態碼與安全規則 |
| :--- | :--- | :--- | :--- |
| `write_his_soap` | `reviewer_id`, `presented_content_hash` | `soap`, `include_handoff` (`bool`) | 嚴禁空值或 `reviewer_id="system_reviewer"`（`400`）；`presented_content_hash` 不符回 `409`；內部一律走 `cycles/archive.py:confirm_cycle`，成功推播 `his_writeback_queued`；`include_handoff=true` 自動格式化結構化交班摘要附於 `P` 段 |
| `commit_toolbox_record` | （無，`record_scope` 預設 `"selfpay"`） | `record_scope` (`"selfpay"`\|`"nhi"`\|`"parallel"`), `actor`, `crm_chart_no`, `selected_selfpay_items`, `include_handoff` | **階段守門**：B1 模式（`nhi_enabled=false`）拒絕 `"nhi"` / `"parallel"`（`400`）；B2 模式放行並行封存；成功原子寫入 `extras_json` 並推播 `toolbox_committed` SSE |
| `audit_decision` | `audit_id`, `decision` (`"accepted"`\|`"overridden"`) | `override_reason`, `clinic_id` | 呼叫 `record_rationality_decision`；找不到 `audit_id` 回 `404` |
| `handoff_accept` | `handoff_id` | `patient_key`, `accepted` (`true`), `clinic_id` | 呼叫 `record_handoff_acceptance` |
| `handoff_crm_preschedule` | `handoff_id`, `crm_chart_no` | `patient_key`, `lead_id`, `suggested_date`, `dry_run` (`true`), `clinic_id` | **Fail-Closed**：缺 `crm_chart_no` 回 `400`；重複派送衝突回 `409`（`OutboxConflictError`） |
| `selfpay_feedback` | `item_key` | `source_ref_id`（預設 `cycle_id`）, `patient_key`（否則自 bundle 取得，缺回 `400`）, `accepted` (`true`), `clinic_id` | 嚴禁以 `source_ref_id` 替代 `patient_key`；呼叫 `record_selfpay_clinical_feedback` |
| `rerun_brain` | （無） | `soap`, `icd10_codes`, `patient_key`, `visit_date`, `deployment_mode`, `actor` | 重跑 Track 5 三引擎並更新 `extras_json` 與推播 `brain_ready` SSE |

### 2.5 Doctor Toolbox 模式 B 功能旗標（階段 B1 ↔ B2）
- **`GET /api/toolbox/profile`**：回傳目前階段與能力旗標（Zero-PHI）：
  ```json
  {
    "status": "ok",
    "profile": {
      "stage": "toolbox_b1",
      "nhi_enabled": false,
      "selfpay_enabled": true,
      "his_overlay_required": false,
      "allowed_record_scopes": ["selfpay"],
      "enabled_modules": ["soap_summary", "handoff_crm", "selfpay_companion"]
    }
  }
  ```
- **`PUT /api/toolbox/profile`**：切換階段，Body 可傳 `{"stage": "toolbox_b1" | "toolbox_b2" | "his_overlay"}` 或 `{"nhi_enabled": true | false}`。原子寫入 `config/facility.json`（保留既有 `code`/`name`/`rooms`，壞 JSON 拒絕覆寫）。
- **環境變數覆寫**：`ELC_TOOLBOX_STAGE`、`ELC_TOOLBOX_NHI_ENABLED`。
- **同源前端頁**：`GET /toolbox`（亦掛載於主頁 `/` 右上「⋯ 更多」選單）。

---

## 3. 臨床決策大腦直接端點（Phase 10 / Tab 5，7 支）

主工作台 `/` 的 **Tab 5（`🧠 5. 臨床決策大腦`）** 直接對接以下 7 支精簡端點（舊 `/clinic-assist` 獨立頁與 Phase 1–9 路由已於 Phase 40 移除）：

| Method | Endpoint | 用途 |
| :--- | :--- | :--- |
| `POST` | `/api/clinic-assist/rationality/audit` | 處方／照護計畫合理性終檢 |
| `POST` | `/api/clinic-assist/rationality/<audit_id>/decision` | 記錄醫師採納修正／維持原處方決定 |
| `POST` | `/api/clinic-assist/handoffs/generate` | 生成跨次交班本 |
| `GET` | `/api/clinic-assist/handoffs/patient/<patient_key>` | 查詢病患歷次交班本時間軸 |
| `POST` | `/api/clinic-assist/handoffs/<handoff_id>/dispatch` | 交班本採納、HIS 備忘回寫或 CRM Outbox 派送 |
| `POST` | `/api/clinic-assist/selfpay/companion` | 產出臨床自費互補建議（白名單主力＋文獻補充 ≤ 2） |
| `POST` | `/api/clinic-assist/selfpay/companion/feedback` | 記錄自費建議採納／略過回饋 |

---

## 3.5 病患臨床分析自動歸檔與 Doctor Toolbox 雲端推送 API（Phase 45）

當 `SoapVoice`（`POST /api/cycles` 可選帶 `patient_key` / `crm_chart_no`，`cycles/pipeline.py` 自動解析）完成錄音與 Track 5 三項分析後，系統自動於 Local Server 落地 `JSON + MD` 雙檔（保留 `v1, v2...` 原始版本並即時合併為每人每日最多 1 份正式檔），並於夜間 `01:30`（`deploy/elc-archive-consolidate.timer`）以本地小模型進行全日全人歸納（失敗自動降級純規則）。

| Method | Endpoint | 用途 |
| :--- | :--- | :--- |
| `POST` | `/api/patient-archives/save` | 寫入單次版本（`v1, v2...`）JSON+MD 並更新當日正式檔，同時觸發背景 Doctor Toolbox 雲端推送 |
| `GET` | `/api/patient-archives/<patient_key>` | 查詢病患跨次歸檔時間軸（`index.json`） |
| `GET` | `/api/patient-archives/<patient_key>/<visit_date>?format=json\|md` | 讀取病患當日唯一正式歸檔（預設 `json`，可切換 `md`） |
| `GET` | `/api/patient-archives/<patient_key>/<visit_date>/versions` | 查詢病患當日所有原始版本（跨醫師／重跑追溯） |
| `GET` | `/api/patient-archives/stats` | 跨病患／跨區間統計（燈號分布、覆寫數、自費建議與採納數，支援 `date_from` / `date_to` / `patient_key`） |
| `POST` | `/api/patient-archives/consolidate` | 手動或排程觸發指定日期多版本整併（`{"visit_date":"YYYY-MM-DD","use_llm":true}`） |
| `POST` | `/api/patient-archives/push-toolbox` | 補送本機 `_toolbox_outbox.jsonl` 暫存佇列至 Doctor Toolbox 雲端／API |

- **Doctor Toolbox 雲端自動推送設定**（`~/.config/elc-audit-engine/env`）：
  - `ELC_DOCTOR_TOOLBOX_ARCHIVE_URL`：目標接收端點（設定後自動非同步 POST 結構化 JSON，未設定時僅存地端並開放上述 GET API 拉取）。
  - `ELC_DOCTOR_TOOLBOX_API_KEY`：選填 Bearer Token；`ELC_DOCTOR_TOOLBOX_PUSH_TIMEOUT_SEC`（預設 `10`）。
  - 雲端離線或逾時時自動寫入 `data/patient_archives/_toolbox_outbox.jsonl` 去重暫存，夜間整併或呼叫 `/push-toolbox` 時自動補送。

---

## 4. Windows HIS 懸浮小程式與夜間加密災備對接（Phase 42）

### 4.1 Windows 端（`deploy/windows_agent/`）
- **SSE 客戶端**：[`traffic_bar/live_sse_client.py`](deploy/windows_agent/traffic_bar/live_sse_client.py) 訂閱 `/api/live/events?machine_id=<id>&mode=his_overlay`（`read_timeout=35.0s`、503 `Retry-After`、斷線指數退避 3s→60s）。
- **Tkinter 執行緒安全與被動自動彈窗／關閉（Phase 42 / 45）**：SSE 背景執行緒僅呼叫 `controller.enqueue_live_event()`，由 Tkinter 主執行緒 `_on_tick` 呼叫 `controller.drain_live_events()` 派發；Local Server 完成分析並歸檔（`brain_ready` 帶 `archive_version`）後自動彈出 [`decision_overlay.py`](deploy/windows_agent/traffic_bar/decision_overlay.py) 純預覽視窗讓醫師檢視（所有寫入皆留在 Local Server），換病人（`cycle_recording` / `patient_changed` / 按紅燈開新循環）時自動關閉前一位病患視窗。
- **一鍵回寫 HIS**：呼叫 `controller.submit_his_writeback(...)` → `POST /api/live/encounter/<cycle_id>/action` (`action="write_his_soap"`) → 寫入 `BridgeQueue` (`HIS_PUSH`) 由背景 `WindowsAgent` 執行 UIA 3-Tier 回寫。

### 4.2 夜間端對端加密雲端備份 CLI（`src/elc_audit_engine/encrypted_backup.py`）
- 每日離峰透過 `deploy/elc-backup.timer`（02:30）呼叫 `deploy/backup.sh`，於本機完成 Encrypt-then-MAC（OpenSSL AES-256-CBC PBKDF2-SHA256 600k ＋ Python HMAC-SHA256）後才上傳雲端：
  ```bash
  # 1. 產生診所專屬 0600 金鑰檔（請另行離線妥善保管）
  uv run python -m elc_audit_engine.encrypted_backup keygen --key-file ~/.config/elc-audit-engine/backup.key

  # 2. 執行加密備份與上傳（支援 local://、rclone://、cmd://）
  ELC_BACKUP_KEY_FILE=~/.config/elc-audit-engine/backup.key \
  ELC_CLOUD_BACKUP_TARGET=rclone://clinic-remote:elc-backups \
  uv run python -m elc_audit_engine.encrypted_backup backup

  # 3. 驗證完整性（Fail-Closed：先驗 HMAC 與 SHA-256 才解密）
  uv run python -m elc_audit_engine.encrypted_backup verify \
    --archive <path.tar.gz.enc> --key-file ~/.config/elc-audit-engine/backup.key

  # 4. 災難還原至目標目錄（防 Path Traversal + Python 3.12 filter="data"）
  uv run python -m elc_audit_engine.encrypted_backup restore \
    --archive <path.tar.gz.enc> --key-file ~/.config/elc-audit-engine/backup.key --target-dir /tmp/restore-check
  ```

---

## 5. 快速串接驗證範例

```bash
# 健康檢查
curl -sS http://127.0.0.1:5000/api/health

# 測試 Zero-PHI SSE 單次連線
curl -sS "http://127.0.0.1:5000/api/live/events?mode=doctor_toolbox&once=1"

# 查詢 Doctor Toolbox 階段設定（預設 toolbox_b1）
curl -sS http://127.0.0.1:5000/api/toolbox/profile

# 切換至階段 B2（健保＋自費並行）
curl -sS -X PUT http://127.0.0.1:5000/api/toolbox/profile \
  -H "Content-Type: application/json" \
  -d '{"stage":"toolbox_b2"}'

# 查詢近期看診循環摘要（Zero-PHI）
curl -sS "http://127.0.0.1:5000/api/live/encounters?limit=10"
```
