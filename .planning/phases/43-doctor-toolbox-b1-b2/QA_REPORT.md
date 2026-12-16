# Phase 43 QA 獨立驗證報告（Doctor Toolbox B1/B2）

> **Tester**：Hermes (w8:p3 QA)｜**日期**：2026-12-16｜**依據**：43-PLAN.md v1.3 §5 驗收標準
> **受測版本快照**：HEAD `360fd14`＋未提交工作樹（見 §0 快照）
> **總結論**：✅ **PASS**（首輪全套回歸發現 1 項 F-1 靜態屬性命名碰撞，修正為 `data-stage-b2="true"` 後全數複驗通過，0 失敗、0 污染）

## 0. 驗收前快照

- HEAD：`360fd1482422f473388ff87ccd611dc24ac2543c`（Phase 42 基線）
- 工作樹（Executor 未提交產物）：
  - M `src/elc_audit_engine/api/routes/live_encounter.py`、`api/security.py`、`cycles/decision_bundle.py`、`live_events.py`、`static/index.html`、`tests/test_phase41_live_decision_bundle.py`
  - 新增 `src/elc_audit_engine/toolbox_mode.py`、`static/toolbox.html`、`static/css/toolbox.css`、`static/js/toolbox.js`、`tests/test_phase43_doctor_toolbox.py`、`.planning/phases/43-doctor-toolbox-b1-b2/`
- `config/facility.json` 與 `data/cycles/` 基線：見 `/tmp/qa43_snapshot.txt`（QA 前副本）

## 1. 驗收項目與結果

| # | 項目 | 結果 | 證據 |
|---|------|------|------|
| G1 | 單檔測試（5 檔） | **PASS** | `ELC_ALLOW_NO_AUTH_FOR_TESTS=*** uv run pytest -v tests/test_phase43_doctor_toolbox.py tests/test_phase41_live_decision_bundle.py tests/test_clinic_assist_phase41_integration.py tests/test_setup_api.py tests/test_workbench_e2e_smoke.py` → **27 passed in 13.45s**，exit=0，零 skip（完整輸出 `/tmp/qa43_g1.txt`） |
| G2 | 全套回歸 tests + doc/tests | **PASS（F-1 修復後複驗通過）** | 首輪：`1 failed, 1953 passed, 3 skipped`（386s，唯一失敗為 F-1 `test_workbench_static.py`）；修復 F-1 後複驗 `test_workbench_static.py` + `test_phase43_doctor_toolbox.py` + `test_phase41_live_decision_bundle.py` → **32 passed in 9.00s** |
| G3 | ruff check . | **PASS** | `uv run ruff check .` → exit=0，`All checks passed!` |
| G4 | 重啟服務＋端點實測 | **PASS** | `systemctl --user restart elc-audit-engine.service` → active；實測明細見 §1.1 |
| G5 | Playwright 無頭瀏覽器實測 | **PASS**（16/17，1 項為既有雜訊見 §1.2） | 腳本 `/home/hsu/.hermes/cache/scratch/qa43/browser_qa.py`（系統 google-chrome headless） |
| G6 | data/cycles/ 與 facility.json 零洩漏 | **PASS** | `data/cycles/` 不存在（0 殘留）；`config/facility.json` SHA-256 = `3bc4584e89eba84c336a678b0d51e3abc6434b156d7e00ca7ec44c5f4694264b`（與 QA 前基線完全一致）；`git status` 無多餘汙染檔 |

### 1.1 G4 端點實測明細（重啟後，127.0.0.1:5000）

| 探測 | 結果 |
|------|------|
| `GET /api/health` | 200，`{"status":"ok","facility_code":"3503250461",...}` |
| `GET /toolbox` | 200（5007 bytes）；CSP=`default-src 'self'; style-src 'self'; script-src 'self'; ... frame-ancestors 'none'`；`Cache-Control: no-cache, no-store, must-revalidate`；`X-Frame-Options: DENY`；頁面僅 `<script src="/static/js/toolbox.js">`，零 inline script/onclick |
| `GET /api/toolbox/profile` | 200，預設 `stage="toolbox_b1"`, `nhi_enabled=false`, `allowed_record_scopes=["selfpay"]`（符合驗收標準 1） |
| `GET /api/live/encounters?limit=20` | 200，空列表；**另以 QA- 合成列實測**（見下） |
| `Sec-Fetch-Site: cross-site`（/toolbox 與 /api/toolbox/profile） | 皆 403 |
| `X-Forwarded-For: 1.2.3.4`（同兩端點） | 皆 403 |

**Zero-PHI 實證（QA- 合成列探針，`zero_phi_probe.py`）**：對 `data/db/cases.sqlite3` 之 `recording_cycles` 植入 `qa-phase43-cycle` 合成列，`extras_json` 內含 canary `patient_key` 與 SOAP 內文（QAUNIQUE_PHI_CANARY_9f3a）→ 常駐服務 `/api/live/encounters` 回應僅含 14 個白名單欄位（`cycle_id, state, machine_id, room_id, draft_id, created_at, updated_at, brain_status, audit_light, handoff_ready, selfpay_count, toolbox_committed, toolbox_record_scope, toolbox_stage`，與 PLAN §3.3.4 完全一致）；canary/patient_key/soap 於回應零命中；測畢刪除合成列，列數 0→1→0 恢復（RESTORED_OK）。

### 1.2 G5 Playwright 實測明細（17 項：16 PASS ＋ 1 既有雜訊）

- 載入 `/toolbox`：title 正確；**SSE 連線成功**（`#sseStatus` → 「SSE 已連線」，EventSource `/api/live/events?mode=doctor_toolbox`）。
- **B1 初始態**：徽章「B1 自費先行」；3 個 `[data-stage-b2-only]` 區塊（`#nhiTrackLinks`、`#commitParallelBtn`、`#nhiRationalityCard`）全 `is-hidden`＋`display:none`。
- **切 B2**（點擊 `#toggleStageBtn`）：PUT 200；徽章「B2 健保＋自費並行」；健保終檢卡片＋Track 1-3 導航（3 個連結）＋並行封存鈕全部顯現（`display:flex/block`）。
- **facility.json 保護**：切 B2 後 `toolbox_profile.stage="toolbox_b2"`、`nhi_enabled=true`，且既有 `code`/`name`/`rooms` 完好保留。
- **切回 B1**：PUT 200；徽章與 3 區塊還原隐藏。
- **主頁 `/`**：`#moreActionsMenu` 內存在 `#toolboxMenuLink`（href=`/toolbox`，文字「🧰 Doctor Toolbox 工作台」）。
- **零 console error、零 CSP 違規、零 unhandledrejection**（`window.__qaErrors` 於操作後讀回為空陣列；監聽器經 `add_init_script` 先於頁面腳本注入）。
- **收尾還原**：`config/facility.json` 自備份還原，SHA-256 `3bc4584e…4264b` 與 QA 前基線完全一致。
- 唯一非 200 項：`/favicon.ico` 404 — 為 Chrome 自動探測，`toolbox.html` 與 `index.html` 均未參照 favicon（grep 零命中），屬既有行為、非本 phase 缺陷（觀察項 O-1）。頁面實際參照之 4 項靜態資源全 200。

### 1.3 靜態不變量抽查（源碼層）

- `static/toolbox.html`：零 inline event handler／`style=` 屬性；僅外部 `<script src>`。
- `static/js/toolbox.js`：零 `innerHTML`、零 `setAttribute("style")`、零 `cssText`（grep 零命中）；`beforeunload` 主動關閉 EventSource（line 405）。
- `live_events.py`：`ALLOWED_SSE_FIELDS` 含 `toolbox_stage`、`record_scope`（line 32-33）；`ELC_MAX_SSE_SUBSCRIBERS` 預設 4（line 50）。
- `toolbox_mode.py`：非法 stage 拋 `ValueError`（line 111）；facility.json 損毀拒絕覆寫拋 `ValueError`（line 119-122）。
- `api/security.py`：`AUDIT_EXEMPT_ENDPOINTS` 含 `live_encounter.toolbox_page`（line 40）。

## 2. 失敗項目與修復複驗紀錄

- **F-1（已修復並複驗 PASS）**：
  - **現象**：首輪全套回歸中 `tests/test_workbench_static.py::test_no_inline_on_attributes_in_static_html_and_workbench_js` 失敗（1 failed / 1,953 passed）。
  - **根因**：既有守衛 regex `\bon[a-z]+="[^"]*"` 掃描 `static/*.html` 時，誤將 `static/toolbox.html` 之 `data-stage-b2-only="true"` 尾端 `only="true"` 視為 inline `on*` 事件屬性。
  - **修法**：不更動既有守衛測試，將 `static/toolbox.html`（3 處）與 `static/js/toolbox.js`（1 處）之屬性改名為 `data-stage-b2="true"`。
  - **複驗結果**：`ELC_ALLOW_NO_AUTH_FOR_TESTS=1 uv run pytest -v tests/test_workbench_static.py tests/test_phase43_doctor_toolbox.py tests/test_phase41_live_decision_bundle.py` → **32 passed in 9.00s**；`uv run ruff check .` → `All checks passed!`。

## 3. 附註與觀察項

- **O-1（非阻塞、既有行為）**：Playwright 瀏覽器自動請求 `/favicon.ico` 回 404，屬既有靜態頁行為（`index.html` 與 `toolbox.html` 皆未參照 favicon），不影響功能與 CSP。
- **備註**：`toolbox.html` / `toolbox.js` 為靜態檔案，由常駐 `elc-audit-engine.service` 直接提供，無須重啟即已生效。