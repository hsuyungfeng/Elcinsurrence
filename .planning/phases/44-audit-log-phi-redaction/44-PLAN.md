# Phase 44 實作計畫：Backlog O-1 審計與存取日誌雙層 PHI 脫敏修復與歷史清理

> **版本**：v1.3（2026-12-17，定稿 PASS：已修正 §5 金鑰路徑一致性、§3.1 僅替換 ID 子字串保留同段後綴如 `-2307`，並於 `tests/conftest.py` 全域隔離 `ELC_AUDIT_REDACTION_KEY_FILE`）
> **目標儲存庫**：`/home/hsu/Desktop/Elcinsurrence`
> **背景**：O-1 稽核盤點發現本機 `data/audit/access.log`（含形似身分證字號之行數 1,761 行，其中 168 行 / 44 個非測試 ID）與 `logs/access.log`（含形似身分證字號之行數 52 行，其中 38 行 / 10 個非測試 ID）因 URL 路徑（如 `/api/vault/<ROC_ID>-2307`）未脫敏而留存明文識別碼；另 `api/security.py` 警告日誌亦有直接記錄 `request.path` 的潛在漏口。

---

## 1. 目標與範圍（Scope）

在不破壞任何既有 API 路由相容性（`/api/vault/<vault_key>` 等仍照常運作）的前提下，標本兼治堵住三處日誌洩漏面：

1. **治本｜應用層審計日誌與警告日誌脫敏（`src/elc_audit_engine/audit_log.py` ＋ `src/elc_audit_engine/api/security.py`）**：
   - 新增純函式 `sanitize_audit_text(text: str) -> str` 與 `sanitize_audit_path(path: str) -> str`：
     - **零誤殺健保藥品代碼**：全域通用正則僅匹配台灣國民身分證字號與新式外來人口統一證號（`(?<![A-Za-z0-9])[A-Za-z][1289]\d{8}(?![A-Za-z0-9])`），完全避開 2 英＋8 數之健保藥品代碼（如 `AC45123100`）；舊式居留證號（`[A-Za-z][A-Da-d]\d{8}`）僅於明確病患路徑段（`/api/vault/`、`/api/clinic-assist/handoffs/patient/`、`/api/soap/cases/`）觸發脫敏。
     - **不改寫無關百分號段**：以分隔符（`/`、`?`、`&`、`=`、空白、引號）逐段檢查；僅當該片段經 ASCII 英數字百分號解碼後實際命中 ID 時才替換該片段，其餘無關片段原樣保留（確保 `/static/%62ook.css` 零變動，且 `/api/vault/A123456789-2307/%62ook` 僅脫敏 ID 段、保留 `/%62ook`）。
     - **防離線窮舉（HMAC-SHA256 且金鑰與日誌分離）**：改採 keyed `HMAC-SHA256`（12 碼 hex：`redacted:<12hex>`），金鑰優先序：(1) 環境變數 `ELC_AUDIT_REDACTION_SECRET`（正式部署建議設於 `~/.config/elc-audit-engine/env`），(2) 環境變數 `ELC_AUDIT_REDACTION_KEY_FILE`，(3) 預設獨立金鑰檔 `~/.config/elc-audit-engine/audit-redaction.key`（與 `data/audit/` 分離，避免複製日誌目錄時連帶外洩金鑰；缺檔且可寫時自動以 `0o600` 建立 32-byte 隨機金鑰）。若金鑰檔目錄不可寫，降級為行程內隨機金鑰並記錄 warning（**注意：降級模式僅於當次行程內維持同案關聯，不保證跨重啟關聯**）。
   - `record_access()` 寫入 JSONL 前一律對 `path` 套用 `sanitize_audit_path(path)`，並在既有 `detail` 禁止欄位與長度上限 `AuditFieldError` 檢核通過後，對 `detail` 中所有字串值套用 `sanitize_audit_text()`。
   - `api/security.py` 第 85、93–95、109–111、120–122 行記錄 `request.path` 之警告日誌全面改用 `audit_log.sanitize_audit_path(request.path)`。

2. **治本｜Gunicorn 存取日誌脫敏（`src/elc_audit_engine/gunicorn_logging.py` ＋ `deploy/gunicorn.conf.py`）**：
   - 新增 `SanitizingGunicornLogger(gunicorn.glogging.Logger)`，覆寫 `atoms(self, resp, req, environ, request_time)`，對 `"r"`（HTTP request line，以及防禦性對 `"U"`, `"q"`）套用 `sanitize_audit_text()`（已核對本機 Gunicorn 26.2.0 簽章相容）。
   - 於 `deploy/gunicorn.conf.py` 啟用 `logger_class = "elc_audit_engine.gunicorn_logging.SanitizingGunicornLogger"`，並於 `deploy/elc-audit-engine.env.example` 補充 `ELC_AUDIT_REDACTION_SECRET` 選填範例。

3. **治標｜歷史日誌原地原子脫敏 CLI 與安全停機清理時序**：
   - 於 `audit_log.py` 提供串流式、冪等、原子替換（`.tmp` → `os.replace`）之 `sanitize_log_file(path)` 與 CLI（`python -m elc_audit_engine.audit_log sanitize-file <path>...`），僅輸出統計摘要（`path`, `lines_total`, `lines_redacted`, `tokens_redacted`），**嚴格零 PHI 明文輸出**。
   - **安全清理時序**（避免 Gunicorn 寫入已 unlink inode 或併發寫入遺失）：
     1. `systemctl --user stop elc-audit-engine.service`
     2. `uv run python -m elc_audit_engine.audit_log sanitize-file data/audit/access.log logs/access.log`
     3. `systemctl --user start elc-audit-engine.service`（載入新版 `SanitizingGunicornLogger` 並開啟新 inode）
     4. 實機驗證兩份日誌 ROC-ID 命中數歸零，再發送合成假 ID 請求確認新寫入亦全為 `redacted:<12hex>`。

---

## 2. 安全與架構不變量（Invariants）

1. **Zero PHI**：
   - 任何測試輸出、CLI 摘要、審計日誌、error.log 與 Gunicorn access log 皆嚴禁出現明文台灣身分證／居留證號。
   - 測試案例一律使用合成假 ID（如 `A123456789`、`F229871234`），絕不引用本機日誌內的真實資料。
2. **防窮舉不可逆＋金鑰與日誌分離**：
   - 採用 `HMAC-SHA256(key, b"elc-audit-id-v1:" + token.upper().encode("utf-8")).hexdigest()[:12]`，預設金鑰位於 `~/.config/elc-audit-engine/audit-redaction.key`（`0o600`，與 `data/audit/` 分離，不會隨日誌目錄遷移而外洩）。
3. **精準邊界、零誤殺與殘餘風險**：
   - 全域正則絕不匹配健保藥品代碼（2 英＋8 數如 `AC45123100`）、醫令代碼（`14050B`）、UUID、SHA-256、日期戳記（`20261217`）、`CYC-20261217-001` 或無關百分號片段（`/static/%62ook.css`、`/api/vault/<ID>-2307/%62ook` 之 `/%62ook`）。
   - **已知殘餘風險**：舊式居留證（2 英＋8 數）因與健保藥品代碼格式重疊，僅於明確病患路徑白名單（`/api/vault/`、`/api/clinic-assist/handoffs/patient/`、`/api/soap/cases/`）觸發脫敏；未來若新增以舊式居留證為 URL 參數之病患路由，須同步擴充該白名單。
4. **檔案操作安全與冪等**：
   - `sanitize_log_file()` 逐行串流處理（低記憶體占用），於同目錄建立暫存檔、保留原檔權限後以 `os.replace` 原子替換；重複執行回傳 `lines_redacted == 0`、`tokens_redacted == 0`。

---

## 3. 詳細實作設計

### 3.1 `src/elc_audit_engine/audit_log.py`
1. **正則定義**：
   - `_ROC_ID_RE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z][1289]\d{8}(?![A-Za-z0-9])")`（全域通用：國民身分證＋新式居留證，零誤殺健保藥品代碼）。
   - `_PATIENT_PATH_OLD_ARC_RE = re.compile(r"(/api/(?:vault|clinic-assist/handoffs/patient|soap/cases)/)([A-Za-z][A-Da-d]\d{8})(?![A-Za-z0-9])")`（僅於明確病患路徑段處理舊式居留證）。
   - `_ASCII_ALNUM_PCT_RE = re.compile(r"%([0-9A-Fa-f]{2})")`：僅將 ASCII 英數字（`0-9`, `A-Z`, `a-z`）之百分號編碼還原於暫存字串中進行比對；**僅當暫存字串命中上述正則時才採用替換結果，未命中一律回傳原始 `text`**。
2. **金鑰管理（`_get_redaction_secret() -> bytes`）**：
   - (1) 若環境變數 `ELC_AUDIT_REDACTION_SECRET` 非空：回傳其 UTF-8 bytes。
   - (2) 否則檢查金鑰檔路徑：`Path(os.environ["ELC_AUDIT_REDACTION_KEY_FILE"])`（若有設）或預設 `Path.home() / ".config" / "elc-audit-engine" / "audit-redaction.key"`（與 `data/audit/` 日誌目錄完全分離）；若存在則讀取並 strip；若不存在則自動以 `secrets.token_hex(32)` 原子建立並設 `0o600` 權限。
   - (3) 若上述目錄不可寫則降級為行程內隨機 32-byte 金鑰並記 warning（僅限當次行程關聯，不保證跨重啟關聯）。
3. **`_redact_id_token(token: str, secret: bytes | None = None) -> str`**：
   - 回傳 `f"redacted:{hmac.new(key, b'elc-audit-id-v1:' + token.upper().encode('utf-8'), hashlib.sha256).hexdigest()[:12]}"`。
4. **`sanitize_audit_text(text: str) -> str` 與 `sanitize_audit_path(path: str) -> str`**：
   - `sanitize_audit_text`：先針對明確病患路徑前綴＋舊式居留證段（逐段檢查 ASCII 百分號解碼後命中才替換），再以分隔符 `([/?&=\s"']+)` 切分字串，對每一非分隔符片段先做 ASCII 英數字百分號解碼，**僅當該片段命中 `_ROC_ID_RE` 時才在該片段內替換命中之 ID 子字串（match span），同段之其餘字元（如 `-2307`）完整保留**；未命中之片段原封不動保留（不解碼無關百分號段，例如 `/api/vault/A123456789-2307/%62ook` → `/api/vault/redacted:<12hex>-2307/%62ook`）。
   - `sanitize_audit_path`：呼叫 `sanitize_audit_text(path)`。
5. **更新 `record_access()`**：
   - 保留既有 `detail` 禁止鍵與長度上限 `AuditFieldError` 檢核。
   - 建立脫敏後副本 `safe_detail = {k: (sanitize_audit_text(v) if isinstance(v, str) else v) for k, v in detail.items()}`。
   - `entry["path"] = sanitize_audit_path(path)`、`entry["detail"] = safe_detail`。
   - **嚴格維持** `target = log_path if log_path is not None else AUDIT_LOG_PATH`（讀取模組全域 `AUDIT_LOG_PATH`，完全相容既有 `tests/test_phase29_soap_review_api.py:654` 之 `monkeypatch.setattr(audit_log, "AUDIT_LOG_PATH", ...)`）。
6. **`sanitize_log_file(log_path: str | Path) -> dict[str, int | str]`**：
   - 逐行串流讀取：
     - JSONL 行（`raw.startswith("{")` 且成功解析為 `dict`）：對 `path` 字串與 `detail` 內字串值套用脫敏，並對整行序列化字串做兜底掃描；僅當內容有變更時才記 `lines_redacted += 1`。
     - 純文字行（如 Gunicorn `logs/access.log`）：直接套用 `sanitize_audit_text`。
   - 同目錄暫存檔＋複製原檔 mode＋`os.replace` 原子替換；失敗時清理暫存檔再重拋。
   - 回傳 `{"path": str(p), "lines_total": ..., "lines_redacted": ..., "tokens_redacted": ...}`。
7. **CLI 入口（`main(argv=None)` + `if __name__ == "__main__":`）**：
   - `python -m elc_audit_engine.audit_log sanitize-file <path> [<path> ...]`，輸出 JSON 統計摘要，零 PHI 明文。

### 3.2 `src/elc_audit_engine/api/security.py`
- 第 85、93–95、109–111、120–122 行四處 `current_app.logger.warning(...)` 原本直接記錄 `request.path`，全部改為 `audit_log.sanitize_audit_path(request.path)`。

### 3.3 `src/elc_audit_engine/gunicorn_logging.py`、`deploy/gunicorn.conf.py` 與 `deploy/elc-audit-engine.env.example`
- 新增 `src/elc_audit_engine/gunicorn_logging.py`：`SanitizingGunicornLogger(gunicorn.glogging.Logger)` 覆寫 `atoms()` 對 `"r"`、`"U"`、`"q"` 套用 `sanitize_audit_text()`。
- `deploy/gunicorn.conf.py`：新增 `logger_class = "elc_audit_engine.gunicorn_logging.SanitizingGunicornLogger"`。
- `deploy/elc-audit-engine.env.example`：補充 `ELC_AUDIT_REDACTION_SECRET`（選填，未設定時自動產生本機 `0o600` 金鑰檔）註解說明。

---

## 4. 檔案變更清單

| 檔案路徑 | 動作 | 說明 |
| :--- | :--- | :--- |
| `src/elc_audit_engine/audit_log.py` | 修改 | 新增 keyed HMAC-SHA256 `sanitize_audit_text`/`sanitize_audit_path`（零誤殺藥品代碼與一般百分號路徑）、`record_access` 脫敏 `path` 與 `detail` 字串、`sanitize_log_file` 與 `sanitize-file` CLI |
| `src/elc_audit_engine/api/security.py` | 修改 | 四處警告日誌記錄 `request.path` 改經 `audit_log.sanitize_audit_path(request.path)` |
| `src/elc_audit_engine/gunicorn_logging.py` | 新增 | `SanitizingGunicornLogger` 覆寫 `atoms()` 脫敏 `r`/`U`/`q` |
| `deploy/gunicorn.conf.py` | 修改 | 設定 `logger_class = "elc_audit_engine.gunicorn_logging.SanitizingGunicornLogger"` |
| `deploy/elc-audit-engine.env.example` | 修改 | 補上 `ELC_AUDIT_REDACTION_SECRET` 選填範例與說明 |
| `tests/conftest.py` | 修改 | 於既有全域 `autouse` 隔離 fixture 中將 `ELC_AUDIT_REDACTION_KEY_FILE` 預設指向 `tmp_path / "audit-redaction.key"`（避免任何既有測試呼叫 `record_access` 時觸碰真實 `~/.config/elc-audit-engine/`） |
| `tests/test_phase44_audit_phi_redaction.py` | 新增 | 完整測試：身分證/新式居留證、明確病患路徑之舊式居留證、URL-encoded `%41...`、不誤殺健保藥品代碼（`AC45123100`）與一般／同路徑無關百分號段（`/static/%62ook.css`、`/api/vault/A123456789-2307/%62ook` 保留 `-2307` 與 `/%62ook`）、HMAC-SHA256 金鑰變更產出不同雜湊、`monkeypatch.setattr(audit_log, "AUDIT_LOG_PATH", ...)` 寫入隔離驗證、`record_access` 脫敏 `path` 與 `detail`、Flask `/api/vault/<ROC_ID>-2307` 與 `security.py` 403 警告日誌零明文、`SanitizingGunicornLogger.atoms()` 脫敏、`sanitize_log_file` 原子脫敏與冪等性、CLI 執行驗證 |

---

## 5. 驗收標準（Acceptance Criteria）

1. **防誤殺與防窮舉**：
   - `sanitize_audit_path("/static/%62ook.css") == "/static/%62ook.css"`（無 ID 原樣保留）。
   - `sanitize_audit_path("/api/rules/drug/AC45123100") == "/api/rules/drug/AC45123100"`（健保藥品代碼零誤殺）。
   - 相同 ID 在相同金鑰下產生相同 `redacted:<12hex>`，不同 `ELC_AUDIT_REDACTION_SECRET` 產生不同雜湊；未設 `ELC_AUDIT_REDACTION_SECRET` 時自動於 `~/.config/elc-audit-engine/audit-redaction.key`（或 `ELC_AUDIT_REDACTION_KEY_FILE` 所指路徑）建立 `0o600` 金鑰檔。
2. **三處日誌漏口全堵住**：
   - `record_access` 與 Flask 實際存取 `/api/vault/A123456789-2307` 後，`access.log` 零明文 `A123456789`；`detail` 字串值亦脫敏。
   - `api/security.py` 拒絕跨站／轉發標頭時的 warning log 零明文 `A123456789`。
   - `SanitizingGunicornLogger.atoms()` 脫敏 `r`/`U`/`q`，且 `deploy/gunicorn.conf.py` 正常載入。
3. **歷史日誌安全停機清理與實機驗證**：
   - 依序執行 `systemctl --user stop elc-audit-engine.service` → `sanitize-file data/audit/access.log logs/access.log` → `systemctl --user start elc-audit-engine.service`。
   - 確認兩份日誌 ROC-ID 命中數皆為 **0**，再對實機 `:5000` 發送合成假 ID 請求，確認兩份日誌新寫入皆為 `redacted:<12hex>`、零明文。
4. **回歸與品質**：
   - `uv run ruff check .` 全通過；`tests/test_audit_log.py`、`tests/test_phase44_audit_phi_redaction.py` 與全套 `pytest` 零失敗。
