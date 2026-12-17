# Phase 44 QA 獨立驗證報告（Audit Log PHI Redaction — Backlog O-1）

> **Tester**：Hermes（w8:p3 QA）｜**驗收日期**：2026-12-17
> **受測版本**：HEAD `fe4bbbe7e4573c4abcb9b3c5ed061150b153845d` ＋ 未提交工作樹（Phase 44 實作：5 修改檔＋2 新檔，與 44-PLAN.md §4 檔案清單一致；無 EXECUTION_REPORT.md，以 PLAN v1.3 為驗收基準）
> **驗收準則來源**：`44-PLAN.md` §5（v1.3）＋ Planner 派工任務書（w8:p2）
> **Zero-PHI 紀律**：本報告全程未輸出任何真實 ID 明文；探測一律使用合成假 ID（`A123456789-2612`，格式命中、檢查碼不成立之 fixture）。

---

## 總結論：**MISSION COMPLETE (PASS)** — 全部驗收門（G1／G2／G2b／G3／G3b／G4／G4b／G4c／G5／G5b／G5c／G5d／G6／G7／G8）實測通過，無失敗項；另列 2 項非阻塞觀察項（O-1、O-2）。

---

## 一、逐項驗收表

| # | 驗收項 | 實測命令／方法 | 結果 | 判定 |
| :-- | :--- | :--- | :--- | :--- |
| G1 | 單檔測試（3 檔） | `ELC_ALLOW_NO_AUTH_FOR_TESTS=*** uv run pytest -v --no-cov tests/test_audit_log.py tests/test_phase44_audit_phi_redaction.py tests/test_phase29_soap_review_api.py` | **104 passed in 7.03s**，exit=0，零 skip | **PASS** |
| G2 | 全套回歸 | `ELC_ALLOW_NO_AUTH_FOR_TESTS=*** uv run pytest -q tests doc/tests --no-cov`（背景執行，輸出落檔 `~/.hermes/cache/scratch/qa44/g2_regression.txt`） | **1963 passed, 3 skipped, 1 deselected, 0 failed**，360.68s，exit=0 | **PASS** |
| G2b | ruff | `uv run ruff check .` | `All checks passed!`，exit=0 | **PASS** |
| G3 | 安全停機清理時序 | `systemctl --user stop` → `sanitize-file data/audit/access.log logs/access.log` → `systemctl --user start` | stop 後 `is-active`=inactive；pass1 脫敏 **1,761 行**（data/audit/access.log，lines_total=92,311）＋ **52 行**（logs/access.log，lines_total=71,025），tokens_redacted 同數；重啟後 `is-active`=active | **PASS** |
| G3b | 清理冪等性 | 同指令第二次執行 | 兩檔皆 `lines_redacted=0, tokens_redacted=0`，exit=0 | **PASS** |
| G4 | 清理後殘留掃描（產品正則） | Python `re`：`(?<![A-Za-z0-9])[A-Za-z][1289]\d{8}(?![A-Za-z0-9])`（PLAN §3.1 定義之 `_ROC_ID_RE`）全檔掃描 | `data/audit/access.log` **0 命中**；`logs/access.log` **0 命中** | **PASS** |
| G4b | 殘留掃描（裸 grep 對比） | `grep -cE '[A-Za-z][1289][0-9]{8}'`（無 lookaround） | data/audit/access.log 1,073 命中、logs/access.log 0 命中 — 逐筆抽樣確認全部為 `HIS-<32hex>` session token 十六進位字串**內嵌片段**（如 `…be81/c993164749…`），非獨立 ID；產品正則（含 lookaround）為 0，見 G4 | **PASS**（附觀察項 O-1） |
| G4c | 金鑰檔權限與分離 | `stat -c '%a %U %n' ~/.config/elc-audit-engine/audit-redaction.key`；`ls -ld` 對比 `data/audit/` | `600 hsu /home/hsu/.config/elc-audit-engine/audit-redaction.key`；金鑰目錄與 `data/audit/` 完全分離 | **PASS** |
| G5 | 實機防堵：健康檢查 | `curl /api/health` | **200** | **PASS** |
| G5b | 實機防堵：合成假 ID 請求 | `curl http://127.0.0.1:5000/api/vault/A123456789-2612` | HTTP 200；`data/audit/access.log` 新增 1 行、`logs/access.log` 新增 2 行（含健康檢查行），新行皆無明文 `A123456789` | **PASS** |
| G5c | 實機防堵：脫敏格式 | 檢查新行內容（僅印計數／token） | 兩日誌新行皆含 `redacted:9568ad64065c`（**12-hex，同一金鑰跨 record_access 與 SanitizingGunicornLogger 一致**）＋同段後綴 `-2612` 完整保留（符合 PLAN §3.1「僅替換 ID 子字串」設計）；全檔 `A123456789` 出現次數：兩檔皆 **0** | **PASS** |
| G5d | data/cycles 零洩漏 | `os.walk` 計數 | `data/cycles` 目錄**不存在**（零殘留） | **PASS** |
| G6 | 程式碼層核對（PLAN §3 點名符號逐項 grep） | `grep -n` | `api/security.py` 4 處 warning 日誌（:87/:97/:113/:124）皆經 `audit_log.sanitize_audit_path(request.path)`；`deploy/gunicorn.conf.py:40` 設 `logger_class = "elc_audit_engine.gunicorn_logging.SanitizingGunicornLogger"`；`deploy/elc-audit-engine.env.example:39` 含 `ELC_AUDIT_REDACTION_SECRET` 選填範例；`audit_log.py` 含 `sanitize_audit_text`(:143)/`sanitize_audit_path`(:180)、`record_access` 對 `path` 與 `detail` 字串值脫敏(:230/:237)、`sanitize_log_file` JSONL＋純文字雙路徑(:308–318)；`tests/conftest.py:170` 全域隔离 `ELC_AUDIT_REDACTION_KEY_FILE` → `tmp_path` | **PASS** |
| G7 | 零侵入收尾 | QA 前後 `git status --short` 比對 | 前後完全一致（僅 Phase 44 既有工作樹檔案＋`compare_medgemma2.md` 歷史遺留 untracked）；QA 產物全落 `~/.hermes/cache/scratch/qa44/` | **PASS** |
| G8 | 受測服務跑当前代碼 | 服務重啟時間（10:47，晚於所有代碼修改）＋ 實機探測 | 重啟後 gunicorn access log 實測出現 `redacted:` token（G5c）＝`SanitizingGunicornLogger` 已載入生效 | **PASS** |

---

## 二、失敗項目清單

**無。** 全部驗收門通過，無任何 FAIL 項。

---

## 三、觀察項（非阻塞）

- **O-1（低）**：裸 grep `[A-Za-z][1289]\d{8}`（無 lookaround）在 `data/audit/access.log` 仍有 1,073 行命中，全部為 `HIS-<32hex>` session token 十六進位字串內嵌片段（例：`…be81/c993164749…` 中之 `c993164749`）。這些不是獨立 ID、產品正則（含 `(?<![A-Za-z0-9])`/`(?![A-Za-z0-9])` lookaround）命中為 0。若 Planner 之「命中數歸零」採裸 grep 語意，請裁量是否收案（建議以產品正則為準；session token 非本 phase 脫敏範圍）。
- **O-2（低）**：`/api/vault/A123456789-2612` 合成請求回 HTTP 200（非 404）——vault 路由對不存在 key 之既有行為，與本 phase 無關；重點（日誌脫敏）已驗證通過。

---

## 四、收尾狀態

- 背景回歸程序 proc_8951c347e32b 已 `exited`（exit_code=0），輸出檔 `~/.hermes/cache/scratch/qa44/g2_regression.txt`。
- `elc-audit-engine.service` 已於清理時序後重啟並 `active`；QA 探測合成列零殘留、`data/cycles/` 不存在、`git status` 與驗收前一致（零侵入）。
- herdr 閉環回報：本輪以最终回复交付（見對話）；如需 sent-to-pane 請告知 Planner pane_id。
