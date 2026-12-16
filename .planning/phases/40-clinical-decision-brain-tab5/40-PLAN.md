# Phase 40 Plan — 臨床決策大腦整合為 Elcinsurrence 主工作台第 5 軌（Tab 5）並清理舊版 `/clinic-assist`

> **建立日期**：2026-12-16
> **狀態**：已核准執行中（已納入 PlanChecker `w8:p3` 修訂意見）
> **來源決策**：經 `/grill-me` 6 輪架構定案

---

## 1. 目標與設計決策總覽

將原先位於獨立頁面 `http://127.0.0.1:5000/clinic-assist` 的 **Phase 10 臨床決策大腦（處方終檢 / 跨次交班本 / 臨床自費互補）** 正式整合至 `Elcinsurrence` 主工作台（`http://127.0.0.1:5000/`），並徹底移除舊版 `/clinic-assist` 獨立頁面與非 Phase 10 冗餘路由，使診所醫師於單一工作台完成 5 軌臨床與健保流程。

### 已定案架構決策
1. **入口與導覽**：於 `static/index.html` 頂部 `.mode-switcher` 新增第 5 個主分頁 **`🧠 5. 臨床決策大腦`**（`#tabMode5` / `#workflow5View`），與 1–4 軌並列，共用左側病患清單與頂部工具列（醫師模式／進階檢視／全螢幕／更多）。
2. **舊頁與舊路由清理**：
   - 全面移除 `/clinic-assist` 獨立頁面與前端資產（`static/clinic_assist.html`、`static/js/clinic_assist.js`、`static/css/clinic_assist.css`）。
   - 精簡 `src/elc_audit_engine/api/routes/clinic_assist.py`，**刪除所有非 Phase 10 的舊路由**，僅保留 Phase 10 核心 7 支路由（6 支操作＋1 支歷史查詢）。
   - **資料庫安全守則**：`case_store/db.py` 既有的 `clinic_assist_*` SQLite schema 維持不動，**不做破壞性 `DROP TABLE`**。
   - **外部專案邊界**：`~/Desktop/ClinicAssist/` 套件原始碼不刪除（`rationality_auditor`、`handoff_engine`、`selfpay_analyzer`、`clinical_snapshot` 仍由此提供）。
3. **病患清單與上下文來源**：
   - 切換至第 5 分頁時，左側邊欄共用第 4 軌「診間即時 SOAP」的本機 `CaseStore` 病患／門診清單。
   - 若醫師先前已在第 1–4 軌選取某案件／病患，切換至第 5 分頁時自動帶入該病患的 `patient_key`、`visit_date`、SOAP（S/O/A/P）、診斷碼（`diagnoses`）與處方醫令（`proposed_orders`）作為上下文。
4. **外送對接與預留鉤子**：
   - **回寫 HIS 備忘欄**：維持既有 `handoffs/<handoff_id>/dispatch` (`action="his_writeback"`) → `agent-desktop` BridgeQueue。
   - **派送 CRM 追蹤排程**：維持既有 `handoffs/<handoff_id>/dispatch` (`action="crm_preschedule"`)，於交班本卡片內提供精簡的 `crm_chart_no`（假名病歷號）輸入欄以滿足 Fail-Closed 檢核。
   - **臨床自費白名單**：維持讀取本機 SQLite `clinic_assist_selfpay_catalog`，並於設定層預留 `DRTOOLBOX_API_BASE` 環境變數鉤子（選配、不強依賴）。
5. **現代醫療介面設計（Modern Web Guidance & Zero-XSS / Offline）**：
   - 採 **三卡結構化佈局**：
     - 卡片 A：**處方合理性終檢**（紅／黃／綠狀態燈號徽章、分級異常條列卡、採納修正／維持原處方與覆寫理由輸入）
     - 卡片 B：**跨次交班本**（人類可讀的結構化段落排版，而非原始 JSON；含生成、複製摘要、回寫 HIS、採納交班本、CRM 假名病歷號與派送追蹤排程）
     - 卡片 C：**臨床自費互補建議**（明確區分「本院白名單主力」與「非本院常備／文獻補充（≤ 2 項）」雙分群卡片，每項附「採納／略過」回饋按鈕並即時更新按鈕狀態）
   - **醫師模式 vs. 進階檢視**：醫師模式即完整顯示三大核心卡片與所有操作按鈕；切換至「進階檢視」才展開 `advanced-only` 區塊（原始 JSON 預覽、`audit_id` / `handoff_id` / `patient_key` 除錯識別碼）。
   - **安全與離線不變量**：100% 純 DOM 建構（嚴禁 `innerHTML`）、零 inline `<script>` / `onclick`（遵守既定 CSP 規範）、零外部 CDN 字型或圖示依賴、日誌零 PHI。

---

## 2. 檔案影響清單

### A. 後端路由精簡
| 檔案 | 變更內容 |
| :--- | :--- |
| `src/elc_audit_engine/api/routes/clinic_assist.py` | 移除 `/clinic-assist` 頁面路由與所有 Phase 1–9 舊 API（pre-intake, consult, selfpay/analyze, leads, sync/doctor-toolbox, sync/crm/*, outbox, purge, catalog/*, nhi6/health, learning/*）；**僅保留**以下 7 支 Phase 10 路由：<br>1. `POST /api/clinic-assist/rationality/audit`<br>2. `POST /api/clinic-assist/rationality/<audit_id>/decision`<br>3. `POST /api/clinic-assist/handoffs/generate`<br>4. `GET /api/clinic-assist/handoffs/patient/<patient_key>`<br>5. `POST /api/clinic-assist/handoffs/<handoff_id>/dispatch`<br>6. `POST /api/clinic-assist/selfpay/companion`<br>7. `POST /api/clinic-assist/selfpay/companion/feedback` |

### B. 前端整合與舊檔移除
| 檔案 | 變更內容 |
| :--- | :--- |
| `static/index.html` | 1. 頂部 `.mode-switcher` 新增 `#tabMode5`（`🧠 5. 臨床決策大腦`、`data-arg="brain"`）。<br>2. 新增 `#workflow5View` 容器：頂部病患上下文條（顯示目前選中病患摘要、看診日期選擇器、案件來源標記）＋三卡結構化主區域（處方終檢卡、跨次交班本卡、臨床自費互補卡）。<br>3. 於頁尾載入獨立模組 `/static/js/clinical_brain.js`（`defer`）。 |
| `static/js/clinical_brain.js`（新增） | 純 DOM 實作第 5 分頁完整互動邏輯：上下文同步（監聽當前選中病患／案件）、呼叫 6 支 Phase 10 API、狀態燈號渲染、人類可讀交班本渲染（含折疊 `advanced-only` raw JSON）、剪貼簿複製提示、CRM 假名病歷號 Fail-Closed 檢核與回饋按鈕狀態鎖定。 |
| `static/js/workbench.js` | 在 `switchWorkflowMode(mode)` 加入 `"brain"` 分支：切換 `#tabMode5` / `#workflow5View`、左側邊欄複用 SOAP 病患清單（**呼叫 `loadSoapPatientsList`，勿呼叫會啟動計時器的 `initSoapWorkbench`**），並在切換或點選病患時以防呆方式呼叫 `window.ClinicalBrain?.setContext(...)` 帶入當前案件之 `patient_key`、`visit_date`、`soap`、`diagnoses`、`proposed_orders`。 |
| `static/css/workbench.css` | 新增 `.brain-*` 樣式（響應式三卡格線、紅／黃／綠語意燈號、結構化交班本排版、白名單與文獻補充雙分群視覺標籤、焦點可及性與微動畫），對齊既有 `workbench.css` 變數與色彩系統。 |
| `static/clinic_assist.html`（刪除） | 移除舊版獨立頁面。 |
| `static/js/clinic_assist.js`（刪除） | 移除舊版獨立腳本。 |
| `static/css/clinic_assist.css`（刪除） | 移除舊版獨立樣式。 |

### C. 測試清理與新增
| 檔案 | 變更內容 |
| :--- | :--- |
| `tests/test_clinic_assist_api.py` 及 `tests/test_clinic_assist_phase2_api.py` ~ `phase8_api.py` | 移除對應已刪除舊路由之過時測試檔（共 9 檔中僅保留 Phase 10 相關斷言並遷移至新測試檔）。 |
| `tests/test_clinic_assist_brain_tab5.py`（新增，須以 `test_clinic_assist` 開頭以配合 `conftest` 自動略過機制） | 驗證：<br>1. `/clinic-assist` 與舊版非 Phase 10 路由均回 `404`。<br>2. Phase 10 的 7 支 API 端點（含 `rationality/audit` 傳入 `soap`/`diagnoses`/`proposed_orders`、`decision`、`handoffs/generate`、`handoffs/patient/<key>`、`dispatch`、`selfpay/companion` 與 `feedback`）全數運作正常且零 PHI 外洩。<br>3. `GET /` 包含 `#tabMode5`、`#workflow5View`、`/static/js/clinical_brain.js`，且無任何 inline event handler（符合 CSP）。 |

---

## 3. 實作步驟（供 Herdr Executor 依序執行）

1. **後端精簡**：備份確認後精簡 `src/elc_audit_engine/api/routes/clinic_assist.py`，保留 6 支 Phase 10 路由與共用 `_get_clinic_assist_root()`，移除未使用 import 與舊路由；確認 `ruff check` 通過。
2. **前端結構與樣式**：更新 `static/index.html` 與 `static/css/workbench.css`，建立 `#tabMode5` 與 `#workflow5View` 三卡現代醫療介面，嚴格維持 `advanced-only` 分級與純離線設計。
3. **前端互動與上下文橋接**：撰寫 `static/js/clinical_brain.js`（純 DOM、無 `innerHTML`），並在 `static/js/workbench.js` 接通 `switchWorkflowMode("brain")` 與 1–4 軌選中案件自動帶入邏輯。
4. **清理舊檔**：刪除 `static/clinic_assist.html`、`static/js/clinic_assist.js`、`static/css/clinic_assist.css` 與過時舊路由測試檔。
5. **補齊測試與驗證**：撰寫 `tests/test_clinical_brain_tab5.py`，完成單元與整合測試。

---

## 4. 驗收標準（供 Herdr Tester 驗證）

- [ ] `ELC_ALLOW_NO_AUTH_FOR_TESTS=1 uv run pytest -q tests doc/tests` 全數通過，0 failed。
- [ ] `uv run ruff check .` 零警告、零錯誤。
- [ ] `GET /clinic-assist` 回傳 `404`；舊版 `/api/clinic-assist/pre-intakes` 等非 Phase 10 路由回傳 `404`。
- [ ] 瀏覽器實測 `http://127.0.0.1:5000/`：
  - 頂部顯示 5 個主分頁，點擊 `🧠 5. 臨床決策大腦` 正常切換且無 console error / CSP 違規。
  - 從第 4 軌或左側邊欄選取病患後，第 5 分頁自動帶入病患上下文。
  - 三大卡片所有按鈕（處方終檢／採納修正／維持原處方、生成交班本／複製摘要／回寫 HIS／採納交班本／CRM 派送、臨床自費建議／採納／略過）皆可正常運作並顯示清晰狀態回饋。
  - 醫師模式下隱藏 raw JSON 與除錯 ID；切換「進階檢視」後正確展開。
- [ ] 本機服務 `systemctl --user restart elc-audit-engine.service` 後 `GET /api/health` 回傳 `{"status":"ok"}`。

---

## 5. Herdr 團隊分工規劃

依 `Elcinsurrence/AGENTs.md` §4 標準協作流：
1. **Planner（本視窗 `w8:p2`）**：已完成 `/grill-me` 訪談與 `40-PLAN.md` 撰寫，待使用者確認。
2. **Executor（`agy`）**：依 `40-PLAN.md` 逐項實作，不自行擴大範圍、不自行 commit，完工後主動回報至 `w8:p2`。
3. **Tester（`Hermes`）**：執行完整 `pytest`、`ruff check .` 與瀏覽器 Console／CSP 實測，回報原始結果至 `w8:p2`。
4. **Final Check & Commit**：核對所有測試數字與 diff，經使用者確認後再提交。
