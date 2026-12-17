# Elcinsurrence Architecture & Historical Details Archive

> Extracted from `AGENTs.md` to keep the main agent instructions focused on Hard Invariants, Execution/Testing, and active Backlog.

## 3. Architecture & Codebase Map

- **`src/elc_audit_engine/`**:
  - **`api/`**: Modular Flask app created via factory pattern (`create_app`), separated into Blueprints:
    - `monthly`: `/api/monthly/*` (TOTFA upload, monthly batch pre-audit reports & clear endpoints, `GET /api/monthly/batch/<id>/package` ZIP download). Batch ID is `MONTHLY-YYYYMM` or `MONTHLY-YYYYMM-<機構代碼>` (Phase 29); uploads never overwrite the clinic's facility profile, and downloads require a confirmed profile (412 otherwise)
    - `sampling`: `/api/sampling/*` (Stage 2 pre-audit, closed-loop batch audit, batch XML export, unified batch report)
    - `appeal`: `/api/appeal/*` (Stage 3 appeal drafts, linkage from Stage 2, batch appeal XML export, unified batch report)
    - `emr_packaging`: `/api/emr/*` (11-code standard packaging, 500MB ZIP chunking, package listings & downloads)
    - `attachments`: `/api/appeal/attachments/*`
    - `print`: `/api/deduction/print`, `/api/appeal/evidence-packet/print`
    - `rules`: `/api/rules/status`, `/api/rules/upload` (65 MB single-route override in `api/security.py`), `/api/rules/sync` (`upsert` default; `replace: true` requires `confirm == "REPLACE_RULES"` else `422`)
    - `clinic_assist`: 7 Phase 10 clinical decision brain endpoints (`/api/clinic-assist/*`, integrated into `/` Tab 5 `#tabMode5` via `static/js/clinical_brain.js`)
    - `live_encounter`: `/toolbox`, `/api/toolbox/profile`, `/api/live/events` (Zero-PHI SSE), `/api/live/encounters`, `/api/live/encounter/<cycle_id>/decision-bundle`, `/api/live/encounter/<cycle_id>/action` (see `apiconnect.md`)
    - `security`: LAN trust, host validation, anti-proxy/CSRF checks, strict CSP, and PHI-redacted audit/warning logging.
  - **`live_events.py` / `cycles/decision_bundle.py` / `toolbox_mode.py`**: Thread-safe Zero-PHI SSE Event Bus (`max_subscribers=4`), Track 4→5 automatic Decision Bundle runner (`read_cycle_extras` / `merge_cycle_extras`), and Doctor Toolbox B1→B2 feature-flag persistence (`config/facility.json`).
  - **`encrypted_backup.py` / `gunicorn_logging.py`**: Nightly Encrypt-then-MAC cloud backup CLI (`keygen`/`backup`/`verify`/`restore`) and Gunicorn `SanitizingGunicornLogger` (`atoms()` redaction).
  - **`deploy/windows_agent/traffic_bar/`**: `live_sse_client.py` (`read_timeout=35s`) + `decision_overlay.py` (pure-logic ViewModel + Tier 3 clipboard fallback + lazy Tkinter overlay).
  - **`case_store/`**: SQLite-backed case repository with ACID transitions and collision detection (supports `kind='monthly'|'sampling'|'appeal'`).
  - **`attachment_store.py`**: SQLite-indexed attachment manager keyed by `case_id`.
  - **`evidence_vault.py`**: Local evidence vault keyed by `{id_card}-{fee_ym}` storing audio (`.opus`, `.flac`, `.wav`), images, and reports with regex boundary validation.
  - **`webbrain_bridge.py`**: Local WebBrain bridge (`ws://127.0.0.1:17374/extension`) for NHI Cloud 2.0 history extraction (`mode="ask"`), SOAP O-section lab injection, cross-hospital duplicate drug detection, and Stage 2/3 semantic button driving.
  - **`agent_desktop_bridge.py`**: Windows UIA automation interface executing Observe–Act–Verify loop, 3-tier fallback (ValuePattern -> Clipboard -> Copy Card), STALE_REF recovery, and HIS vendor profiles (Vision, Yaosheng, Minger, Chihshi).
  - **`bridge_queue.py`**: SQLite CAS atomic task queue managing jobs for `15`, `00`, `07`, `09`, `HIS_PUSH`, `WB_EXTRACT_MED`, `WB_UI_VERIFY`.
  - **`installer/build_clinic_installer.py`**: Single-click clinic workstation client installer script generator (`clinic_installer.iss`, `start_clinic_client.bat`).
  - **`unified_review_report.py`**: Unified review report generator aligning Stage 2 and Stage 3 batch views with the MONTHLY-YYYYMM report format.
  - **`reconciliation/`**: Automatic month-start `TOTFA.zip` reconciliation against daily clinic outpatient voice SOAP records (`soap_reconciler.py`), populating SOAP into `CaseStore` for Stages 2 & 3.
  - **`packagers/`**: NHI EMR batch packaging engine (`emr_batch_packager.py`) generating 11-code filenames, A/B/C/D 4-tier classification, A-tier HTML SOAP document (`StructuredSoapHtmlBuilder`: anchored sections; the former PDF builder produced blank pages and is no longer used, 2026-11-17), and 500MB ZIP chunking at 450MB threshold.
  - **`pipeline.py`**: Pipeline coordinators (`run_presubmission_check` and `run_case_pipeline`).
  - **`asr/`**: Local offline dual-backend speech recognition (`sherpa_backend.py` as **default** `sherpa-onnx` SenseVoice int8 + OpenCC `s2twp` + optional `num_clusters=2` speaker diarization, 66.2× realtime & 0% repetition on 8-WAV benchmark; `transcriber.py` unified dispatcher with `ELC_ASR_BACKEND=sherpa|whisper`, optional low-density auto-fallback `ELC_ASR_WHISPER_FALLBACK=1` with 8-gram repetition `<0.15` guard, and `faster-whisper` + PyAV 19 compatible decoder for heavy-noise/Taiwanese dialect recall; shared `config/asr_hotwords.json` specialty hotwords; lazy-loaded optional extras `asr-sherpa` / `asr`; strict fail-closed `ASRUnavailableError` & PHI-safe logging; full 8-WAV head-to-head metrics in `compare.md` §5 & §8).
  - **`cycles/`** (Phase 31 & Phase 39): Clinic encounter recording cycle management, chunked audio upload, and automated pipeline triggering:
    - `store.py`: Cycle lifecycle management (states: `CREATED`, `RECORDING`, `UPLOADING`, `AWAITING_DRAFT`, `READY`, `ARCHIVED`, `ABANDONED`), workstation uniqueness (`ActiveCycleExistsError`), and encounter trigger metadata persistence (`trigger_mode='manual'|'vad_auto'`, `preroll_sec`).
    - `chunks.py`: Chunk storage (`store_chunk`), SHA-256 validation, idempotent duplicate resends (`duplicate=true`), sequential gap-free validation, 16 kHz mono 16-bit PCM WAV frame alignment, cycle limits (`MAX_CHUNKS_PER_CYCLE=120`, `MAX_CYCLE_PCM_BYTES=250MB`), and clean `full.wav` concatenation on `finalize_cycle_audio`.
    - `presence.py`: Client presence and heartbeat tracking, recording status, and strict `vad_listening: bool` flag.
    - `pipeline.py`: Auto-dispatching cycle finalization to offline ASR (`sherpa-onnx`) and LLM SOAP extraction.
  - **`docs/plans/windows_client_vad_test_plan.md`**: Phase 39 Windows Client VAD auto-recording specification, Silero VAD + 3s pre-roll circular buffer integration guide, retry/backoff rules, and 9 physical clinic verification test cases (`V-01` ~ `V-09`).
  - **`comparator/`**: Three-way evidence judger (`judger.py`), reinforcement narratives (`narratives.py`), bilingual & clinical SOAP generation (`soap_advice.py` with `validate_soap_quality(..., profile="template"|"clinical")`, single targeted placeholder retry, empty `summary_zh` backfill, and two-step clinical `pending` bypass guard), and local ICD-10 semantic mismatch validator (`icd10_validator.py` — advisory warnings only, never silently rewrites codes).
  - **Report Rule Display (Phase 38 user-confirmed UX; `services/rule_summary.py` removed)**: Stage 1 (`monthly_report_html.py`) and Stage 2/3 (`services/report_renderer.py`) directly expand full verbatim `payment_text` (no summary truncation), while collapsible `<details class="rule-fulltext">` (`📜 檢視完整給付規定條文`) is collapsed by default, displays ONLY official `article_full_text` with `article_location` provenance (never repeating `payment_text`), and is omitted when a code has no individual official article (e.g. `64140C`). The former `summarize_payment_text` summarizer was deleted (no production callers).
  - **`rule_repository/`**: SQLite rule store (`data/db/rules.sqlite3`, zero PHI, tracked in git: 5,752 payment / 11,472 drug / 8,302 official full-text `rule_mapping`), unified placeholder-to-SQL-`NULL` CSV loaders (`loaders/_csv_table.py`), deterministic zero-LLM official full-text builder (`mapping/build_fulltext_mapping.py` parsing `完整給付規定1140221.odt`, 21 official `.docx` files, and CSV `備註`), readonly quality & 8-category stale-code analyzer (`audit_csv.py`, CLI `--stale-vs-db`), atomic locked sync pipeline (`scripts/sync_latest_rules.py` auto-rebuilding `rule_mapping` with missing-dir preservation, `O_EXCL` `.lock`, sidecar `409` check, filename-timestamp backup rotation max 5, `REPLACE_CONFIRM_TOKEN`), docx tree indices, and legacy LLM mapping scripts.
  - **`docs/CLINIC_SERVER_OPS_QUICKCARD.md`**: One-page non-engineer clinic server operations quickcard (verified by `tests/test_ops_quickcard_doc.py`).
  - **`parsers/`**: Parsers for XML declarations (TOTFA), deduction notifications, and outpatient SOAP text.
  - **`generators/`**: Builders for appeal drafts, Big5 XML (`appeal_xml.py`, `sampling_xml.py`), tracking tables, ODT/PDF templates, and evidence packets.

- **`server.py`**: WSGI entrypoint (`server:app`) delegating to `elc_audit_engine.api.create_app()` (Flask `MAX_CONTENT_LENGTH = 26 MB` aligned with `/api/soap/recordings` 25 MB `.wav`/`.opus` contract; non-recording uploads retain 10 MB per-route limits).
- **`deploy/`**: Production service files — `gunicorn.conf.py`, systemd user units (`elc-audit-engine.service`, `elc-llama-server.service` for 128K Gemma 4 E4B `Q4_K_M` + `mmproj-BF16`, healthcheck `.service`/`.timer`, `elc-backup.*`), `healthcheck.sh`, env template, and `README.md` (LAN guidance).
- **`scripts/`**: CLI builders for appeal print, XML, deduction sheets, and evidence packets.

---

