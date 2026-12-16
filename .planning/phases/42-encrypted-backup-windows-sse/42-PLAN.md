# Phase 42 實作計畫：夜間端對端加密雲端備份 ＋ Windows HIS 懸浮小程式串接 SSE

> **版本**：v1.3（2026-12-16，定稿：已修正 `backup_job.py` 本機私有 `0o700` `TemporaryDirectory` 暫存機制）
> **目標儲存庫**：`/home/hsu/Desktop/Elcinsurrence`
> **前置依賴**：Phase 41（Commit `a0cfc7d`：Track 4→5 自動觸發、`/api/live/events` SSE、`/api/live/encounter/<cycle_id>/decision-bundle`、`/api/live/encounter/<cycle_id>/action`）
> **參考架構**：[ambient_clinical_loop_spec.md](../../../docs/architecture/ambient_clinical_loop_spec.md)

---

## 1. 目標與範圍（Scope）

本階段落地「模式 A（傳統 HIS 診所：白天 100% 院內離線運作 ＋ 夜間加密災備 ＋ Windows 懸浮疊加閉環）」的兩大核心能力：

1. **Workstream A｜夜間端對端加密雲端災備（Nightly Encrypted Cloud Backup）**：
   - 在不破壞既有 Phase 32 D4 外接硬碟增量備份（`src/elc_audit_engine/backup_job.py`）的前提下，新增獨立的端對端加密災備與還原模組 `src/elc_audit_engine/encrypted_backup.py`。
   - 支援 SQLite Online Backup API 一致性快照、私有 `0o700` 暫存區（不落共用 `/tmp`）、零外部 Python 套件依賴的 Encrypt-then-MAC 加密（OpenSSL AES-256-CBC PBKDF2-SHA256 600,000 次迭代 ＋ Python HMAC-SHA256 完整性認證）、可插拔雲端傳送器（`local://`、`rclone://`、`cmd://`）、7 天地端滾動留存，以及獨立 `verify` / `restore` / `keygen` CLI（含成員安全驗證 ＋ Python 3.12 `filter="data"`）。
   - 整合至 `deploy/backup.sh`（移除 `exec`、獨立判斷 `ELC_BACKUP_ROOT` 與 `ELC_BACKUP_KEY_FILE`、聚合退出碼）與 `deploy/elc-audit-engine.env.example`。

2. **Workstream B｜Windows HIS 懸浮小程式串接 Phase 41 SSE 與單鍵決策卡**：
   - 為 `deploy/windows_agent/traffic_bar/` 補上純標準庫 Zero-PHI SSE 訂閱客戶端（`live_sse_client.py`，read timeout >= 35s）、`CycleServerClient` 的 Phase 41 API 方法、`BarController` 的執行緒安全事件佇列（`enqueue_live_event` / `drain_live_events` 由 Tk 主執行緒 `_on_tick` 排空）與單鍵 `write_his_soap` 回寫流程，以及純邏輯與 UI 解耦的懸浮決策卡（`decision_overlay.py`，對齊真實 Phase 41 `decision-bundle` 欄位與 Tier 3 分段複製兜底）。
   - 同步修復 Phase 41 `src/elc_audit_engine/api/routes/live_encounter.py` 中 `include_handoff` 讀取真實 ClinicAssist 結構化 `handoff` 欄位（`today_procedures` / `future_plan` / `next_visit_checklist` / `red_flag_warnings`，同時相容既有 `summary` / `note`）。
   - 保留既有 `tick_server()` 心跳搭便車機制作為 SSE 斷線時的自動降級備援，確保零單點故障，且所有新邏輯皆可在無頭 Linux 環境下 100% 透過 `pytest` 驗證。

---

## 2. 安全與架構不變量（Invariants）

1. **Zero PHI 與私有暫存**：
   - 備份狀態檔（`logs/encrypted-backup-status.json`）、加密清單（`.manifest.json`）、SSE 日誌與 Windows 懸浮條日誌**嚴禁出現病患姓名、身分證字號、SOAP 內文或加密金鑰明文**。
   - 加密備份的明文 SQLite 快照與暫存 tar 一律置於私有 `0o700` 目錄（`ELC_ENCRYPTED_BACKUP_TMPDIR` 或 `<output_dir>/.staging`），嚴禁寫入共用 `/tmp`，且於 `finally` 徹底清除。
   - 同步修復既有 `src/elc_audit_engine/backup_job.py:224-233` 將明文 SQLite 快照寫入共用 `/tmp/elc_backup_snaps` 且未清除之既有安全漏洞：改於**本機私有 `0o700` 根目錄**（`ELC_BACKUP_TMPDIR`，未設定時預設為 `status_path.parent / ".backup_staging"`，絕非共用 `/tmp`、亦非 exFAT 外接備份碟）建立目錄（`mode=0o700`），並在其中使用 `with tempfile.TemporaryDirectory(dir=staging_root)` 存放快照，離開 `with` 區塊自動清理，全程不出現任何 `test_backup_no_deletion_or_hardlinks` 禁用字樣（程式碼與註解皆不使用）。
   - 預設僅加密備份資料庫與設定檔（`ELC_ENCRYPTED_BACKUP_INCLUDE_VAULT=0`，排除高容量原始錄音 `data/vault/`，避免頻寬浪費與擴大音檔外流面；診所可依需求設為 `1` 納入）。
2. **Fail-Closed 加密與還原**：
   - 金鑰檔透過 `openssl ... -pass file:<key_file>` 讀取，嚴禁以 CLI 參數傳遞明文密碼；金鑰檔不存在、為空或小於 32 bytes 直接失敗（非 0）。
   - `verify` / `restore` **必須先以 `hmac.compare_digest` 驗證 `ciphertext_hmac_sha256` 與 `ciphertext_sha256`，通過後才呼叫 `openssl enc -d`**；任何 1 byte 竄改立即拒絕解密。
   - `restore` 解壓 tar 前逐筆檢驗成員：拒絕絕對路徑、`..` 穿越、符號連結、硬連結與裝置檔，並使用 `tar.extractall(path=target_dir, filter="data")` 雙重防護。
3. **執行緒安全與醫師主導**：
   - SSE 背景執行緒**絕不**直接呼叫 Tkinter UI 或修改 `BarController` 狀態，一律經 `queue.Queue`（`enqueue_live_event`）排入，由 Tkinter 主執行緒 `_on_tick`（`bar_window.py`）呼叫 `drain_live_events()` 處理。
   - `write_his_soap` 客戶端與伺服器雙重禁止 `reviewer_id` 為空或 `"system_reviewer"`，且必須攜帶醫師畫面所見之頂層 `presented_content_hash`（409 衝突禁止靜默覆寫）。
4. **不破壞既有契約與測試**：
   - `src/elc_audit_engine/backup_job.py` 與 `tests/test_backup_script.py`（含靜態字樣檢查 `test_backup_no_deletion_or_hardlinks`）維持 100% 相容。
   - `deploy/windows_agent/traffic_bar/` 頂層匯入絕不載入 `tkinter`。
   - 絕不弱化 `src/elc_audit_engine/lan_trust.py` 跨站檢查。

---

## 3. 詳細實作設計

### 3.1 Workstream A：夜間端對端加密雲端災備

#### A1. 新增 `src/elc_audit_engine/encrypted_backup.py`
提供程式介面與 CLI（`python -m elc_audit_engine.encrypted_backup <subcommand>`）：

1. **常數與金鑰／MAC 規格**：
   - `FORMAT_VERSION = 1`
   - `CIPHER_NAME = "aes-256-cbc+hmac-sha256"`
   - `PBKDF2_ITERATIONS = 600000`
   - 金鑰檔格式：`generate_key_file(path: Path, force: bool = False)` 產生 32 bytes 隨機熵之 64 字元小寫 hex 字串加單一換行（`secrets.token_hex(32) + "\n"`），以 `0o600` 權限原子寫入；若目標已存在且 `force=False` 拒絕覆寫。
   - 金鑰讀取：`key_bytes = key_file.read_bytes().splitlines()[0].strip()`（與 OpenSSL `-pass file:` 讀取第一行一致），要求 `len(key_bytes) >= 32`。
   - MAC 金鑰衍生：`mac_key = hashlib.sha256(b"elc-backup-mac-v1:" + key_bytes).digest()`。
   - HMAC 計算對象（64 KiB 分塊串流）：
     `b"elc-backup-v1\n" + archive_filename.encode("utf-8") + b"\n" + <ciphertext_bytes>`。

2. **私有暫存區與一致性快照打包（`collect_backup_archive`）**：
   - 於 `staging_parent`（`ELC_ENCRYPTED_BACKUP_TMPDIR` 或 `output_dir / ".staging"`）建立 `0o700` 專屬暫存子目錄，於 `finally` 以 `shutil.rmtree(..., ignore_errors=True)` 徹底清除。
   - 來源收集：
     - `data_dir`（預設 `ELC_DATA_DIR` 或 `data`）：走訪檔案，排除 `-wal`、`-shm`、`-journal`、`.tmp`；當 `include_vault=False`（預設，可由 `ELC_ENCRYPTED_BACKUP_INCLUDE_VAULT=1` 開啟）時排除 `vault/` 子目錄與 `cycles/` 逐循環音訊分段目錄（見 `cycles/store.py:51`，僅存錄音分段檔，不含位於 `data/db/` 之 `cases.sqlite3`）；凡 `.sqlite3`/`.db` 一律使用 `sqlite3.connect(src).backup(dst)` 寫入私有暫存目錄再打包（路徑前綴 `data/<relpath>`）。
     - `config_file`（選填，預設 `<root>/config/facility.json`，若存在則納入 `config/facility.json`）。
   - 打包為確定性排序之 `tar.gz`，計算 `plaintext_sha256` 與 `file_count`。

3. **OpenSSL 加密與解密指令（已驗證相容本機 OpenSSL 4.1.1）**：
   - 加密：
     ```python
     ["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-iter", "600000",
      "-salt", "-md", "sha256", "-in", str(plain_tar), "-out", str(tmp_enc),
      "-pass", f"file:{key_file}"]
     ```
   - 解密（**必先通過 HMAC-SHA256 與 `ciphertext_sha256` 校驗後才執行**）：
     ```python
     ["openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-iter", "600000",
      "-md", "sha256", "-in", str(archive_path), "-out", str(plain_tar),
      "-pass", f"file:{key_file}"]
     ```
   - 兩者皆以 `subprocess.run(..., shell=False, check=True, capture_output=True)` 執行。

4. **清單與原子輸出（`create_encrypted_backup`）**：
   - 產出 `<output_dir>/elc-backup-<stamp>.tar.gz.enc` 與 `<output_dir>/elc-backup-<stamp>.manifest.json`（均 `.tmp` → `os.replace` 原子寫入）。
   - manifest 僅含：`format_version`, `stamp`, `created_at`, `cipher`, `pbkdf2_iterations`, `archive_name`, `plaintext_sha256`, `ciphertext_sha256`, `ciphertext_hmac_sha256`, `ciphertext_size`, `file_count`, `include_vault`（**零 PHI、不列舉含病患識別之檔名**）。

5. **可插拔雲端傳送器（`upload_encrypted_backup`）**：
   - 讀取 `cloud_target`（環境變數 `ELC_CLOUD_BACKUP_TARGET`，空值則回傳 `{"uploaded": False, "reason": "not_configured"}`）：
     - `local://<dir>`：將 `.enc` 與 `.manifest.json` 複製至 `<dir>`（`.tmp` → `os.replace`），並重算目的端 `.enc` SHA-256 確認與來源一致。
     - `rclone://<remote_path>`：檢查 `shutil.which("rclone")`，以 `shell=False` 呼叫 `rclone copyto` 上傳 `.enc` 與 `.manifest.json`。
     - `cmd://<argv_template>`：以 `shlex.split` 解析執行檔與固定參數，拒絕含 `;|&><` 等字元，附加 `[str(enc_path), str(manifest_path)]` 並以 `shell=False` 執行。
     - 未知 scheme 一律 Fail-Closed 報錯。

6. **地端滾動留存清理（`prune_local_backups`）**：
   - 依 `retention_days`（預設 7，`ELC_ENCRYPTED_BACKUP_RETENTION_DAYS`，最小值 1）掃描 `output_dir` 內 `elc-backup-*.tar.gz.enc`，依檔名時間戳排序，永遠保留最新至少 1 份，移除超出留存天數之 `.enc` 與對應 `.manifest.json`。

7. **驗證與還原（`verify_encrypted_backup` / `restore_encrypted_backup`）**：
   - 先驗證 manifest 格式、檔名、`ciphertext_sha256`、`ciphertext_hmac_sha256`（`hmac.compare_digest`）。
   - 通過後於私有 `0o700` 暫存目錄以 OpenSSL 解密，比對 `plaintext_sha256`。
   - 逐筆檢查 `tar.getmembers()`：拒絕絕對路徑、`..` 路徑段、`issym()`、`islnk()`、`isdev()`、`ischr()`、`isblk()`、`isfifo()`。
   - `restore` 若 `target_dir` 已存在檔案且 `overwrite=False` 拒絕覆寫；通過後以 `tar.extractall(path=target_dir, filter="data")` 安全解壓。

8. **主流程與狀態檔（`run_encrypted_backup`）**：
   - 執行 `create_encrypted_backup` → `upload_encrypted_backup` → `prune_local_backups`，原子寫入 `ELC_ENCRYPTED_BACKUP_STATUS_FILE`（預設 `logs/encrypted-backup-status.json`），零 PHI、零金鑰。

#### A2. 更新 `deploy/backup.sh` 與 `deploy/elc-audit-engine.env.example`
- `deploy/backup.sh`：
  - 移除 `exec`，改定義 `_run_py()` 呼叫 `uv run --no-config python` / `$ROOT/.venv/bin/python` / `python3`。
  - 流程規則：
    - 若 `ELC_BACKUP_ROOT` 非空：執行 `_run_py -m elc_audit_engine.backup_job`，記下退出碼 `rc_disk`。
    - 若 `ELC_BACKUP_KEY_FILE` 非空：執行 `_run_py -m elc_audit_engine.encrypted_backup backup`，記下退出碼 `rc_cloud`。
    - 若兩者皆空：沿用既有行為執行 `_run_py -m elc_audit_engine.backup_job`（回傳非 0，確保 `test_backup_script.py` 既有測試完全通過）。
    - 聚合退出碼：任一啟用步驟失敗（`rc_disk != 0` 或 `rc_cloud != 0`）即回傳非 0。
  - **注意**：腳本內容與註解嚴禁出現 `test_backup_no_deletion_or_hardlinks` 所禁止之關鍵字樣。
- `deploy/elc-audit-engine.env.example`：
  - 補上 `ELC_BACKUP_KEY_FILE`、`ELC_ENCRYPTED_BACKUP_DIR`、`ELC_CLOUD_BACKUP_TARGET`、`ELC_ENCRYPTED_BACKUP_INCLUDE_VAULT`、`ELC_ENCRYPTED_BACKUP_RETENTION_DAYS`、`ELC_ENCRYPTED_BACKUP_STATUS_FILE` 範例與說明。

---

### 3.2 Workstream B：Windows HIS 懸浮小程式串接 Phase 41 SSE

#### B0. 補齊 Phase 41 `include_handoff` 結構化交班摘要格式化
- 檔案：`src/elc_audit_engine/api/routes/live_encounter.py`
- 新增純函式 `format_handoff_note(handoff: Dict[str, Any]) -> str`：
  - 若 `handoff` 含 `summary` 或 `note` 非空字串，優先採用（維持既有相容性）。
  - 否則依真實 ClinicAssist `handoff` 結構（`today_procedures`、`future_plan`、`next_visit_checklist`、`red_flag_warnings`）組成精簡中文交班摘要（例如「今日處置：…；後續計畫：…；下次回診追蹤：…；紅旗警示：…」）。
  - 讓 `_handle_write_his_soap(..., include_handoff=True)` 面對真實 ClinicAssist 產出也能正確附帶交班摘要，不再靜默無效。

#### B1. 新增 `deploy/windows_agent/traffic_bar/live_sse_client.py`
- 純標準庫（`urllib.request` + `threading`），無 GUI 依賴：
  - `parse_sse_lines(lines: Iterable[str]) -> Iterator[Tuple[str, Dict[str, Any], Optional[int]]]`：解析 `event:`、多行 `data:`、`retry:`、`: keepalive`；遇到壞 JSON 安全略過不崩潰、不印原始內容。
  - `LiveSSEClient`：
    - 明確設定 `read_timeout: float = 35.0`（>= 30s，大於伺服器 15s keepalive 週期，獨立於 `CycleServerClient` 的 5s timeout）。
    - 連線 URL：`{base_url}/api/live/events?machine_id={machine_id}&mode={mode}`，標頭：`Accept: text/event-stream`、`Cache-Control: no-cache`、`User-Agent: ElcTrafficBar/1.0`（不送 `Sec-Fetch-Site: cross-site`）。
    - `on_event` 回呼僅將 `(event_type, payload)` 投入執行緒安全佇列（如 `controller.enqueue_live_event`）。
    - 處理 `reconnect` 事件、HTTP `503`（讀 `Retry-After`）、斷線指數退避（`3.0s` → `60.0s`），支援 `stop_event` 與 `stream_opener` / `sleeper` 測試注入。

#### B2. 擴充 `deploy/windows_agent/traffic_bar/server_client.py`
在 `CycleServerClient` 新增兩個方法：
1. `get_decision_bundle(self, cycle_id: str) -> Dict[str, Any]`（`GET /api/live/encounter/{quote(cycle_id)}/decision-bundle`）。
2. `dispatch_encounter_action(self, cycle_id: str, action: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]`（`POST /api/live/encounter/{quote(cycle_id)}/action`）。

#### B3. 擴充 `deploy/windows_agent/traffic_bar/controller.py`（執行緒安全佇列設計）
- `__init__` 新增可選關鍵字參數：`on_decision_alert: Optional[Callable[[Dict[str, Any]], None]] = None`。
- 新增屬性：
  - `self._live_event_queue: queue.Queue[Tuple[str, Dict[str, Any]]] = queue.Queue(maxsize=128)`
  - `self.latest_decision_alert: Optional[Dict[str, Any]] = None`
  - `self.sse_connected: bool = False`
  - `self.alerted_bundle_keys: Set[Tuple[str, str]] = set()`
- 新增執行緒安全入口：
  - `enqueue_live_event(self, event_type: str, payload: Dict[str, Any]) -> bool`：供背景 SSE 執行緒呼叫，僅做 `put_nowait`，佇列滿時丟棄最舊或略過並回傳 `False`，**絕不修改 controller 狀態或呼叫 UI**。
  - `drain_live_events(self, max_items: int = 32) -> int`：由主執行緒（`bar_window.py` `_on_tick`）呼叫，依序從佇列取出並呼叫 `handle_live_event(event_type, payload)`。
- 新增 `handle_live_event(self, event_type: str, payload: Dict[str, Any]) -> Optional[Dict[str, Any]]`：
  - 跨機過濾：若 `payload.get("machine_id")` 非空且不等於 `self.settings.machine_id`，略過回傳 `None`。
  - `connected`：`self.sse_connected = True`、`self.server_online = True`。
  - `soap_ready`：`self.last_toast = "SOAP 草稿已就緒，決策分析中..."`。
  - `brain_ready`：
    - 更新 `self.latest_decision_alert`。
    - `audit_light = str(payload.get("audit_light") or "").upper()`：
      - `GREEN`：`self.last_toast = "SOAP＋交班已就緒"`，**不呼叫 `on_decision_alert`**。
      - `YELLOW` / `RED`：`self.last_toast = "照護計畫有提醒，請檢視決策卡"`；若 `(cycle_id, audit_light)` 未去重，呼叫 `get_decision_bundle(cycle_id)` 並於主執行緒呼叫 `on_decision_alert(bundle)`。
      - `DEGRADED` 或其他：`self.last_toast = "SOAP 已就緒（決策分析降級）"`，不強彈。
  - `his_writeback_queued`：`self.last_toast = "已排入 HIS 病歷回寫佇列"`，同步 `current_cycle["state"]`。
- 新增 `submit_his_writeback(self, cycle_id: str, *, presented_content_hash: str, reviewer_id: str, soap: Optional[Dict[str, str]] = None, include_handoff: bool = False) -> Dict[str, Any]`：
  - 客戶端 Fail-Closed 檢核：`reviewer_id` 不可為空且不可為 `"system_reviewer"`（否則 `ValueError`）；`presented_content_hash` 不可為空（否則 `ValueError`）。
  - 呼叫 `dispatch_encounter_action(cycle_id, "write_his_soap", ...)`；成功後更新 `current_cycle["state"] = STATE_CONFIRMED` 與 `last_toast`。

#### B4. 新增 `deploy/windows_agent/traffic_bar/decision_overlay.py`（對齊真實 Phase 41 欄位）
嚴格區分純邏輯層與延遲載入 Tkinter 層：
1. `format_handoff_preview(handoff: Optional[Dict[str, Any]]) -> str`：支援 `summary`/`note` 與真實 ClinicAssist 結構（`today_procedures`、`future_plan`、`next_visit_checklist`、`red_flag_warnings`）。
2. `build_decision_overlay_vm(bundle: Dict[str, Any]) -> Dict[str, Any]`：
   - `presented_content_hash = str(bundle.get("content_hash") or "")`（取自頂層 `content_hash`）。
   - `rationality = bundle.get("rationality") or {}`：讀取 `overall_light`（缺失或 `brain_status != "ready"` 時為 `DEGRADED`），從 `rule_findings` 與 `llm_findings` 擷取前 2 條高優先提醒為 `alerts`。
   - `soap = bundle.get("soap") or {}`：`{"s", "o", "a", "p"}`。
   - `handoff_summary = format_handoff_preview(bundle.get("handoff"))` 與 `handoff_available = bool(handoff_summary)`。
   - `selfpay_items`：自真實鍵 `bundle.get("selfpay")`（而非 `selfpay_companion`）擷取 `recommendations` / `clinic_catalog` / `items` 作為唯讀建議清單。
   - `auto_popup = audit_light in {"YELLOW", "RED"}`。
3. `build_clipboard_segments(soap: Dict[str, str], *, handoff_summary: str = "", include_handoff: bool = False) -> Dict[str, str]`：
   - Tier 3 兜底分段複製字典：`{"S", "O", "A", "P", "HANDOFF", "ALL"}`，`include_handoff=True` 時自動將 `[交班摘要]` 附加於 `P` 與 `ALL`。
4. `show_decision_overlay(...)`：函式內延遲 `import tkinter as tk`，置頂不搶焦點，提供編輯 S/O/A/P、交班勾選、一鍵「✅ 寫入 HIS 病歷」（409 提示重載）與「📋 分段複製」。

#### B5. 接線至 `bar_window.py`、`config.py`、`main.py` 與 `ElcAgent.spec`
- `deploy/windows_agent/traffic_bar/bar_window.py`：
  - 在 `_on_tick`（主執行緒定時迴圈）呼叫 `controller.drain_live_events()`，確保所有 SSE 事件與 `on_decision_alert` 皆於 Tk 主執行緒執行。
- `deploy/windows_agent/config.py`：
  - `AgentSettings` 新增 `reviewer_id: str = ""`、`enable_live_sse: bool = True`。
  - 同步更新 `load_settings()` 的**模板引導分支**、**一般讀取分支**與 `save_settings()` 共三處。
- `deploy/windows_agent/main.py`：
  - `_launch_traffic_bar()` 傳入 `on_decision_alert` 給 `BarController`，並在 `settings.enable_live_sse` 為 `True` 時啟動 `LiveSSEClient(..., on_event=controller.enqueue_live_event)`，於 `finally:` 呼叫 `sse_client.stop()`。
- `deploy/windows_agent/ElcAgent.spec`：
  - 在顯式 `hiddenimports` 中新增 `deploy.windows_agent.traffic_bar.live_sse_client` 與 `deploy.windows_agent.traffic_bar.decision_overlay`；同步檢視並更新 `tests/test_agent_bar_launch.py` 相關斷言。

---

## 4. 檔案變更清單

| 檔案路徑 | 動作 | 說明 |
| :--- | :--- | :--- |
| `src/elc_audit_engine/encrypted_backup.py` | 新增 | 夜間端對端加密災備（私有 `0o700` 暫存、SQLite online backup、Encrypt-then-MAC、可插拔上傳、留存清理、`keygen`/`backup`/`verify`/`restore` CLI） |
| `src/elc_audit_engine/backup_job.py` | 修改 | 修復既有 SQLite 明文快照寫入 `/tmp/elc_backup_snaps` 未清除問題：改用本機私有 `0o700` 根目錄（`ELC_BACKUP_TMPDIR` 或 `status_path.parent / ".backup_staging"`）＋ `with tempfile.TemporaryDirectory(dir=...)` 自動清理，不含靜態禁用字樣 |
| `deploy/backup.sh` | 修改 | 移除 `exec`，分別依 `ELC_BACKUP_ROOT` / `ELC_BACKUP_KEY_FILE` 執行並聚合退出碼（遵守靜態字樣檢查） |
| `deploy/elc-audit-engine.env.example` | 修改 | 補上夜間加密雲端備份環境變數範本與說明 |
| `src/elc_audit_engine/api/routes/live_encounter.py` | 修改 | 新增 `format_handoff_note()` 讓 `include_handoff=True` 支援真實 ClinicAssist 結構化 `handoff` |
| `deploy/windows_agent/traffic_bar/live_sse_client.py` | 新增 | 純標準庫 Zero-PHI SSE 訂閱客戶端（`read_timeout=35.0`、解析器、指數退避、503 Retry-After） |
| `deploy/windows_agent/traffic_bar/server_client.py` | 修改 | 新增 `get_decision_bundle()` 與 `dispatch_encounter_action()` |
| `deploy/windows_agent/traffic_bar/controller.py` | 修改 | 新增執行緒安全 `enqueue_live_event()` / `drain_live_events()`、`handle_live_event()`、`submit_his_writeback()` |
| `deploy/windows_agent/traffic_bar/decision_overlay.py` | 新增 | 純邏輯 `build_decision_overlay_vm()`（對齊頂層 `content_hash` 與 `rationality`/`handoff` 結構）、`build_clipboard_segments()` ＋ 延遲載入 Tkinter 決策卡 |
| `deploy/windows_agent/traffic_bar/bar_window.py` | 修改 | `_on_tick` 主執行緒呼叫 `controller.drain_live_events()` |
| `deploy/windows_agent/config.py` | 修改 | `AgentSettings` 及 `load_settings`（2 處）＋ `save_settings` 同步 `reviewer_id`、`enable_live_sse` |
| `deploy/windows_agent/main.py` | 修改 | `_launch_traffic_bar()` 啟動並收斂 `LiveSSEClient`（注入 `controller.enqueue_live_event`）與 `on_decision_alert` |
| `deploy/windows_agent/ElcAgent.spec` | 修改 | 顯式 `hiddenimports` 加入 `live_sse_client` 與 `decision_overlay` |
| `tests/test_agent_bar_launch.py` | 檢查/微調 | 確認新 hiddenimports 與啟動接線相容 |
| `tests/test_phase42_encrypted_backup.py` | 新增 | 加密備份端對端測試（SQLite online backup、私有 `0o700` 暫存、Encrypt-then-MAC、1-byte 竄改拒解、Path Traversal/symlink 拒解、`local://` 上傳校驗、7 天留存、Zero-PHI 狀態檔、CLI、`backup.sh` 雙軌與聚合退出碼） |
| `tests/test_phase42_windows_sse_overlay.py` | 新增 | SSE 解析器與 `read_timeout>=30` / 503 重試、`enqueue_live_event` → `drain_live_events` 執行緒安全、`BarController.handle_live_event`（綠燈靜默/黃紅燈彈卡/跨機過濾/去重）、`submit_his_writeback`（禁 `system_reviewer`、409 衝突、結構化 `include_handoff`）、`DecisionOverlayViewModel` 與 Tier 3 分段複製、無頭不載入 `tkinter`、與真實 Flask `/api/live/*` 整合（含 `autouse` `DATA_DIR` 隔離） |

---

## 5. 驗收標準（Acceptance Criteria）

1. **加密備份與還原**：
   - `keygen` 產生 64 hex 字元（32 bytes 熵）、權限 `0600` 的金鑰檔，且預設拒絕覆寫。
   - `backup` 於私有 `0o700` 暫存區完成 SQLite 一致快照，產出 `.tar.gz.enc` 與 `.manifest.json`，透過 `local://` 上傳並校驗目標 SHA-256；預設排除 `data/vault/`，設 `ELC_ENCRYPTED_BACKUP_INCLUDE_VAULT=1` 時納入。
   - 竄改 `.enc` 任 1 byte 或錯誤金鑰時，`verify` 與 `restore` 先於 HMAC 階段 Fail-Closed 拒絕解密。
   - 惡意 tar（`../evil.txt`、絕對路徑、symlink）於 `restore` 階段明確阻擋。
   - `backup.sh` 單獨設定 `ELC_BACKUP_KEY_FILE` 時可獨立成功，任一啟用步驟失敗皆回傳非 0，且通過既有 `tests/test_backup_script.py`（含 `test_backup_no_deletion_or_hardlinks`）。
2. **Windows SSE 懸浮小程式串接**：
   - `LiveSSEClient` 預設 `read_timeout >= 35s`，可對接真實 Flask `/api/live/events?once=1` 與模擬串流，斷線自動指數退避、503 遵守 `Retry-After`。
   - `enqueue_live_event` 僅寫佇列，`drain_live_events` 於主執行緒派送 `handle_live_event`：綠燈靜默、黃紅燈拉取 `decision-bundle` 並呼叫 `on_decision_alert` 一次（去重）、跨機過濾。
   - `build_decision_overlay_vm` 正確讀取頂層 `content_hash`、`rationality.overall_light` / `rule_findings` / `llm_findings` 與結構化 `handoff`。
   - `submit_his_writeback` 拒絕空值與 `"system_reviewer"`，通過真實 `/api/live/encounter/<cycle_id>/action`（含結構化 `include_handoff=True` 實際附帶交班摘要），409 衝突不靜默覆寫。
   - `decision_overlay.py` 與 `live_sse_client.py` 匯入時絕不載入 `tkinter`。
3. **回歸與品質**：
   - `uv run ruff check .` 零錯誤。
   - 新增兩支 Phase 42 測試檔全數通過，既有 `test_backup_script.py`、`test_bar_controller.py`、`test_agent_bar_launch.py`、`test_traffic_bar_no_recording.py`、`test_phase41_live_decision_bundle.py` 與全套 `pytest` 零回歸，且零殘留至 `data/cycles/` 或 `logs/`。
