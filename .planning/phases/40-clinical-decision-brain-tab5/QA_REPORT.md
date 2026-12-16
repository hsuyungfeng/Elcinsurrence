# Phase 40 QA 報告 — 臨床決策大腦 Tab 5 整合與舊版 /clinic-assist 清理

> **Tester**：Hermes（w8 派工，Planner w8:p2）｜**日期**：2026-12-16
> **受測版本**：HEAD `1e0de0d6d09f1dd3c76e7e7bcac7e7ed57b0db74` ＋ Executor 未提交工作樹變更（git status 如派工時所述）
> **驗收基準**：`.planning/phases/40-clinical-decision-brain-tab5/40-PLAN.md` §4

## 總結論

**複驗 PASS（F-1 已修復；2026-12-16 第二輪）**：F-1 上下文帶入死代碼已修復並經瀏覽器實測通過；ruff 全過；Phase 40 新測試檔 3 passed。前輪 3 個 pytest 失敗（F-2）經 Planner 裁定歸屬獨立 backlog，不於本 phase 處理。殘留 1 項非阻塞觀察（F-3：第 4 軌診斷碼／處方醫令恆 0 筆，屬 API 資料形態落差）。

### 第一輪總結論（存查）

**FAIL（退回 Executor）**：Phase 40 範圍內 1 項阻擋缺陷（F-1 上下文帶入死代碼）；另有 3 個 pytest 失敗經干净 HEAD worktree 重現證實為**既存缺陷（F-2），非本 phase 引入**。pytest 原始數字：**3 failed, 1923 passed, 3 skipped, 1 deselected**（302.90s）。

## 逐項驗證表

| # | 驗收準則 | 結果 | 證據 |
| :-- | :--- | :--- | :--- |
| 1 | `ELC_ALLOW_NO_AUTH_FOR_TESTS=1 uv run pytest -q tests doc/tests` 全過、0 failed | （執行中） | — |
| 2 | `uv run ruff check .` 零警告零錯誤 | **PASS** | `All checks passed!`，exit 0 |
| 3a | 服務重啟後 `GET /api/health` 200 | **PASS** | `systemctl --user restart` 後 `is-active`＝active；health 200，body `{"status":"ok","service":"elc-audit-engine",...}` |
| 3b | `GET /clinic-assist` 404 | **PASS** | HTTP 404 |
| 3c | 舊版非 Phase 10 路由 404 | **PASS** | `GET /api/clinic-assist/pre-intakes` → 404 |
| 4a | 主工作台 5 個主分頁、`#tabMode5` 點擊切換至 `#workflow5View` | **PASS** | `.mode-switcher` 含 tabMode1–5；點擊後 `#workflow5View` display＝flex、`#tabMode5` class＝`mode-btn active` |
| 4b | 無 console error / CSP 違規 / 404 靜態資源 | **PASS**（1 項既有例外） | 注入 error/unhandledrejection/securitypolicyviolation/console.error 監聽器，全程零捕捉；11 個 resource 全 200，唯 `favicon.ico` 404（既有、與本 phase 無關） |
| 4c | 醫師模式／進階檢視切換 | **PASS** | 醫師模式：`body.doctor-mode`＝true，`#workflow5View .advanced-only`×3 display＝none；點 `#btnToggleDoctorMode` 切進階檢視：doctor-mode 移除、3 個 advanced-only 變 block、按鈕文字變「⚙️ 進階檢視」；再切回醫師模式還原 none |
| 4d | 第 4 軌／左側邊欄選取病患後第 5 分頁自動帶入上下文 | **FAIL（F-1，阻擋）** | 見下方失敗項清單 |
| 5 | Phase 10 七支 API 路由存在且運作 | **PASS** | rationality/audit、handoffs/generate、handoffs/patient/\<key\>（200, `{"handoffs":[],"status":"ok"}`）、selfpay/companion（200）、feedback、decision、dispatch 全數註冊；壞輸入回白話 400/404，零 500、零 traceback |

## 失敗項清單

### F-1（阻擋｜高）：病患上下文自動帶入為死代碼，第 5 分頁永遠顯示「尚未選取病患」

- **位置**：`static/js/workbench.js:544-551`（`switchWorkflowMode("brain")` 分支）
- **根因**：該分支以 `if (window.ClinicalBrain && typeof currentCase !== 'undefined' && currentCase)` 為守門並呼叫 `window.ClinicalBrain.setContext(...)`，但 **`currentCase` 這個identifier 全代碼庫（static/、src/ 之 .js/.html/.py）零宣告、零賦值**（`grep -rn "currentCase" static/ src/` 僅命中 workbench.js:544-551 自身）。`typeof currentCase` 恆為 `'undefined'` → `setContext` 恆不被呼叫。
- **旁證**：實際帶入病患狀態的變數是 `currentSelectedCase`（workbench.js:146 宣告，僅第 2 軌抽樣軌於 1712 行賦值）；SOAP 軌選病患走 `selectSoapHistoricalEncounter()`（workbench.js:807），其內零 `ClinicalBrain`/`setContext` 引用。`clinical_brain.js` 也無任何 CustomEvent listener 可接收選取事件。
- **重現步驟**：浏览器開 `http://127.0.0.1:5000/` → 點第 4 軌 → 左側 `#caseList` 點任一病患（如 #1）→ 點 `#tabMode5` → 上下文條顯示「尚未選取病患」，未帶入 patient_key／visit_date／SOAP／診斷碼／處方醫令。（本次 QA 實測重現，重複 2 次結果一致）
- **影響**：PLAN §1 決策 3 與 §4 驗收準則「從第 4 軌或左側邊欄選取病患後，第 5 分頁自動帶入病患上下文」未達成；第 5 軌所有操作（處方終檢、交班本、自費建議）需病患上下文，等於主流程不可用。
- **修法建議**：於 `selectSoapHistoricalEncounter()`（及第 1–3 軌案件選取點）呼叫 `window.ClinicalBrain?.setContext({...})` 帶入 `patient_key/visit_date/soap/diagnoses/proposed_orders`；或將 workbench.js:544 的守門改讀真實狀態變數。新增測試斷言「選取病患後切 Tab5，上下文條顯示病患摘要」以避免同義反覆測試再次掩護。
- **註**：新測試檔 `tests/test_clinic_assist_brain_tab5.py` 僅覆蓋 404 守衛、index 結構與 6 支 API 端點，未涵蓋上下文帶入 — 與死代碼未被測試捕捉的事實一致。

## 第二輪複驗（2026-12-16，F-1 修復驗證）

> **受測版本**：HEAD `1e0de0d` ＋ Executor 修復後工作樹（`workbench.js` 新增 `lastSelectedClinicalContext`／`syncClinicalBrainContext`，6 個選案呼叫點：846/1018/1734/2557/2677/2705；brain 分支 551-552 改讀 `lastSelectedClinicalContext`）

| # | 複驗項目 | 結果 | 證據 |
| :-- | :--- | :--- | :--- |
| R1 | 服務重啟後 `/api/health` 200 | **PASS** | `systemctl --user restart` 後 health 200 |
| R2 | 第 4 軌選病患 → 切 `#tabMode5` 上下文正確帶入 | **PASS** | 點 `#caseList` 病患 #1 → 切 Tab5：上下文條顯示「已帶入第 4 軌門診病歷 病患識別：F229871234｜診斷碼 0 筆｜處方醫令 0 筆 看診日期…」，不再顯示「尚未選取病患」 |
| R3 | 停留 Tab5 點左側病患即時更新、不跳回第 4 軌 | **PASS** | 點病患 #2：上下文條即時變為「病患識別：A123456789」；`#workflow5View` 仍 display=flex、`#tabMode5` active、`#workflow4View` display=none、`#tabMode4` 非 active |
| R4 | 零 console error / CSP 違規 | **PASS** | error/unhandledrejection/securitypolicyviolation/console.error 監聽器全程零捕捉（R2、R3 兩輪操作） |
| R5 | `pytest -q --no-cov tests/test_clinic_assist_brain_tab5.py` | **PASS** | 3 passed in 0.95s（新斷言：workbench.js 含 `lastSelectedClinicalContext`／`syncClinicalBrainContext` 字串守衛，屬靜態存在性檢查，非行為斷言） |
| R6 | `uv run ruff check .` | **PASS** | All checks passed! |

### F-1 修復判定：**已修復（PASS）**

死代碼守門（`typeof currentCase`）已移除，改為 `syncClinicalBrainContext(ctx)`（守門 `ctx.patient_key`）寫入 `lastSelectedClinicalContext` 並立即呼叫 `window.ClinicalBrain?.setContext?.(ctx)`；第 4 軌 `selectSoapHistoricalEncounter`（846）與第 1–3 軌選案點（1018/1734/2557/2677/2705）皆接通。瀏覽器實測 R2/R3 為權威證據。

### F-3（非阻塞觀察｜中）：第 4 軌帶入的診斷碼／處方醫令恆為 0 筆

- **位置**：`static/js/workbench.js:851-852`（及 1023-1024 同模式）
- **現象**：上下文條顯示「診斷碼 0 筆｜處方醫令 0 筆」。
- **根因**：映射讀 `enc.diagnoses`／`enc.proposed_orders || enc.orders`，但 `/api/soap/patients` 回傳的 encounter 物件實際欄位為 `case_id, files, files_count, icd10, icd10_title, soap, vault_files, vault_key, visit_date` — **無 diagnoses／orders 陣列**（診斷僅有字串 `icd10`）。PLAN §1 決策 3 要求帶入「診斷碼（diagnoses）與處方醫令（proposed_orders）」，此路徑實際恆空。
- **建議**：由 Planner 裁定 — (a) 映射 `enc.icd10`/`icd10_title` 為單筆診斷，或 (b) 擴充 `/api/soap/patients` 回傳結構化欄位。不阻塞本次複驗準則（R2 僅要求病患摘要正確帶入）。

### 第一輪項目狀態更新

- 4d（上下文帶入）：FAIL → **PASS（本輪 R2/R3 修復驗證）**
- F-2（doc/tests 3 失敗）：Planner 已裁定歸屬獨立 backlog，不於本 phase 處理；本轮未重跑全套（僅跑指定測試檔）。

## 附註（非阻塞觀察項）

- F-4（低）：`favicon.ico` 404 — 既有現象，非本 phase 引入。
- 上下文條的「看診日期選擇器」存在且可渲染；第一輪因 F-1 無病患可帶入而未驗證日期連動，本輪 R2 已確認上下文條完整渲染（含看診日期欄）。

## 收尾

- QA 產物全落 `~/.hermes/cache/scratch/phase40_qa/`，repo 零污染（未修改任何程式碼）。