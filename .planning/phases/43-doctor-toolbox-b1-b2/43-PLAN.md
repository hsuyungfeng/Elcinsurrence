# Phase 43 實作計畫：Doctor Toolbox 串接 Decision Bundle ＋ SSE API（階段 B1 自費先行 → 階段 B2 健保＋自費並行）

> **版本**：v1.3（2026-12-16，定稿：已於真實 `create_app()` 行程內實測驗證 `src.__path__` 擴充方案，徹底解決 `src.clinic_assist` 匯入撞名問題）
> **目標儲存庫**：`/home/hsu/Desktop/Elcinsurrence`
> **前置依賴**：Phase 41（Commit `a0cfc7d`）、Phase 42（Commit `360fd14`）
> **參考架構**：[ambient_clinical_loop_spec.md](../../../docs/architecture/ambient_clinical_loop_spec.md) §1、§2、§4

---

## 1. 目標與架構定位（Scope）

依 `src/elc_audit_engine/api/security.py` 的安全邊界（院內 LAN 信任、嚴格 CSP `default-src 'self'; style-src 'self'; script-src 'self'`、`frame-ancestors 'none'`、禁止 `X-Forwarded-For` 反向代理與跨站讀取 `Sec-Fetch-Site: cross-site`），本階段於 `Elcinsurrence` 提供**同源原生 Doctor Toolbox 工作台（`/toolbox`）與後端階段演進引擎**，並同步修正 Phase 41 `decision_bundle.py` / `live_encounter.py` 對接兄弟 repo `ClinicAssist` 的真實模組路徑與 keyword-only 簽章：

1. **階段 B1（自費先行，`stage="toolbox_b1"`, `nhi_enabled=False`）**：
   - 可與傳統 HIS（模式 A）並存；Doctor Toolbox 工作台聚焦於**自費諮詢 SOAP 摘要、跨次照護交班本、自費白名單＋文獻互補建議、CRM 追蹤排程（以去識別化 `crm_chart_no` 隔離）**，以及 `commit_toolbox_record(record_scope="selfpay")` 封存。
   - 嚴格 Fail-Closed：在 B1 階段隱藏健保終檢／健保申報導航，且後端拒絕 `record_scope="nhi"` 或 `"parallel"`（回傳 HTTP 400）。

2. **階段 B2（全面採用 Doctor Toolbox：健保＋自費並行，`stage="toolbox_b2"`, `nhi_enabled=True`）**：
   - 診所全面導入 Doctor Toolbox 後，單鍵切換開啟 `toolbox_b2`（`nhi_enabled=True`），在同一工作台內平滑展開：
     - **健保照護計畫終檢卡片**（紅／黃／綠燈、規則與 AI 提醒、採納修正／維持原處方 `audit_decision`）
     - **健保＋自費並行封存**（`commit_toolbox_record(record_scope="parallel")` 或 `"nhi"`，不經 Windows UIA 層）
     - **Track 1–3 健保預審／抽樣／申復快速切換列**（直連 `/` 主工作台）

---

## 2. 安全與架構不變量（Invariants）

1. **嚴格同源與 CSP 合規**：
   - **絕不弱化** `src/elc_audit_engine/api/security.py` 或 `lan_trust.py`（維持 `X-Forwarded-For` 拒絕、跨站 403 與嚴格 CSP）。
   - `static/toolbox.html`、`static/css/toolbox.css`、`static/js/toolbox.js` 嚴禁任何 inline `<script>`、inline `style=`、inline event handler（如 `onclick=`）、`element.setAttribute("style", ...)` 或 `element.style.cssText = ...`；動態顯示一律透過 CSS class（如 `.is-hidden`）與 DOM API（`createElement` / `textContent`）控制，嚴禁將病歷文字寫入 `innerHTML`。
2. **Zero PHI**：
   - SSE 事件流（`ALLOWED_SSE_FIELDS`）、`GET /api/toolbox/profile`、`GET /api/live/encounters` 列表 API 與 `access.log` **嚴禁包含病患姓名、身分證字號、`patient_key` 或 SOAP 內文**。
   - 單一循環的完整 SOAP／交班／自費建議僅於點選特定 `cycle_id` 後經同源 `GET /api/live/encounter/<cycle_id>/decision-bundle` 載入。
3. **Fail-Closed 階段守門與設定保護**：
   - 當 `nhi_enabled=False`（`toolbox_b1` 或 `his_overlay`）時，`commit_toolbox_record` 若收到 `record_scope` 為 `"nhi"` 或 `"parallel"` 一律回傳 HTTP 400。
   - `save_toolbox_profile` 讀取現有 `facility.json` 若檔案存在但 JSON 解析失敗，**必須拋出 `ValueError` 拒絕寫入**（絕不回傳 `{}` 覆蓋掉既有的 `code`/`name`/`rooms`）；僅於檔案不存在時才以 `{}` 起步。
4. **SSE 連線名額保護**：
   - 伺服器預設 `ELC_MAX_SSE_SUBSCRIBERS=4`；`toolbox.js` 於 `window.addEventListener("beforeunload", ...)` 主動關閉 `EventSource` 釋放名額，且遇到斷線／`SSE_BUSY` 時採有限退避重試並顯示「即時串流暫忙，可手動重整」提示，不無限高頻重連。

---

## 3. 詳細實作設計

### 3.0 修復 Phase 41 ClinicAssist 匯入路徑與 keyword-only 簽章（真實 `create_app()` 行程驗證）

`api/routes/clinic_assist.py:18-23` 既有實作為 `_get_clinic_assist_root()` 搭配 `sys.path.insert(0, ca_root)`；但在 `Elcinsurrence` 實際執行（`create_app()` 行程）中，頂層 `src` 為 PEP 420 Namespace Package（`sys.modules["src"].__path__` 僅含 `Elcinsurrence/src`），且 `ClinicAssist/src/clinic_assist/__init__.py:3-6` 無條件以 `from src.clinic_assist...` 匯入。

本階段於 `src/elc_audit_engine/cycles/decision_bundle.py` **新設**共用 helper `_ensure_clinic_assist_on_path() -> Optional[Path]`（供 `decision_bundle.py` 與 `live_encounter.py` 共用，**不清除 `sys.modules["src"]`**、對既有模組零副作用，已於真實 `create_app()` 行程實測通過）：
- 讀取 `CLINIC_ASSIST_ROOT`（預設 `/home/hsu/Desktop/ClinicAssist`），檢查 `ca_src = ca_root / "src"` 是否存在；不存在時回傳 `None`（不改 `sys.path` 與 `src.__path__`，讓後續匯入正常觸發 `ImportError` → `degraded` / 503）。
- 若存在：
  1. 將 `str(ca_root)` 與 `str(ca_src)` 確保存在於 `sys.path`（若不在則 `insert(0, ...)`）。
  2. 檢查已載入之 `src_mod = sys.modules.get("src")`：若存在且具 `__path__`，且 `str(ca_src)` 尚未在 `src_mod.__path__`，則呼叫 `src_mod.__path__.append(str(ca_src))`。
- 統一以 `from src.clinic_assist.<module> import ...` 匯入真實模組：
  1. **`src/elc_audit_engine/cycles/decision_bundle.py`（`_default_engine_runner`）**：
     - 先呼叫 `_ensure_clinic_assist_on_path()`，再匯入：
       - `from src.clinic_assist.clinical_snapshot import build_clinical_snapshot`
       - `from src.clinic_assist.rationality_auditor import audit_prescription_rationality`
       - `from src.clinic_assist.handoff_engine import generate_handoff_sheet`
       - `from src.clinic_assist.selfpay_analyzer import recommend_clinical_selfpay_companion`
  2. **`src/elc_audit_engine/api/routes/live_encounter.py`（三個 ClinicAssist Action Handler）**：
     - `_handle_audit_decision`：
       - 呼叫 `_ensure_clinic_assist_on_path()`，匯入 `from src.clinic_assist.clinic_config import get_default_clinic_id` 與 `from src.clinic_assist.rationality_auditor import record_rationality_decision`。
       - 以 keyword-only 呼叫：
         ```python
         record_rationality_decision(
             conn=conn,
             audit_id=str(audit_id),
             decision=decision,
             override_reason=body.get("override_reason") or body.get("reason"),
             clinic_id=str(body.get("clinic_id") or get_default_clinic_id()),
         )
         ```
       - 捕捉 `KeyError` 回傳 `ApiError("找不到該 audit_id", status=404)`。
     - `_handle_handoff_action`：
       - 呼叫 `_ensure_clinic_assist_on_path()`，匯入 `from src.clinic_assist.clinic_config import get_default_clinic_id`、`from src.clinic_assist.handoff_engine import record_handoff_acceptance, dispatch_handoff_to_crm_outbox`、`from src.clinic_assist.sync_repo import OutboxConflictError`。
       - 驗證 `handoff_id` 必填（缺回 400）；若 `patient_key` 未傳入，依序自 `clinic_assist_handoffs` 表或 `load_cycle_decision_bundle(store, cycle_id)` 查詢，仍缺則回 400。
       - `action == "handoff_accept"`：呼叫 `record_handoff_acceptance(conn=conn, handoff_id=handoff_id, patient_key=patient_key, accepted=bool(body.get("accepted", True)), clinic_id=clinic_id)`。
       - `action == "handoff_crm_preschedule"`：驗證 `crm_chart_no` 必填（缺回 400），呼叫 `dispatch_handoff_to_crm_outbox(conn=conn, handoff_id=handoff_id, patient_key=patient_key, clinic_id=clinic_id, crm_chart_no=crm_chart_no, lead_id=body.get("lead_id"), suggested_date=body.get("suggested_date"), dry_run=bool(body.get("dry_run", True)))`；**捕捉順序須先 `except OutboxConflictError`（→ 409，因 `OutboxConflictError` 為 `ValueError` 子類），再 `except ValueError`（→ 400）、`except KeyError`（→ 404）**。
     - `_handle_selfpay_feedback`：
       - 呼叫 `_ensure_clinic_assist_on_path()`，匯入 `from src.clinic_assist.clinic_config import get_default_clinic_id`、`from src.clinic_assist.selfpay_analyzer import record_selfpay_clinical_feedback`。
       - 驗證 `item_key` 必填（缺回 400）；`source_ref_id = str(body.get("source_ref_id") or cycle_id).strip()`。
       - `patient_key` 嚴格檢核：**絕不以 `source_ref_id`/`cycle_id` 作 fallback**；優先取 `body.get("patient_key")`，未傳入時從 `load_cycle_decision_bundle(store, cycle_id)` 取得合法 `patient_key`（不可為空或 `case_auto_*`），仍缺則回傳 `ApiError("selfpay_feedback 需要有效 patient_key", status=400)`。
       - 以 keyword-only 呼叫：
         ```python
         record_selfpay_clinical_feedback(
             conn=conn,
             item_key=item_key,
             patient_key=patient_key,
             accepted=bool(body.get("accepted", True)),
             source_ref_id=source_ref_id,
             clinic_id=str(body.get("clinic_id") or get_default_clinic_id()),
         )
         ```

### 3.1 新增 `src/elc_audit_engine/toolbox_mode.py`（模式 B 功能旗標與持久化模組）

- 合法階段常數：
  - `STAGE_HIS_OVERLAY = "his_overlay"`
  - `STAGE_TOOLBOX_B1 = "toolbox_b1"`
  - `STAGE_TOOLBOX_B2 = "toolbox_b2"`
  - `VALID_STAGES = frozenset({STAGE_HIS_OVERLAY, STAGE_TOOLBOX_B1, STAGE_TOOLBOX_B2})`
- `resolve_toolbox_profile(facility_cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]`：
  - 優先順序：環境變數 `ELC_TOOLBOX_STAGE`（合法值）> `facility_cfg["toolbox_profile"]["stage"]` > 預設 `STAGE_TOOLBOX_B1`。
  - `nhi_enabled`：環境變數 `ELC_TOOLBOX_NHI_ENABLED` 明示時套用（同步在 `toolbox_b1`/`toolbox_b2` 間對齊），否則 `stage == STAGE_TOOLBOX_B2` 為 `True`，其餘為 `False`。
  - 回傳 Zero-PHI 物件：
    - `stage`, `nhi_enabled`, `selfpay_enabled` (`True`), `his_overlay_required` (`stage == "his_overlay"`), `allowed_record_scopes` (`["selfpay"]` 或 `["selfpay", "nhi", "parallel"]`), `enabled_modules`。
- `load_toolbox_profile(facility_path: Optional[Path] = None) -> Dict[str, Any]`：
  - 動態讀取 `config.settings.FACILITY_CONFIG_PATH`（利於測試隔離）；缺檔或損毀時不崩潰，回傳預設 profile（`toolbox_b1`）。
- `save_toolbox_profile(stage: str, *, facility_path: Optional[Path] = None) -> Dict[str, Any]`：
  - 驗證 `stage in VALID_STAGES`（非法拋 `ValueError`）。
  - 若 `target_path.exists()`：讀取並解析 JSON，**若解析失敗或非 `dict` 則直接拋 `ValueError("facility.json 格式損毀，拒絕覆寫")`**，絕不以 `{}` 覆蓋既有院所設定。
  - 若不存在則從 `{}` 起步。
  - 更新 `current["toolbox_profile"] = {"stage": stage, "nhi_enabled": stage == STAGE_TOOLBOX_B2, "updated_at": _now_iso()}`，以 `.json.tmp` ＋ `os.replace` 原子寫入。

### 3.2 擴充 `src/elc_audit_engine/live_events.py`
- `ALLOWED_SSE_FIELDS` 新增 2 個純枚舉欄位（Zero-PHI）：`"toolbox_stage"`, `"record_scope"`。

### 3.3 擴充 `src/elc_audit_engine/api/routes/live_encounter.py` 與 `security.py`
1. `GET /toolbox`：回傳 `send_from_directory(current_app.static_folder, "toolbox.html")`（`Cache-Control: no-cache, no-store, must-revalidate`）；於 `api/security.py` 的 `AUDIT_EXEMPT_ENDPOINTS` 加入 `"live_encounter.toolbox_page"`。
2. `GET /api/toolbox/profile`：回傳 `{"status": "ok", "profile": load_toolbox_profile()}`（200）。
3. `PUT /api/toolbox/profile`：接受 `{"stage": ...}` 或 `{"nhi_enabled": true|false}`；非法值或 `facility.json` 損毀回 400/500（不靜默覆寫）；成功回傳 200 與最新 profile。
4. `GET /api/live/encounters?limit=20`（limit 夾緊 `1..50`）：
   - 查詢 `recording_cycles`（`ORDER BY updated_at DESC LIMIT ?`），解析 `extras_json` 摘要，僅回傳 Zero-PHI 欄位：`cycle_id`, `state`, `machine_id`, `room_id`, `draft_id`, `created_at`, `updated_at`, `brain_status`, `audit_light`, `handoff_ready`, `selfpay_count`, `toolbox_committed`, `toolbox_record_scope`, `toolbox_stage`。
   - **嚴禁回傳** `patient_key`、病患姓名、SOAP 內文或逐字稿。
5. 強化 `_handle_commit_toolbox_record`：
   - 支援 `record_scope`（預設 `"selfpay"`，合法 `{"selfpay", "nhi", "parallel"}`，非法回 400）、`actor`/`reviewer_id`、`crm_chart_no`、`selected_selfpay_items`、`include_handoff`。
   - 查詢 `profile = load_toolbox_profile()`：若 `record_scope not in profile["allowed_record_scopes"]` 拋 `ApiError(..., status=400)`。
   - 以 `merge_cycle_extras` 原子寫入並發佈 Zero-PHI SSE 事件 `toolbox_committed`（欄位：`cycle_id`, `machine_id`, `room_id`, `state`, `toolbox_stage`, `record_scope`）。

### 3.4 `toolbox.js` ↔ `POST /api/live/encounter/<cycle_id>/action` 完整 Payload 契約表

| Action | 前端 `toolbox.js` 送出欄位 | 後端檢核與行為 |
| :--- | :--- | :--- |
| `commit_toolbox_record` | `{ action: "commit_toolbox_record", record_scope: "selfpay"\|"nhi"\|"parallel", actor, crm_chart_no?, selected_selfpay_items?, include_handoff? }` | B1 拒絕 `nhi`/`parallel` (400)；B2 放行；原子寫入 `extras_json` 並推播 `toolbox_committed` SSE |
| `audit_decision` | `{ action: "audit_decision", audit_id, decision: "accepted"\|"overridden", override_reason? }` | 呼叫 `record_rationality_decision(conn=..., audit_id=..., decision=..., override_reason=..., clinic_id=...)`（404 若 `audit_id` 不存在） |
| `handoff_accept` | `{ action: "handoff_accept", handoff_id, patient_key?, accepted: true\|false }` | 呼叫 `record_handoff_acceptance(conn=..., handoff_id=..., patient_key=..., accepted=..., clinic_id=...)` |
| `handoff_crm_preschedule` | `{ action: "handoff_crm_preschedule", handoff_id, patient_key?, crm_chart_no, dry_run: true }` | `crm_chart_no` 必填 Fail-Closed (400)；呼叫 `dispatch_handoff_to_crm_outbox(...)`（409 衝突 / 404 不存在） |
| `selfpay_feedback` | `{ action: "selfpay_feedback", item_key, source_ref_id?, patient_key?, accepted: true\|false }` | `patient_key` 取自 body 或 `decision_bundle.patient_key`（缺則 400，絕不以 `source_ref_id` 替代）；`source_ref_id` 預設 `cycle_id`；呼叫 `record_selfpay_clinical_feedback(conn=..., item_key=..., patient_key=..., accepted=..., source_ref_id=..., clinic_id=...)` |
| `rerun_brain` | `{ action: "rerun_brain", soap? }` | 重新執行 `run_cycle_decision_brain` 並更新 Decision Bundle 與 `brain_ready` SSE |

### 3.5 同源 Doctor Toolbox 前端頁面與主工作台入口
- `static/toolbox.html`、`static/css/toolbox.css`、`static/js/toolbox.js`：
  - 嚴格 CSP 合規（零 inline script/style/handler、零 `setAttribute("style", ...)`、零 `innerHTML` 寫入資料）。
  - 訂閱同源 `EventSource("/api/live/events?mode=doctor_toolbox")`，於 `beforeunload` 主動關閉；遇到錯誤時退避並顯示手動重整提示。
  - 頂部提供階段徽章與 `B1 自費先行` ↔ `B2 健保＋自費並行` 切換按鈕，以 `.is-hidden` 控制 `data-stage-b2-only` 區塊（健保照護終檢卡片、健保＋自費並行封存鈕、Track 1–3 快速入口）。
  - 卡片渲染完全對齊 Phase 41/42 真實鍵（`soap`、`rationality.{overall_light,rule_findings,llm_findings,audit_id}`、`handoff.{handoff_id,today_procedures,future_plan,next_visit_checklist,red_flag_warnings}`、`selfpay.{catalog_recommendations,literature_recommendations,recommendations,items}`）。
- `static/index.html`：
  - 在既有 `div.dropdown-menu#moreActionsMenu` 內新增 `<a href="/toolbox" class="dropdown-item" id="toolboxMenuLink">🧰 Doctor Toolbox 工作台</a>`（對齊既有 `.dropdown-item` 類別）。

---

## 4. 檔案變更清單

| 檔案路徑 | 動作 | 說明 |
| :--- | :--- | :--- |
| `src/elc_audit_engine/toolbox_mode.py` | 新增 | 模式 B 功能旗標解析、`facility.json` 原子讀寫（壞檔拒覆寫） |
| `src/elc_audit_engine/live_events.py` | 修改 | `ALLOWED_SSE_FIELDS` 新增 `"toolbox_stage"`, `"record_scope"` |
| `src/elc_audit_engine/cycles/decision_bundle.py` | 修改 | 新設 `_ensure_clinic_assist_on_path()`（擴充 `sys.modules["src"].__path__` 與 `sys.path`，不清除 `sys.modules["src"]`）並修正 `_default_engine_runner` 匯入真實 `src.clinic_assist.*` 模組 |
| `src/elc_audit_engine/api/routes/live_encounter.py` | 修改 | 修復 3 個 ClinicAssist handler 匯入與 keyword-only 簽章（含 `OutboxConflictError` 先於 `ValueError`、`selfpay_feedback` 嚴格 `patient_key` 檢核）；新增 `GET /toolbox`、`GET/PUT /api/toolbox/profile`、`GET /api/live/encounters`；強化 `commit_toolbox_record` 階段守門與 `toolbox_committed` SSE |
| `src/elc_audit_engine/api/security.py` | 修改 | `AUDIT_EXEMPT_ENDPOINTS` 新增 `"live_encounter.toolbox_page"` |
| `static/toolbox.html` | 新增 | 同源 Doctor Toolbox 工作台 HTML（嚴格 CSP、零 inline） |
| `static/css/toolbox.css` | 新增 | Doctor Toolbox 樣式表（`.is-hidden` 控制 B1/B2 顯隱） |
| `static/js/toolbox.js` | 新增 | SSE 訂閱（含 `beforeunload` 關閉與降級）、Decision Bundle 渲染、B1↔B2 切換與統一 Action 互動（純 DOM API） |
| `static/index.html` | 修改 | `#moreActionsMenu` 內新增 `<a href="/toolbox" class="dropdown-item" id="toolboxMenuLink">` |
| `tests/test_phase41_live_decision_bundle.py` | 修改 | 更新第 234–236 行降級測試（同步封鎖 `src.clinic_assist`）與第 355–358 行 `handoff_crm_preschedule` mock 為真實 `src.clinic_assist.handoff_engine.dispatch_handoff_to_crm_outbox` |
| `tests/test_phase43_doctor_toolbox.py` | 新增 | 完整單元與整合測試（`autouse` 隔離 `DATA_DIR`、`cycles.store`、`FACILITY_CONFIG_PATH`、`ELC_TOOLBOX_*` 環境變數）：`toolbox_mode`（含壞 JSON 拒覆寫）、`GET/PUT /api/toolbox/profile`、`GET /api/live/encounters` Zero-PHI、`commit_toolbox_record` B1 拒 `nhi`/`parallel` (400) 與 B2 放行並推播 SSE、`selfpay_feedback` 缺 `patient_key` 回 400、真實 `create_app()` 行程內驗證 `src.clinic_assist.{handoff_engine,rationality_auditor,selfpay_analyzer}` 可匯入與 keyword-only 簽章驗證、`GET /toolbox` 與 CSP / 零 inline / 零 `setAttribute("style")` 靜態掃描 |

---

## 5. 驗收標準（Acceptance Criteria）

1. **階段 B1 → B2 演進與 Fail-Closed 守門**：
   - `GET /api/toolbox/profile` 預設回傳 `stage="toolbox_b1"`, `nhi_enabled=False`, `allowed_record_scopes=["selfpay"]`。
   - B1 模式下送出 `commit_toolbox_record` (`record_scope="nhi"` 或 `"parallel"`) 回傳 400；`record_scope="selfpay"` 回傳 200 並推播 Zero-PHI `toolbox_committed` SSE。
   - `PUT /api/toolbox/profile` 切至 `toolbox_b2` 後，`nhi_enabled=True`、既有 `facility.json` 之 `code`/`name`/`rooms` 完好保留，且 `record_scope="parallel"` 回傳 200；壞 JSON `facility.json` 拒絕覆寫。
2. **ClinicAssist 真實對接與簽章修復**：
   - `decision_bundle.py` 與 `live_encounter.py` 對接真實 `ClinicAssist` 模組（`rationality_auditor`、`handoff_engine`、`selfpay_analyzer`、`clinical_snapshot`），keyword-only 簽章 100% 吻合（在真實 `ClinicAssist` 環境下無 `ImportError`/`TypeError`）。
3. **Zero-PHI、同源 CSP 與瀏覽器實測**：
   - `GET /api/live/encounters` 摘要不含 `patient_key` 或 SOAP 內文；跨站 `Sec-Fetch-Site: cross-site` 與 `X-Forwarded-For` 仍回 403。
   - 服務重啟後無頭瀏覽器開啟 `http://127.0.0.1:5000/toolbox`：零 console error、零 CSP 違規、靜態資源全 200、SSE 連線成功、B1 ↔ B2 切換正確顯隱健保區塊；`/` 主工作台 `#moreActionsMenu` 正常出現 `#toolboxMenuLink`。
   - `uv run ruff check .` 與全套 `pytest` 零失敗，且零污染本機 `config/facility.json` 或 `data/cycles/`。
