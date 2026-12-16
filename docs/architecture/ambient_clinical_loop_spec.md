# Elcinsurrence × Doctor Toolbox：Track 4 + 5 無感自動化看診閉環與雙軌演進架構規格

> **文件版本**：v1.0（2026-12-16）
> **適用專案**：`Elcinsurrence`（Port 5000）、Windows HIS 懸浮小程式（`SoapVoice` / `ElcAgent`）、`Doctor Toolbox`
> **核心目標**：實現「錄音結束自動串接 Track 4（診間 SOAP）→ Track 5（照護計畫終檢／跨次交班本／臨床自費互補）」，並以**單一核心 API 契約**同時支撐「傳統 HIS 過渡期（模式 A）」與「Doctor Toolbox 健保＋自費全面並行（模式 B）」。

---

## 1. 產品演進路線與雙軌並行策略

```text
                        ┌──────────────────────────────────────────────┐
                        │   Elcinsurrence Core Engine (Single Core)    │
                        │  Track 1–3: 健保預審 / 抽樣 / 申復           │
                        │  Track 4:   VAD 錄音 → SenseVoice → SOAP     │
                        │  Track 5:   照護計畫終檢 / 交班本 / 自費互補 │
                        │  統一輸出:  Encounter Decision Bundle + SSE  │
                        └──────────────────────┬───────────────────────┘
                                               │
                 ┌─────────────────────────────┴─────────────────────────────┐
                 ▼                                                           ▼
  ┌─────────────────────────────────────────┐     ┌─────────────────────────────────────────┐
  │ 模式 A：傳統 HIS 診所（地端執行＋夜間災備）│     │ 模式 B：Doctor Toolbox 原生整合（終極形態）│
  ├─────────────────────────────────────────┤     ├─────────────────────────────────────────┤
  │ • 白天看診：100% 院內 LAN 離線運作       │     │ • 階段 B1：先導入自費項目／諮詢／照護追蹤 │
  │ • 前端介面：Windows HIS 懸浮疊加小程式   │     │ • 階段 B2：診所全面採用 Doctor Toolbox    │
  │ • 病歷回寫：agent-desktop UIA 3-Tier     │     │   → 健保＋自費於單一平台並行，免除 UIA 層 │
  │ • 雲端備份：每日夜間排程端對端加密備份   │     │ • 前端介面：Doctor Toolbox 內直接浮現卡片 │
  │   （避免硬碟損毀或病歷錯誤無法復原）     │     │ • 串接方式：REST API + SSE 訂閱           │
  └─────────────────────────────────────────┘     └─────────────────────────────────────────┘
```

### 關鍵設計原則
1. **Plan 段聚焦「日後照護計畫」，不越俎代庖開藥**：
   - Track 5 的輸入直接從 Track 4 語音 SOAP 的 **`P (Plan)` 段**抽取（照護計畫、追蹤項目、衛教重點、建議處置方向），搭配 `icd10` 與本院過敏／歷史紀錄。
   - **處方／計畫終檢**定位為「安全防呆與照護漏項提醒」（紅／黃／綠燈），開藥與醫囑判斷完全交由醫師本人決定，不強制爬抓傳統 HIS 藥單。
2. **單次事件驅動、零點擊自動執行**：
   - 錄音結束產出 SOAP 後，後端 `cycles/pipeline.py` **自動觸發一次** Track 5（處方／計畫終檢 → 跨次交班本 → 臨床自費互補），產出單一 `Encounter Decision Bundle` 並透過 SSE 推播。
   - 醫師微調 SOAP 後可視需要手動觸發 `rerun_brain`，預設全程零點擊。
3. **單一核心、雙介面解耦（零重工演進）**：
   - 模式 A 與模式 B 共用 **100% 相同的後端 API 與 JSON Schema**。
   - 當診所由模式 A 升級至全面採用 Doctor Toolbox（模式 B2，健保＋自費並行）時，只需切換前端入口，**核心引擎、資料模型與審核邏輯完全無縫沿用**。

---

## 2. 統一核心 API 契約（Encounter Decision Bundle）

所有前端（Windows HIS 懸浮小程式、Doctor Toolbox、以及網頁管理台 `127.0.0.1:5000`）一律對接以下 3 支統一端點：

### 2.1 即時事件串流（SSE）
`GET /api/live/events?workstation_id=<id>&mode=<his_overlay|doctor_toolbox>`
- 僅傳遞輕量狀態與 ID（**零 PHI 文本**，符合零個資外洩守則），前端收到事件後再拉取對應 Bundle：
  - `cycle_recording`：VAD 偵測到看診開始
  - `soap_ready`：`{ cycle_id, case_id, patient_key, visit_date }`
  - `brain_ready`：`{ cycle_id, case_id, audit_light: "GREEN"|"YELLOW"|"RED", handoff_ready: true, selfpay_count: N }`
  - `his_writeback_done`：`{ cycle_id, job_id, status: "SUCCESS"|"FALLBACK"|"FAILED" }`

### 2.2 單一彙整決策包（Read）
`GET /api/live/encounter/<cycle_id>/decision-bundle`
```json
{
  "status": "ok",
  "cycle_id": "CYC-20261216-001",
  "case_id": "SOAP-20261216-001",
  "patient_key": "F229871234",
  "visit_date": "2026-12-16",
  "deployment_mode": "his_overlay",
  "soap": {
    "s": "...",
    "o": "...",
    "a": "...",
    "p": "...",
    "icd10": ["M17.11", "I10"]
  },
  "care_plan_audit": {
    "audit_id": "AUD-...",
    "overall_light": "YELLOW",
    "extracted_care_plan": ["2 週後追蹤膝關節腫脹", "提醒避免過度負重"],
    "rule_findings": [
      { "severity": "WARN", "message": "病歷未記載疼痛評分 (VAS)，建議補充以利後續追蹤" }
    ]
  },
  "handoff": {
    "handoff_id": "HO-...",
    "summary_text": "...",
    "next_visit_checklist": ["複查膝關節活動度", "確認物理治療進展"]
  },
  "selfpay_companion": {
    "enabled": true,
    "clinic_catalog": [
      { "item_code": "SP-PRP-01", "name": "自體血小板關節注射 (PRP)", "rationale": "..." }
    ],
    "literature_non_formulary": [
      { "name": "非變性二型膠原蛋白 (UC-II)", "rationale": "..." }
    ]
  }
}
```

### 2.3 統一醫師操作回傳（Write / Dispatch）
`POST /api/live/encounter/<cycle_id>/action`
- 支援動作類型（`action`）：
  - `write_his_soap`（模式 A）：將微調後 SOAP（及可選之交班摘要）寫入 `BridgeQueue`（`HIS_PUSH`）由 Windows 端執行 UIA 回填。
  - `commit_toolbox_record`（模式 B）：直接標記並回寫至 Doctor Toolbox 健保／自費病歷與排程系統。
  - `audit_decision`：`accepted` / `overridden`（附 `override_reason`）。
  - `handoff_accept` / `handoff_crm_preschedule`（需 `crm_chart_no` Fail-Closed 檢核）。
  - `selfpay_feedback`：`item_key` + `accepted: true|false`。
  - `rerun_brain`：醫師修改 SOAP 後手動重跑一次 Track 5。

---

## 3. 模式 A：Windows 端 HIS 疊加小程式與夜間加密雲端備份

### 3.1 Windows HIS 懸浮小程式（Overlay App）表現與寫入機制
1. **三態視覺設計（不遮擋、不搶焦點 `WS_EX_NOACTIVATE`）**：
   - **態 1｜待命／錄音中**：吸附於 HIS 視窗頂部或右側邊緣的極細膠囊條（顯示 VAD 錄音呼吸燈與計時）。
   - **態 2｜背景算完自動浮現**：
     - 🟢 **綠燈**：膠囊轉綠並微閃「SOAP＋交班已就緒」，不強彈大窗打斷看診。
     - 🟡/🔴 **黃／紅燈**：自動從側邊滑出半透明浮動小卡，優先顯示 1–2 條照護計畫安全提醒。
   - **態 3｜展開預覽與一鍵寫入**：
     - 顯示精簡 S/O/A/P（可微調）＋ 交班摘要勾選框（是否同步寫入 HIS 備忘欄）＋ 底部主按鈕 **「✅ 寫入 HIS 病歷」**。
2. **HIS SOAP 寫入三層防呆（`agent-desktop` UIA）**：
   - **Tier 1（預設）**：UIA `ValuePattern` 依院所 HIS 設定檔（展望／耀聖／佲格／志氏）靜默寫入並 Observe–Act–Verify 校驗。
   - **Tier 2（備援）**：聚焦欄位 → 剪貼簿貼上 → 自動還原醫師原本剪貼簿。
   - **Tier 3（兜底）**：若 HIS 控制項不可寫，立即切換「分段單鍵複製卡（S / O / A / P / 交班）」，確保病歷零遺失。

### 3.2 夜間加密雲端災備（Nightly Encrypted Cloud Backup）
- **定位**：解決「白天絕不上雲（零延遲、零斷網風險），但硬碟損毀或病歷錯誤時必須可完整復原」的剛性需求。
- **排程**：透過既有 `deploy/elc-backup.timer`（每日離峰時段，例如 **02:00**）自動執行：
  1. **一致快照**：使用 SQLite Online Backup API（`.backup`）安全備份 `data/db/cases.sqlite3`，避免鎖庫或寫入撕裂；同步打包當日增量 `data/vault/` 與 `config/facility.json`。
  2. **地端端對端加密**：離開院內主機前，於本機使用**診所專屬金鑰（AES-256-GCM / `age` 或 `restic`）**完成加密並產出 `SHA-256` 校驗碼——雲端儲存端僅見密文，無金鑰無法解密任何病歷 PHI。
  3. **分層留存與還原演練**：地端保留 7 天滾動快照、雲端保留 30–90 天版本歷史，並提供單鍵 CLI 還原指令與還原完整性檢核。

---

## 4. 模式 B：Doctor Toolbox 健保＋自費並行演進

| 階段 | 範圍與功能 | 與模式 A 的關係 |
| :--- | :--- | :--- |
| **階段 B1（自費先行）** | Doctor Toolbox 直接訂閱 `/api/live/events` 與 `decision-bundle`，優先呈現自費諮詢 SOAP、照護計畫交班本、自費白名單與 CRM 追蹤排程。 | 可與傳統 HIS（模式 A）並存；健保留地端、自費走 Doctor Toolbox，以去識別化 `crm_chart_no` 隔離。 |
| **階段 B2（全面採用 Doctor Toolbox）** | 診所全面導入 Doctor Toolbox 後，開啟功能旗標（`nhi_enabled: true`），在同一介面內同時處理**健保門診 SOAP、照護終檢、Track 1–3 健保預審／抽樣／申復，以及自費經營與 CRM 追蹤**。 | **完全取代模式 A**，不再需要 Windows HIS 疊加小程式與 UIA 寫入層；既有後端核心與 API 契約零改寫沿用。 |

---

## 5. 建議後續實作優先順序（Roadmap）

1. **Phase 41（核心自動化層）**：在 `Elcinsurrence` 實作 `cycles/pipeline.py` 完成 SOAP 後自動觸發 Track 5，並暴露 `GET /api/live/events`、`GET /api/live/encounter/<cycle_id>/decision-bundle`、`POST /api/live/encounter/<cycle_id>/action`（模式 A 與模式 B 同時受惠）。
2. **Phase 42（地端災備與 Windows 懸浮端）**：強化 `deploy/elc-backup.*` 夜間端對端加密雲端備份；將 Windows 懸浮小程式接上 Phase 41 的 SSE 與單鍵寫入 HIS 閉環。
3. **Phase 43（Doctor Toolbox 原生整合）**：於 Doctor Toolbox 接入同一套 `Decision Bundle + SSE`（先開自費 B1，再平滑開啟健保＋自費並行 B2）。
