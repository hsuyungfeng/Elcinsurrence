# Phase 41 QA_REPORT — Ambient Decision Bundle 與統一 SSE/Live API

> **Tester**：hermes（w8:p5）｜**驗收日期**：2026-12-16
> **受測版本**：HEAD `29aacfe6f46ee218a26c5155e6104bb3a8cb0966` ＋ 未提交工作樹（Phase 41 新增/修改檔，見 git status）
> **驗收準則來源**：`41-PLAN.md` §4 ＋ Planner 派工任務書（w8:p2）
> **本報告全程未修改任何程式碼**（唯讀＋重啟服務＋端點實測）。

---

## 總結論：**PASS**（PLAN §4 四項驗收準則全數通過；另測得 1 項測試隔離缺陷 F-1，非阻塞、建議 commit 前修復）

---

## 一、逐項驗收表

| # | 驗收項 | 實測命令 | 結果 | 判定 |
| :-- | :--- | :--- | :--- | :-- |
| 1 | 全套測試 0 failed | `ELC_ALLOW_NO_AUTH_FOR_TESTS=*** uv run pytest -q tests doc/tests` | **1937 passed, 3 skipped, 1 deselected, 0 failed**, 16 warnings, 379.02s, exit 0 | **PASS** |
| 1b | 測試結果確定性（重跑一致性） | 同上加 `-rs --no-cov` 第二次全量重跑 | **1937 passed, 3 skipped, 1 deselected, 0 failed**, 357.28s, exit 0 — 與第一次完全一致 | **PASS** |
| 1c | Phase 41 測試單檔獨立可跑 | `uv run pytest -v tests/test_phase41_live_decision_bundle.py tests/test_clinic_assist_phase41_integration.py` | **11 passed**（10 单元＋1 真實 ClinicAssist 整合；兄弟 repo 存在故未觸發 skip 保護），2.33s | **PASS** |
| 2 | Lint 零錯誤零警告 | `uv run ruff check .` | `All checks passed!`, exit 0 | **PASS** |
| 3 | 服務重啟 | `systemctl --user restart elc-audit-engine.service` | active；ActiveEnterTimestamp=2026-12-16 16:13:29 CST（新 PID 356297/356318） | **PASS** |
| 4a | `GET /api/health` | Python http.client → 127.0.0.1:5000 | **200**（回傳 facility JSON） | **PASS** |
| 4b | `GET /api/live/events?once=1` | 同上 | **200**；`Content-Type: text/event-stream; charset=utf-8`、`X-Accel-Buffering: no`、`Cache-Control: no-cache`；body=`retry: 3000\nevent: connected\ndata: {"event_type": "connected", "ts": …, "machine_id": null, "mode": "his_overlay"}` — 僅白名單欄位 | **PASS** |
| 4c | `GET /api/live/events` ＋ `Sec-Fetch-Site: cross-site` | 同上（5s timeout 防護） | **403**（白話訊息「拒絕跨站請求：請直接開啟本系統頁面操作…」，lan_trust 防線未削弱） | **PASS** |
| 4d | `GET /api/live/encounter/nonexistent/decision-bundle` | 同上 | **404**（「找不到該看病循環」） | **PASS** |
| 4e | `POST /api/live/encounter/nonexistent/action`（JSON body） | 同上 | **404**（「找不到該看病循環」） | **PASS** |
| 5a | SSE 事件流零 PHI | 對 once=1 回應 body 掃 5 類模式（身分證/手機/市話/生日/soap・transcript・patient_name 鍵） | **零命中**；白名單剝除行為另有單測守衛（test_live_event_bus_zero_phi_whitelist_and_machine_filter PASSED） | **PASS** |
| 5b | `data/audit/access.log` 零 PHI（本 phase 路徑） | grep 全檔＋QA 視窗（UTC 08:13–08:19）＋全部 4 筆 `/api/live` 條目 | QA 視窗 6 筆條目、`/api/live` 4 筆條目（200/403/404/404 與實測吻合）：**零 PHI 命中、零 patient/transcript/soap 鍵** | **PASS** |
| 6 | 錯誤路徑白話、無 traceback | 404/403 回應體檢查＋`journalctl --user -u elc-audit-engine.service --since 16:13` 掃 traceback/error | 4xx 皆白話中文訊息；journal 零 traceback/例外 | **PASS** |

### 3 個 skipped 與 1 个 deselected 歸屬（皆與本 phase 無關）

- `tests/test_chroma_store.py:119`、`:176`：网络依赖 best-effort 測試（首次需下載 ONNX embedding 模型，離線 CI 預設略過）— 既有。
- `tests/test_windows_client_chunk_e2e.py:152`：sherpa-onnx/SenseVoice 離線模型未就緒 — 既有。
- 1 deselected：pyproject addopts `-m "not live_llm"`（預設排除需真實 LLM 的測試）— 既有設計。

### data/cycles/ 調查結論（任務書第 3 項）

**確認：`data/cycles/` 為 Phase 41 新測試未隔離 `DATA_DIR` 所致。**證據鏈：

1. **內容歸屬**：目錄內全部 transcript.txt 內容僅兩種字串 —「醫師您好，我右膝蓋痛三天了...」（`tests/test_phase41_live_decision_bundle.py:57` fixture）與「血壓最近控制得不錯」（`tests/test_clinic_assist_phase41_integration.py:41` fixture）。皆為合成語句，**零 PHI**（身分證/手機模式掃描零命中）。
2. **時間歸屬**：全部檔案 mtime 集中於 2026-12-16 16:01:54–16:02:58 單一測試執行窗（Executor 自測時間）；`git log -- data/cycles` 無歷史（ nunca 被版控）。
3. **機理**：`submit_cycle_draft()` → `cycles/drafts.py:190-194` 寫 `<DATA_DIR>/cycles/<cycle_id>/transcript.txt`；`cycles/store.py:51` 的 `cycle_dir()` 即時讀 `settings.DATA_DIR`（`config/settings.py:9` 預設 `<repo>/data`）。conftest 的 autouse 隔離 fixture `_isolate_prod_runtime_paths`（Phase 35）只隔離 `CASES_DB_PATH` 與 `AUDIT_LOG_PATH`，**未隔離 `DATA_DIR`**；`make_api_app` fixture 亦未設 `DATA_DIR`。對照既有正確典範 `tests/phase31_support.py:72-84`（`phase31_app` fixture 以 `monkeypatch.setenv("DATA_DIR", …)` ＋ `setattr(settings, "DATA_DIR", …)` 完整隔離，且 phase31 有專測試守衛此隔離）。
4. **可重現性（Tester 實測）**：QA 期間兩次全量重跑各再洩漏新一批目錄（50 → 71 個），確定性復現，非偶發。
5. **影響評估**：汙染 git 工作樹（`?? data/cycles/`，且 `data/cycles/` **不在 .gitignore** — 對照 .gitignore 已排除 data/db、data/rag、data/audit 等），Final Check & Commit 階段若 `git add -A` 會誤納合成測試資料；不涉及正式 DB（cases.sqlite3 已隔離）與 PHI。

→ 詳見 **F-1**。

---

## 二、發現項清單

### F-1（中級、非阻塞）：Phase 41 測試未隔離 DATA_DIR，洩漏合成 transcript 至 repo `data/cycles/`

- **位置**：`tests/test_phase41_live_decision_bundle.py`、`tests/test_clinic_assist_phase41_integration.py`（呼叫 `submit_cycle_draft` 而未重導 `DATA_DIR`）；根因在 `tests/conftest.py:87-108` autouse 隔離清單缺 `DATA_DIR`。
- **重現**：乾淨工作樹下執行 `ELC_ALLOW_NO_AUTH_FOR_TESTS=*** uv run pytest -q tests/test_phase41_live_decision_bundle.py` → repo 根出現 `data/cycles/<id>/transcript.txt`。
- **現況**：71 個目錄、內容全為合成語句、零 PHI、未入版控。
- **修法建議**（優先到前）：
  1. 在 conftest autouse `_isolate_prod_runtime_paths` 補 `monkeypatch.setenv("DATA_DIR", str(tmp_path/"data"))` ＋ `setattr(settings, "DATA_DIR", …)`（比照 `phase31_support.py:78,82`，一次保護所有現有與未來測試）；
  2. 或至少兩個 Phase 41 測試檔自行隔離 DATA_DIR；
  3. defense-in-depth：`.gitignore` 補 `data/cycles/`（注意：僅加 gitignore 不能修復隔離缺陷本身）；
  4. 已洩漏的 71 個合成目錄建議由 Executor/Planner 決定清除（Tester 未動，遵守「不修改」派工）。

### 觀察項 O-1（低、與本 phase 無關）：access.log 歷史條目的 vault key 形似身分證字號

`data/audit/access.log` 全檔 PHI 模式掃描有 1,761 筆 `[A-Z][12]\d{8}` 命中，語境全為 `/api/vault/A123625499-2605` 類型的 **evidence vault 資源 key**（2026-10-31 等歷史條目、caller 為 clinic_a/anonymous），非病患病歷資料、非本 phase 路徑。惟其格式與身分證字號正則不可區分，若 vault key 派生規則未來涉及真實病患識別碼，將使稽核日誌成為 PHI 落盤點。建議 Planner 评估 vault key 產生規則並考慮日誌路徑脱敏（另立任務，不屬 Phase 41 範圍）。

---

## 三、附註（環境與時序證據）

1. **重啟前服務跑的是舊程式碼**：重啟前服務 ActiveEnterTimestamp=15:19:50，而 Phase 41 源檔 mtime 為 15:59:24–16:02:53（live_events.py 15:59:24、pipeline.py 15:59:46、routes/__init__.py 16:00:04、decision_bundle.py 16:02:05、live_encounter.py 16:02:53）。16:13:29 重載後 `/api/live/*` 新端點全數正常回應（舊程式碼下應為 404），證明實測跑的是当前代碼。
2. **服務最終狀態**：elc-audit-engine.service active（16:13:29 起），與驗收開始時相比服務運行狀態未減少（僅重載為新版）。
3. **Tester 零污染收尾**：QA 腳本與輸出全部落 `~/.hermes/cache/scratch/phase41_qa/`；repo 內除既有未提交檔與 F-1 所述 `data/cycles/`（QA 重跑使其 50→71，已如實記載）外無新增產物。git status 與驗收開始快照比對：無其他新髒檔。
4. **16 warnings**：皆為既有 UserWarning（ChromaDB ingestion skipped 等），非本 phase 引入，不阻塞。
5. 驗收全程測試資料皆合成（fixture 語句），報告未貼入任何 canary/真實個資。

---

## 四、證據檔案

- pytest 第一次全量輸出：`~/.hermes/cache/scratch/phase41_qa/pytest_out.txt`（末行 `1937 passed, 3 skipped, 1 deselected … PYTEST_EXIT=0`）
- pytest 第二次（-rs）輸出：`~/.hermes/cache/scratch/phase41_qa/pytest_skip_reasons.txt`
- 端點實測腳本與輸出：`~/.hermes/cache/scratch/phase41_qa/endpoint_qa.py`（6/6 PASS）
- git 快照：`~/.hermes/cache/scratch/phase41_qa/git_snapshot.txt`、`git_status_before.txt`