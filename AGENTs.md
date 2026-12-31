# AGENTs.md — LLM & Autonomous Agents Guidance

Welcome, LLM Agent. This document outlines the core architecture, non-negotiable operational principles, development environment, and safety boundaries for the **Elcinsurrence** (`elc-audit-engine`) codebase.

---

## 1. Project Overview & Three-Track Workflows

`Elcinsurrence` is an automated NHI (Taiwan National Health Insurance / 健保) outpatient audit, pre-submission checking, and appeal assistance engine.

### Three-Track Automation Architecture
1. **Stage 1: Monthly Pre-Audit Workflow (當月申報檔預審)**
   - **Purpose**: Full-volume audit of all outpatient cases in `TOTFA.zip` before official submission (days 1~5 of each month).
   - **Outcome**: Flag high-cost orders, rule non-compliances, and C-category payment standards; generate interactive HTML/JSON review cards.
   - **Entrypoint**: `POST /api/monthly/upload`, `src/elc_audit_engine/monthly_audit.py`.
2. **Stage 2: Sampling Pre-Audit & Packager Workflow (抽樣事前預審)**
   - **Purpose**: Evaluate medical record compliance before submitting抽審 to NHI.
   - **Outcome**: Read-only support assessment (`✅ 充分` / `⚠️ 薄弱` / `❌ 裸奔`) + 6-month historical timeline matching + EvidenceVault auto-mounting (`{id_card}-{fee_ym}`).
   - **Entrypoint**: `run_presubmission_check` in `src/elc_audit_engine/pipeline.py`.
   - **Constraint**: **Read-only, no side-effects, does NOT produce appeal drafts.**
3. **Stage 3: Appeal Post-processing Workflow (核減事後申復)**
   - **Purpose**: Process NHI deduction notices and generate formal 4-section appeal materials.
   - **Outcome**: 4-section appeal arguments (D10 standard) + export to Big5 XML (p1~p9) / ODT / PDF evidence packets.
   - **Entrypoint**: `run_case_pipeline` in `src/elc_audit_engine/pipeline.py`.

---

## 2. Hard Invariants & Non-Negotiable Constraints (BLOCKING)

Whenever modifying or analyzing this codebase, you MUST adhere to the following rules:

1. **Fake Data is Worse than No Data (絕對不可捏造)**
   - Never fabricate medical rules, citations, diagnosis codes, or conclusions.
   - Rules must be exact verbatim text extracted from the knowledge base / official docx tables.
   - In rule mapping, the LLM only **selects** candidates from predefined options (`choice-v2` scheme); it NEVER free-writes rule content.
   - Citations must match exact substrings of the patient SOAP record (`judger._verify_quote`).

2. **System Failure ≠ Business Conclusion (P1-1 / P0-2 原則)**
   - A failure in an LLM call or network timeout must NEVER masquerade as a clinical determination.
   - Distinguish the 3 non-conclusive states:
     - ❌ **裸奔 (`support_level == "裸奔"`)**: Record was examined and lacks required evidence (Clinical conclusion).
     - ⏳ **待判定 (`support_level is None and undetermined is True`)**: LLM failed, timed out, or crashed (System failure).
     - ❓ **查無規則 (`support_level is None and rule_found is False`)**: Order code has no matching NHI payment rule.
   - If an LLM call fails (`OrderJudgment.llm_failed is True`), the case state transitions to `failed`, NEVER to `reviewed`. Conversely, an official rule row with `payment_text IS NULL` (no published restriction text) is a valid manual-review business outcome (`reviewed`), NOT an LLM failure (Phase 36).

3. **`case_id` is the ONLY Global Primary Key**
   - `case_id` is a content-hash or globally unique ID (`SAMP-...` / `APP-...`). It is immutable and collision-proof.
   - `case_seq` (健保流水號) is only unique per fee-month/case-class and repeats across months.
   - **Never** use `case_seq` as a database primary key, storage key, or attachment key. Attachment directories, evidence packets, and lookups MUST use `case_id`.

4. **Zero PHI Leakage in Logs & Audit Trails (Updated Phase 44)**
   - Access logs (`data/audit/access.log`) must adhere strictly to 6 metadata fields: `ts`, `caller_id`, `method`, `path`, `status`, `detail`.
   - Never log patient names, ID numbers, birth dates, or SOAP text. Attempting to pass prohibited fields in `detail` raises `AuditFieldError`.
   - `audit_log.sanitize_audit_text()` / `sanitize_audit_path()` automatically redact Taiwan ROC/ARC IDs into keyed HMAC-SHA256 12-hex tags (`redacted:<12hex>`, key stored separately at `~/.config/elc-audit-engine/audit-redaction.key` `0o600` or `ELC_AUDIT_REDACTION_SECRET`) across `audit_log.record_access()` (`path` + `detail` strings), `api/security.py` warning logs, and Gunicorn `logs/access.log` (`SanitizingGunicornLogger`). Global regex targets `[A-Za-z][1289]\d{8}` so NHI drug codes (e.g. `AC45123100`) are never falsely redacted.
   - `tests/conftest.py` globally isolates `ELC_AUDIT_REDACTION_KEY_FILE` to `tmp_path`; new tests touching cycles, backups, or `facility.json` MUST also isolate `DATA_DIR`, `cycles.store`, `FACILITY_CONFIG_PATH`, and `ELC_TOOLBOX_*`.

5. **Security & Authentication (LAN trust, D-32-06 / D-32-27)**
   - `X-API-Key` authentication has been removed. Access is decided by source address: loopback or a trusted intranet subnet (`ELC_TRUSTED_SUBNETS`; auto-detected at runtime if unset). Other sources receive `403`.
   - The `Host` header must be well-formed (anti DNS rebinding); malformed hosts receive `400`. `ELC_ALLOWED_HOSTS` is not used.
   - Cross-site requests (`Sec-Fetch-Site: cross-site`) are rejected with `403`, including GET.
   - Admin settings (auto-accept, facility, setup) may be modified from the trusted intranet (D-32-27).
   - Accepted residual risk (D-32-24): any device in the trusted subnet can read patient data.
   - Access audit logs record the source address as `caller_id` (`lan:<ip>`, PHI-free).

6. **Rules Sync Safety & Zero Auto-Deletion (Phase 35–37)**
   - Never auto-delete existing NHI payment/drug rules or silently drop codes absent from a newer CSV. `analyze_stale_payment_codes()` MUST recommend `"upsert"` whenever `stale_count > 0`.
   - `replace=True` full-table replacement is gated by 4 layers requiring explicit confirmation token `REPLACE_RULES`: (1) `sync_latest_rules()` function top (before `pick_latest`, lock, and sidecar checks), (2) `POST /api/rules/sync` returning `422` before any lock/sidecar/write, (3) CLI `--replace --confirm REPLACE_RULES`, and (4) frontend `advanced-only` button with `prompt()` confirmation.
   - `sync_latest_rules` uses an exclusive `O_EXCL` `.lock` file and rejects active SQLite sidecars (`-wal`, `-shm`, `-journal`) with `409`; NEVER auto-delete `.lock` or sidecar files in code.
   - **Database git policy**: Public NHI rules DB `data/db/rules.sqlite3` (5,752 payment / 11,472 drug rows, **zero PHI**) is tracked in git for out-of-the-box deployment; `data/db/cases.sqlite3` (contains patient PHI) and `data/db/rules.sqlite3.bak.*` MUST remain strictly gitignored.

7. **Ambient Clinical Loop, ClinicAssist Import, Backup, Patient Archives & Static Guard Invariants (Phase 40–45)**
   - **ClinicAssist `src` namespace collision**: Always call `cycles.decision_bundle._ensure_clinic_assist_on_path()` (appends `ClinicAssist/src` to PEP 420 `sys.modules["src"].__path__` without clearing `sys.modules["src"]`) before importing `src.clinic_assist.*` with keyword-only signatures.
   - **Reading `recording_cycles.extras_json`**: `cycles.store.get_cycle()` returns `cycle_view()` which intentionally omits `extras_json`; always use `cycles.decision_bundle.read_cycle_extras(store, cycle_id)` (and atomic `merge_cycle_extras()` for writes).
   - **Recording cycle confirmation**: Always route `write_his_soap` through `cycles/archive.py:confirm_cycle` (never `soap_review.approve_and_enqueue` directly, which returns 409) with non-empty, non-`system_reviewer` `reviewer_id` and matching `presented_content_hash`.
   - **Static HTML guard**: `tests/test_workbench_static.py` scans `static/*.html` with `\bon[a-z]+="[^"]*"`; avoid `data-*` attribute names ending in `-only="..."` (use e.g. `data-stage-b2="true"`).
   - **Backup staging & static scan**: Keep `backup_job.py` / `backup.sh` free of `test_backup_no_deletion_or_hardlinks` forbidden tokens; store temporary SQLite snapshots in local `0o700` `tempfile.TemporaryDirectory` (never shared `/tmp` or exFAT external drives).
   - **Windows SSE thread safety & passive auto-close**: Background `LiveSSEClient` thread must only call `controller.enqueue_live_event()`; Tkinter main thread `_on_tick` drains via `controller.drain_live_events()`. Switching patients (`cycle_recording` / `patient_changed` / `on_red()`) automatically closes the previous overlay via `on_decision_close`; all archive writes stay on the Linux local server.
   - **Patient clinical archives & nightly consolidation (Phase 45)**: `data/patient_archives/` MUST remain gitignored and Zero-PHI (only pseudonym `patient_key` / `crm_chart_no`; `sanitize_patient_key()` rejects path traversal and `case_auto_*`). Keep at most 1 daily official archive (`YYYY-MM-DD.json` + `.md`) per patient per day while preserving raw versions under `versions/YYYY-MM-DD/`. Nightly consolidation (`deploy/elc-archive-consolidate.timer`, 01:30 daily before 02:30 backup) uses local LLM synthesis with automatic deterministic rule fallback. Doctor Toolbox cloud push (`ELC_DOCTOR_TOOLBOX_ARCHIVE_URL`) must remain non-blocking with `_toolbox_outbox.jsonl` offline buffering. New tests touching archives MUST isolate `ELC_PATIENT_ARCHIVE_DIR` to `tmp_path`.

---

## 3. Architecture & Codebase Map

> Detailed architecture & historical module map archived to `docs/architecture-archive.md`.

---

## 4. Herdr Multi-Agent Collaborative Architecture

When operating within Herdr (`HERDR_ENV=1`), follow the single source of truth for role contracts (Planner / PlanChecker / Executor / Tester), pre-dispatch 3-line alignment, and mandatory completion reporting:
- `~/Desktop/.claude/skills/herdr-agent-roles/SKILL.md`
- `~/Desktop/AGENTS.md` §4

---

## 5. Execution & Testing Conventions

- **Environment Manager**: `uv`
  - Sync dependencies: `uv sync`
  - Run server (production, managed): `systemctl --user restart elc-audit-engine.service` — do NOT start a second instance on port 5000
  - Run server (dev only, foreground): `uv run python server.py`
  - Run tests: `ELC_ALLOW_NO_AUTH_FOR_TESTS=1 uv run pytest -q tests doc/tests`
  - Dependency pitfall: the user's global `~/.config/uv/uv.toml` sets `constraint-dependencies = ["pydantic<2.11"]`, which silently downgrades pydantic on `uv add`/`uv lock`. Lock with `uv lock --no-config` (or `--no-config` on `uv add`) so only the intended package changes; verify with `git diff uv.lock`.
- **Testing Guardrails**:
  - Never write to production databases (`data/db/cases.sqlite3`, `data/db/rules.sqlite3`) or `data/audit/access.log` in tests.
  - `tests/conftest.py` enforces global autouse isolation (`_isolate_prod_runtime_paths`) redirecting `CASES_DB_PATH` and `AUDIT_LOG_PATH` away from `data/`; always use `make_api_app` / `tmp_path` fixtures for isolated databases.
- **Herdr Environment**:
  - When running inside Herdr (`HERDR_ENV=1`), coordinate long-running jobs or agent tasks across assigned panes: `agy` (`w7:p6`) for execution, `hermes` (`w7:p3`) for testing, and `claude` (`w7:p1`) for planning and final check. See §4 for the handoff flow.
  - Pane IDs and agent names may change when panes are recreated; confirm with `herdr agent list` before sending work.

---

## 5b. Windows Probe (MockHIS) Invariants

Applies to `deploy/windows_agent/mock_his/`. These were learned the hard way on WinBoat (2026-11-11):

1. **MockHIS must expose native controls.** Tkinter children are invisible to UI Automation (the snapshot only shows the title bar). Keep the Win32 EDIT/STATIC implementation; do not revert to Tkinter.
2. **Snapshot shape (agent-desktop 2.6).** Parse `data.tree` recursively; refs are `ref_id`; text fields appear as role `textfield`, and their `name` is the field label. There is no `get-value` command: read with `get <REF> --property value` and parse `data.value`. Write with `set-value`.
3. **Launch with `pythonw`.** A `python.exe` console window also matches `--app python` and triggers `AMBIGUOUS_TARGET`.
4. **Fail closed.** The probe acts only on windows whose title contains `MockHIS`, and never on shell windows (檔案總管, Windows PowerShell, 命令提示字元, Terminal) even if the title contains `MockHIS` (2026-11-17). Do not widen this without an explicit request.
5. **`--test-vendor` is for demo-data test VMs only.** Never ship it in a handoff bundle, and never run it against a real HIS.
6. **Handoff bundles** must not contain `JHISX/`, `*.mdb`, or any patient-related data. Keep the SHA-256 in the operator guide in sync with the zip.

## 5c. Windows Vision HIS & Visual Fallback Invariants (2026-12-24 Live Verified)

Applies to `src/elc_audit_engine/visual_fallback/`, `deploy/windows_agent/`, and `SoapVoice/client/`:

1. **Opt-in Tier 2.5 Visual Fallback**: Controlled by `enable_visual_fallback` in `%LOCALAPPDATA%\ElcAgent\config.json` (default `false`). Zero new pip dependencies (stdlib `urllib`/`ctypes` + `Pillow`). Screenshots stay strictly in `io.BytesIO` (Zero PHI); `vlm_client.py` uses `coord_space=(1000, 1000)`, `repeat_penalty=1.08`, and `chat_template_kwargs={"enable_thinking": False}`.
2. **64-bit Win32 `ctypes` Pointer Safety**: Always declare explicit 64-bit `argtypes`/`restype` (`ctypes.c_void_p` / `ctypes.c_size_t`) for `GlobalAlloc`, `GlobalLock`, `GetClipboardData`, `SetClipboardData`, `OpenProcess`, `CloseHandle`, and `GetModuleBaseNameW` — default 32-bit `c_int` truncates 64-bit handles and triggers access violations on Windows 10 x64.
3. **Vision HIS (`wha.exe`) ANSI/Big5 Clipboard**: `_set_clipboard()` MUST write all three formats (`CF_UNICODETEXT`, `CF_TEXT` encoded as `cp950`, and `CF_LOCALE` `0x0404` zh-TW) with `\r\n` newlines so legacy non-Unicode HIS controls paste Traditional Chinese without mojibake.
4. **Single-Box Calibration & Persistent `machine_id`**: `load_settings()` persists auto-generated `machine_id` back to `config.json` so calibration files stay bound across restarts. Single-box mode (`single_soap_box=True`) calibrates the main SOAP textarea in one click, hides the topmost wizard during `CALIBRATION-PROBE`, and combines S/O/A/P via `format_combined_soap()`.
5. **Cycle-Bound Drafts & Windows `os.fsync`**: Cycle-bound drafts MUST be confirmed via `POST /api/cycles/<cycle_id>/confirm` + `/archive` (never `/api/soap/drafts/<id>/approve`, which returns `409`). On Windows, `os.fsync()` on read-only `"rb"` handles raises `Errno 9 Bad file descriptor` — always open `"r+b"` (see `SoapVoice/client/audio_recorder.py:_fsync_file`).
6. **SoapVoice Managed Launch**: `main.py` sets `os.environ["ELC_SERVER_URL"] = server_url` before launching `SoapVoiceSupervisor` (no `port=` kwarg) so `SoapVoice.exe` starts its `127.0.0.1:18765` control server and withdraws its standalone GUI window.
7. **Consecutive-Patient Traffic Bar Loop**: `bridge.py` (`_auto_finalize_archiving_cycle`) automatically transitions `ARCHIVING` cycles to `ARCHIVED` on `HIS_PUSH -> SUCCESS`; `BarController.tick_server()` syncs externally archived cycles back to `IDLE`; `review_window.py` opens as `tk.Toplevel` when `tk._default_root` exists (never a nested `tk.Tk()`/`mainloop()`) so `TrafficBarWindow._on_tick()` never freezes.

## 5d. NHI Cloud EMR 2.0 Extension, 2-of-3 Matching & 1-Year Summary Invariants (2026-12-28)

Applies to `src/elc_audit_engine/nhi_cloud/`, `src/elc_audit_engine/api/routes/nhi_cloud.py`, `deploy/nhi_cloud_extension/`, and `deploy/windows_agent/review_window.py`:

1. **Isolated Storage & Secret Separation**: Snapshots live in a dedicated gitignored SQLite DB `data/db/nhi_cloud.sqlite3` (never touch `cases.sqlite3` or `rules.sqlite3`) with TTL auto-purge (default 7 days via `ELC_NHI_CLOUD_TTL_DAYS`). HMAC key and extension token MUST stay outside `data/db/` (`~/.config/elc_audit_engine/nhi_cloud.secrets.json` mode `0600` or env vars `ELC_NHI_CLOUD_HMAC_KEY` / `ELC_NHI_CLOUD_EXTENSION_TOKEN`).
2. **Strict 2-of-3 Identity Matching (`match_patient_2of3`)**: Normalize Name (NFKC, whitespace stripped), National ID (uppercase), and DOB (4-digit year = CE, 2–3 digit year = ROC `+1911` → `YYYY-MM-DD`). Require ≥2 matched HMAC fields; fail-closed (`ambiguous_conflict`) whenever ≥2 distinct `id_hmac` values or unresolved multi-snapshot `name+dob` collisions exist.
3. **Extension Security Gate (`security.py`)**: Exemption for `chrome-extension://` / `moz-extension://` MUST execute before `is_cross_site_request` and `is_cross_site_read`, ONLY for `/api/nhi-cloud/ingest` and `/api/nhi-cloud/health`, and ONLY when `is_trusted_source(remote_addr)` AND `hmac.compare_digest(X-Elc-Extension-Token)` both pass. Never relax CSRF on any other route.
4. **MV3 Read-Only Extension & Packaging**: `content_readonly.js` is strictly read-only (zero DOM writes); cross-tab merging runs inside `background.js`. `manifest.json` `host_permissions` MUST use valid MV3 match patterns (no `:port`, no `192.168.*`); `deploy/nhi_cloud_extension/build_zip.py` injects the clinic's exact `http://<server-ip>/*` and token into a gitignored `.zip` under `data/output/`.
5. **Single-Worker Local LLM Summarizer & Tk Thread Safety**: `summarizer.py` uses `ThreadPoolExecutor(max_workers=1)` to avoid contending with `vlm_client` on port `8080`, with automatic deterministic rule fallback (`fallback_rule`). `review_window.py` polls pending summaries strictly via `root.after(...)` on the Tk main thread, and keeps `cloud_text` read-only so it never mixes into Vision HIS SOAP paste.
6. **HIS Top-Strip Header OCR & Anti-Cross-Patient Cache (`his_header_ocr.py`)**: Opt-in via `enable_his_header_ocr` in `config.json` (default `false`; `his_header_crop_ratio` clamped to `0.08..0.50`, default `0.22`). `Win32WindowScreenshotter.capture_top_strip(settings.app_name)` calls `_find_window_rect` directly and raises `RuntimeError` if missing (NEVER falls back to full-screen `capture()`); PNG bytes stay in `io.BytesIO` only. `CycleIdentityCache` enforces `active_cycle_id` generation checks so slow VLM replies cannot contaminate the next patient; `BarController._clear_current_cycle()` clears cache across all 6 reset paths. `review_window.py` runs auto-match / fallback OCR on background threads feeding `queue.Queue` drained via `root.after(200, ...)`, logging only `fields_count`, `elapsed_ms`, and `type(exc).__name__` (Zero PHI).

## 6. Deployment & Service Stability (systemd)

The production server is a **systemd user service** (not a manual terminal process).

| Item | Value |
| :--- | :--- |
| Service | `elc-audit-engine.service` (gunicorn 26.2.0, `server:app`, 1 worker × 8 threads, `max_requests=0` default for SSE stability) |
| Local LLM | `llama-serverqwen4.service` (`Qwen4-35B-A3B-UD-Q4_K_XL` + `mmproj-F16.gguf`, `0.0.0.0:8080`, Dual RTX 2080 Ti 22GB @ 220W limit) |
| Local ASR | `sherpa-onnx` SenseVoice int8 (`uv sync --extra asr-sherpa`, models under `~/.cache/elc-sherpa/`) |
| Restart | `Restart=always`, `RestartSec=3`; start-limit 10 failures / 300 s |
| Crash record | `logs/crash.log` (written on every stop: `result`, `exit_code`, `exit_status`) |
| Logs | `logs/access.log`, `logs/error.log` (gunicorn + Python tracebacks), `logs/healthcheck.log` |
| Health | `GET /api/health` (auth-exempt). `elc-audit-engine-healthcheck.timer` runs `deploy/healthcheck.sh` every 60 s; restarts after 3 consecutive failures |
| Config | `~/.config/elc-audit-engine/env` (mode 600; template `deploy/elc-audit-engine.env.example`) — **never commit** |
| Units | `~/.config/systemd/user/` (copies of `deploy/*.service|*.timer`). Re-copy and `systemctl --user daemon-reload` after editing `deploy/` |
| Boot | Linger enabled for user `hsu` → starts at boot without login |
| Bind | Production: `ELC_SERVER_HOST=0.0.0.0`，為院內區域網路服務的有意設定（使用者已於 2026-11-16 確認）。本機開發／測試仍用 `127.0.0.1`。 |

**Operations**
- Status / restart / logs: `systemctl --user status|restart elc-audit-engine.service`, `journalctl --user -u elc-audit-engine.service -f`
- Crash forensics: `cat logs/crash.log logs/error.log`
- Verify: `curl http://127.0.0.1:5000/api/health` → `{"status":"ok"}`

**LAN exposure checklist (required before serving other machines)**
1. Bind is `0.0.0.0` by design for the clinic LAN. No TLS reverse proxy is in place; accepted as an intranet-only deployment.
2. Host header is checked by format (`lan_trust.is_allowed_host`, anti DNS rebinding). No `ELC_ALLOWED_HOSTS` list is used.
3. `X-API-Key` / `ELC_API_KEYS` were removed under D-32-06; no per-client key setup is needed.
4. Ensure `DISABLE_AUTH` is unset.
5. Firewall: **ufw 目前為不活動（2026-11-16 確認）**。Port 5000 listens on all interfaces; enable ufw with LAN-only rules before relying on the LAN trust model.
6. Back up `data/` and `logs/`; `data/` contains patient-related data.

**Known open items**
- Full suite passes: **1,963 passed, 3 skipped, 1 deselected, 0 failed** (2026-12-17, Phase 44 + live E2E P0 fix `37a7ec8`). No known pre-existing failures.
- Production local LLM service is `llama-serverqwen4.service` (`Qwen4-35B-A3B-UD-Q4_K_XL` + `mmproj-F16.gguf`, Port `8080`, dual RTX 2080 Ti).
- API integration contract is documented in `apiconnect.md` and `docs/architecture/ambient_clinical_loop_spec.md`.
- Deployment files and public NHI rules DB (`data/db/rules.sqlite3`, zero PHI) are committed; `config/facility.json`, `data/db/cases.sqlite3` (PHI), `data/cycles/`, `data/vault/`, and `compare_medgemma2.md` stay local-only.

---

## 7. Next To Do & Prioritized Backlog (Post-Phase 44, 2026-12-17)

Read `.planning/HANDOFF.json` and `.planning/phases/43-doctor-toolbox-b1-b2/.continue-here.md` before starting any new phase. Phases 40–44 (Tab 5 Clinical Brain, Track 4→5 Decision Bundle/SSE, Nightly Encrypted Cloud Backup + Windows SSE Overlay, Doctor Toolbox `/toolbox` B1→B2, Audit/Gunicorn Dual-Layer PHI Redaction) are complete and pushed to `origin/main`. Current open work, ordered by clinic rollout priority:

### P0 — On-Site / Real-Environment Rollout Verification (Highest Value)
1. **Enable Nightly Encrypted Cloud Backup on Clinic Host**:
   - Clean up 1.2 GB dev training fixtures under `data/` (`DoctorToolbox_SOAP_training_20261112*`, `sampleimage/`), generate clinic `0600` key via `encrypted_backup keygen`, configure `ELC_BACKUP_KEY_FILE` + `ELC_CLOUD_BACKUP_TARGET` in `~/.config/elc-audit-engine/env`, and install/enable `elc-backup.timer`.
2. **Windows Workstation 12-Item Manual Verification & Packaging (`ElcAgent.exe`)**:
   - Build `deploy/windows_agent/ElcAgent.spec` (includes Phase 42 `live_sse_client` & `decision_overlay`) and execute `deploy/release-20261116/31-WINDOWS-MANUAL-VERIFY.md` on a real Windows clinic PC against HIS (Vision / Yaosheng / Minger / Chihshi).
3. **Clean Ubuntu Server VM One-Click Install Verification**:
   - Run `deploy/install.sh` end-to-end on a fresh Ubuntu Server VM and enable `ufw` LAN-only firewall rules before clinic LAN exposure.

### P1 — Cross-Repo & Local Engineering Hardening
4. **Phase 45 — Doctor Toolbox × `CRMschdule` Live Follow-Up Integration**:
   - Wire `/toolbox` `handoff_crm_preschedule` outbox directly to `CRMschdule` via de-identified `crm_chart_no` API for automated post-visit follow-up scheduling.
5. **Rules Backup Pinning & Sync Throttling (`sync_latest_rules.py`)** & **Unified Rule-Block HTML Renderer Helper**.


---

## Windows Client Build & SSH Deployment (`192.168.68.108`)

- **SSH 連線**：`ssh Administrator@192.168.68.108`（主機名稱 `DESKTOP-PLS2SQ4`，已設定本機 `id_ed25519` 公鑰免密碼登入）。
- **建置目錄與執行檔路徑**：`C:\ElcBuild\Elcinsurrence` ➔ `C:\ElcBuild\Elcinsurrence\dist\ElcAgent\ElcAgent.exe`。
- **重新打包注意事項**：
  1. 打包前先停止 `ElcAgent.exe`（避免輸出目錄被鎖定）。
  2. 執行 `uv run pyinstaller deploy\windows_agent\ElcAgent.spec --noconfirm` 會清空並重建 `dist\ElcAgent\`，**務必將 `C:\ElcBuild\SoapVoice\dist\SoapVoiceClient` 複製回 `C:\ElcBuild\Elcinsurrence\dist\ElcAgent\SoapVoice`**，否則 `ElcAgent` 重啟後會無法帶起 `SoapVoice.exe`（快捷列顯示 `SoapVoice 未連線`）。
  3. 透過 SSH 啟動 GUI 會落在 Session 0，打包完成後請於 Windows 桌面雙擊啟動 `ElcAgent.exe`。
