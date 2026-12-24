"""Windows HIS Writeback Agent (Phase 29: §7, §8).

Deploys on a Windows client machine in the local clinic network.
Features:
1. Pull-based job polling (no fixed IP required for Windows machine).
2. Periodic heartbeat reporting (POST /api/agent/heartbeat).
3. CAS-protected job claim (PENDING -> SENDING).
4. Patient mismatch check before writing.
5. Vendor profile calibration enforcement (§7.4).
6. Observe–Act–Verify loop via AgentDesktopRunner / HISPushAutomator (§8.3).
7. Readback verification against content_hash (§8.4).
8. Status reporting (SUCCESS / FAILED with reason code) (§8.5).
9. Strict PHI protection: NEVER logs raw SOAP text into application logs.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from elc_audit_engine.agent_desktop_bridge import (
    AgentDesktopError,
    AgentDesktopRunner,
    HISPushAutomator,
    StaleRefError,
)
from elc_audit_engine.case_store.soap_draft_states import (
    compute_soap_content_hash,
)
from elc_audit_engine.his_calibration import CalibrationStore, is_ready

logger = logging.getLogger("windows_agent")


class UncalibratedVendorProfileError(RuntimeError):
    """Raised when an uncalibrated vendor profile is used for real HIS writeback."""


@dataclass
class AgentConfig:
    server_url: str
    agent_id: str
    # Phase 32-A：院內網路不需驗證；agent_key 保留為相容欄位（預設空字串，
    # 不再附加到請求標頭），待客戶端設定檔 schema 升版後移除。
    agent_key: str = ""
    vendor_key: str = "vision"
    app_name: str = "VisionHIS.exe"
    calibrated: bool = False
    poll_interval: float = 5.0
    heartbeat_interval: float = 30.0
    version: str = "1.0.0"
    # Opt-in Tier 2.5 visual RIL fallback (disabled by default)
    enable_visual_fallback: bool = False
    vlm_base_url: str = "http://127.0.0.1:8080/v1"
    vlm_model: str = "Qwen4-35B-A3B-UD-Q4_K_XL"
    dpi_scale: float = 1.0


class DefaultHttpClient:
    """Lightweight HTTP client using Python standard library urllib."""

    def __init__(self, server_url: str, agent_key: str = "", timeout: float = 10.0):
        self.server_url = server_url.rstrip("/")
        # 保留參數以相容既有呼叫端；院內信任模式下不再送出金鑰。
        self.agent_key = agent_key
        self.timeout = timeout

    def request(
        self,
        method: str,
        path: str,
        json_body: Optional[Dict[str, Any]] = None,
    ) -> tuple[int, Dict[str, Any]]:
        url = f"{self.server_url}{path}"
        # Phase 32-A：不附加 X-API-Key——伺服器以來源位址判定信任。
        headers = {"User-Agent": "ElcWindowsAgent/1.0"}
        data_bytes = None
        if json_body is not None:
            data_bytes = json.dumps(json_body).encode("utf-8")
            headers["Content-Type"] = "application/json"

        req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                status = resp.status
                raw = resp.read().decode("utf-8")
                return status, json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8")
            try:
                data = json.loads(raw)
            except Exception:
                data = {"message": raw}
            return exc.code, data
        except Exception as exc:
            logger.error("HTTP request error to %s: %s", path, exc)
            return 599, {"error": str(exc)}


class WindowsAgent:
    """Client runner executed on Windows client machines to push approved SOAP drafts into HIS."""

    def __init__(
        self,
        config: AgentConfig,
        automator: Optional[HISPushAutomator] = None,
        http_client: Any = None,
        current_patient_getter: Optional[Callable[[], Optional[str]]] = None,
        allow_uncalibrated: bool = False,
        calibration_store: Optional[CalibrationStore] = None,
        machine_id: Optional[str] = None,
        visual_fallback: Optional[Any] = None,
    ):
        self.config = config
        self.automator = automator or HISPushAutomator(
            runner=AgentDesktopRunner(),
            visual_fallback=visual_fallback,
        )
        self.http_client = http_client or DefaultHttpClient(
            server_url=config.server_url,
            agent_key=config.agent_key,
        )
        self.current_patient_getter = current_patient_getter
        self.allow_uncalibrated = allow_uncalibrated
        self.calibration_store = calibration_store
        self.machine_id = machine_id
        self._last_heartbeat_time = 0.0

        # §7.4: Agent 啟動時檢查並拒絕未校準的廠商設定
        self.validate_startup_calibration()

    def _is_profile_calibrated(self) -> bool:
        """Check if the selected vendor profile is marked calibrated (legacy fallback)."""
        if hasattr(self.automator, "profiles") and isinstance(self.automator.profiles, dict):
            prof = self.automator.profiles.get(self.config.vendor_key)
            if isinstance(prof, dict):
                return bool(prof.get("calibrated", False))
        return False

    def _writeback_allowed(self) -> bool:
        """Unified calibration gate: both config.calibrated AND calibration profile readiness must be True (§7.4, D-30-11)."""
        if not self.config.calibrated:
            return False

        if self.calibration_store is not None:
            prof = self.calibration_store.load(self.config.vendor_key, self.machine_id or "")
            return bool(prof and is_ready(prof))

        # Legacy fallback when calibration_store is not injected (e.g. Phase 29 tests):
        # NOTE: profile.calibrated is retained for backwards-compatibility, but production agents
        # must use CalibrationStore and is_ready check.
        return self._is_profile_calibrated()

    def validate_startup_calibration(self) -> None:
        """Validate vendor profile calibration at agent startup (§7.4)."""
        if not self._writeback_allowed() and not self.allow_uncalibrated:
            raise UncalibratedVendorProfileError(
                f"HIS 廠商設定檔 '{self.config.vendor_key}' 尚未於現場完成校準，"
                f"依 29-DESIGN.md §7.4 規範禁止啟動並執行正式寫入。"
                f"如為測試環境，請顯式設定 allow_uncalibrated=True。"
            )

    def send_heartbeat(self) -> bool:
        """Report agent heartbeat to the central server."""
        calibrated = self._writeback_allowed()
        payload = {
            "agent_id": self.config.agent_id,
            "version": self.config.version,
            "his_vendor": self.config.vendor_key,
            "his_status": "READY" if calibrated else "STANDBY",
            "meta": {
                "app_name": self.config.app_name,
                "calibrated": calibrated,
            },
        }
        status, data = self.http_client.request("POST", "/api/agent/heartbeat", payload)
        if status == 200:
            self._last_heartbeat_time = time.time()
            return True
        logger.warning("Heartbeat failed with HTTP %d: %s", status, data.get("message"))
        return False

    def poll_pending_jobs(self) -> List[Dict[str, Any]]:
        """Fetch pending HIS_PUSH jobs from bridge queue."""
        if self.machine_id:
            path = f"/api/bridge/jobs/pending?sTypeCode=HIS_PUSH&machine_id={urllib.parse.quote(self.machine_id)}"
        else:
            path = "/api/bridge/jobs/pending?sTypeCode=HIS_PUSH"
        status, data = self.http_client.request("GET", path)
        if status == 200:
            return data.get("jobs", [])
        logger.warning("Polling failed with HTTP %d: %s", status, data.get("message"))
        return []

    def claim_job(self, job_id: str) -> bool:
        """Attempt to claim job with CAS (PENDING -> SENDING)."""
        body: Dict[str, Any] = {"status": "SENDING", "expected_status": "PENDING"}
        if self.machine_id:
            body["machine_id"] = self.machine_id
        status, _ = self.http_client.request(
            "POST",
            f"/api/bridge/jobs/{job_id}/status",
            body,
        )
        return status == 200

    def report_job_status(
        self,
        job_id: str,
        status: str,
        failure_reason: Optional[str] = None,
    ) -> bool:
        """Report execution status back to server."""
        body: Dict[str, Any] = {
            "status": status,
            "expected_status": "SENDING",
        }
        if failure_reason:
            body["reason"] = failure_reason
        if self.machine_id:
            body["machine_id"] = self.machine_id

        http_status, _ = self.http_client.request(
            "POST",
            f"/api/bridge/jobs/{job_id}/status",
            body,
        )
        return http_status == 200

    def _get_single_box_calibration(self) -> tuple[Optional[tuple[int, int]], bool]:
        """Return ((x, y), patient_deferred) when calibrated in single-box visual SOAP mode."""
        if self.calibration_store is None:
            return None, False
        prof = self.calibration_store.load(self.config.vendor_key, self.machine_id or "")
        if prof is None:
            return None, False
        coord: Optional[tuple[int, int]] = None
        patient_deferred = False
        for it in getattr(prof, "items", []):
            sel = getattr(it, "confirmed", None)
            if not isinstance(sel, dict):
                continue
            if it.section == "S" and sel.get("mode") == "visual_coord" and sel.get("single_box"):
                coord = (int(sel["x"]), int(sel["y"]))
            elif it.section == "PATIENT_ID" and sel.get("mode") == "visual_deferred":
                patient_deferred = True
        return coord, patient_deferred

    def execute_job(self, job: Dict[str, Any]) -> Dict[str, Any]:
        """Process a single claimed HIS_PUSH job under Observe–Act–Verify loop."""
        job_id = job.get("job_id", "")
        payload = job.get("extra_payload") or job.get("payload") or {}
        case_id = payload.get("case_id", "")
        expected_hash = payload.get("content_hash", "")

        logger.info(
            "Executing HIS_PUSH job_id=%s case_id=%s content_hash=%s",
            job_id,
            case_id,
            expected_hash,
        )

        # 1. Check vendor calibration (§7.4, D-30-11)
        if not self._writeback_allowed():
            reason = "uncalibrated_profile"
            logger.error(
                "Vendor profile %s is not calibrated! Rejecting writeback for job_id=%s",
                self.config.vendor_key,
                job_id,
            )
            self.report_job_status(job_id, "FAILED", failure_reason=reason)
            return {"status": "failed", "job_id": job_id, "reason": reason}

        single_box_xy, patient_deferred = self._get_single_box_calibration()

        # 2. Patient match verification (§8.2, fail-closed unless explicitly visual_deferred in single-box mode)
        if self.current_patient_getter is None:
            if not (single_box_xy is not None and patient_deferred and self.config.enable_visual_fallback):
                reason = "patient_check_unavailable"
                logger.error("current_patient_getter is not configured (fail-closed) for job_id=%s", job_id)
                self.report_job_status(job_id, "FAILED", failure_reason=reason)
                return {"status": "failed", "job_id": job_id, "reason": reason}
            logger.info("Single-box SOAP mode: PATIENT_ID deferred; proceeding with physician-supervised paste.")
        else:
            try:
                active_case_id = self.current_patient_getter()
            except Exception as exc:
                reason = "patient_check_unavailable"
                logger.error("current_patient_getter error for job_id=%s: %s", job_id, type(exc).__name__)
                self.report_job_status(job_id, "FAILED", failure_reason=reason)
                return {"status": "failed", "job_id": job_id, "reason": reason}

            if not active_case_id or not str(active_case_id).strip():
                reason = "patient_check_unavailable"
                logger.error("Active patient in HIS is empty (fail-closed) for job_id=%s", job_id)
                self.report_job_status(job_id, "FAILED", failure_reason=reason)
                return {"status": "failed", "job_id": job_id, "reason": reason}

            if active_case_id != case_id:
                reason = "patient_mismatch"
                logger.error(
                    "Patient mismatch for job_id=%s! Expected length=%d, active length=%d",
                    job_id,
                    len(case_id),
                    len(active_case_id),
                )
                self.report_job_status(job_id, "FAILED", failure_reason=reason)
                return {"status": "failed", "job_id": job_id, "reason": reason}

        # 2.5 Single-box combined SOAP direct paste (Vision HIS)
        if single_box_xy is not None:
            from deploy.windows_agent.win32_visual_driver import (
                Win32InputDriver,
                format_combined_soap,
            )

            combined_text = format_combined_soap(payload)
            if not combined_text:
                self.report_job_status(job_id, "FAILED", failure_reason="empty_soap_payload")
                return {"status": "failed", "job_id": job_id, "reason": "empty_soap_payload"}

            driver = Win32InputDriver(origin_getter=lambda: (0, 0))
            try:
                driver.click_and_paste(single_box_xy[0], single_box_xy[1], combined_text)
                readback = driver.readback_focused_field()
            except Exception as exc:
                reason = f"single_box_paste_error: {type(exc).__name__}"
                logger.error("Single-box SOAP paste failed for job_id=%s: %s", job_id, reason)
                self.report_job_status(job_id, "FAILED", failure_reason=reason)
                return {"status": "failed", "job_id": job_id, "reason": reason}

            # 對齊 CP950 轉換後的正規化文字比對，避免非 CP950 符號（如 —）誤判 readback_mismatch
            cp950_expected = (
                combined_text.replace("\u2014", "-")
                .replace("\u2013", "-")
                .encode("cp950", errors="replace")
                .decode("cp950", errors="replace")
            )
            norm_expected = " ".join(cp950_expected.replace("\r\n", "\n").split())
            norm_readback = " ".join((readback or "").replace("\r\n", "\n").split())
            if not norm_readback or (norm_expected != norm_readback and norm_expected not in norm_readback):
                reason = "readback_mismatch"
                logger.warning(
                    "Single-box SOAP readback mismatch for job_id=%s (expected_len=%d, readback_len=%d)",
                    job_id,
                    len(norm_expected),
                    len(norm_readback),
                )
                # WR-09：寫入已執行，回報 NEEDS_REVIEW（終態）避免重複貼入
                self.report_job_status(job_id, "NEEDS_REVIEW", failure_reason=reason)
                return {"status": "needs_review", "job_id": job_id, "reason": reason}

            self.report_job_status(job_id, "SUCCESS")
            logger.info("Successfully pushed single-box SOAP job_id=%s", job_id)
            return {"status": "success", "job_id": job_id, "mode": "single_box_soap"}

        def _check_patient_matches() -> bool:
            if self.current_patient_getter is None:
                return False
            try:
                return self.current_patient_getter() == case_id
            except Exception:
                return False

        # 3. Write via Automator (§8.3, §8.9 只寫 S/O/A/P)
        try:
            push_summary = self.automator.push_case_to_his(
                vendor_key=self.config.vendor_key,
                app_name=self.config.app_name,
                case_payload=payload,
                write_soap_only=True,
                patient_check_fn=_check_patient_matches,
            )
        except (StaleRefError, AgentDesktopError) as exc:
            # WR-09：push 已開始，UI 例外發生時無法確定寫入是否已生效，不得回報 FAILED（會被重新排隊）。
            reason = "ui_error"
            logger.error("UI error during writeback for job_id=%s: %s", job_id, exc)
            self.report_job_status(job_id, "NEEDS_REVIEW", failure_reason=reason)
            return {"status": "needs_review", "job_id": job_id, "reason": reason}
        except Exception as exc:
            reason = "ui_error"
            logger.exception("Unexpected error during writeback: %s", exc)
            self.report_job_status(job_id, "NEEDS_REVIEW", failure_reason=reason)
            return {"status": "needs_review", "job_id": job_id, "reason": reason}

        # 4. Readback verification (§8.4)
        # Extract read back actual values from each field
        res_map = push_summary.get("results") or {}
        readback_soap = {
            "s": (res_map.get("soap_s") or {}).get("actual_value", ""),
            "o": (res_map.get("soap_o") or {}).get("actual_value", ""),
            "a": (res_map.get("soap_a") or {}).get("actual_value", ""),
            "p": (res_map.get("soap_p") or {}).get("actual_value", ""),
        }

        readback_hash = compute_soap_content_hash(readback_soap)
        if readback_hash != expected_hash or push_summary.get("status") != "success":
            reason = "readback_mismatch"
            logger.error(
                "Readback hash mismatch! expected=%s readback=%s summary_status=%s",
                expected_hash,
                readback_hash,
                push_summary.get("status"),
            )
            # WR-09：寫入已發生，結果未知。若回報 FAILED 會被伺服器重新排隊，造成重複寫入 HIS；
            # 改回報 NEEDS_REVIEW（終態，需人工核對）。
            self.report_job_status(job_id, "NEEDS_REVIEW", failure_reason=reason)
            return {"status": "failed", "job_id": job_id, "reason": reason}

        # 5. Report SUCCESS (§8.5)
        self.report_job_status(job_id, "SUCCESS")
        logger.info("Successfully pushed and verified job_id=%s case_id=%s", job_id, case_id)
        return {"status": "success", "job_id": job_id, "readback_hash": readback_hash}

    def run_once(self) -> Optional[Dict[str, Any]]:
        """Perform one polling and execution cycle. Concurrency is fixed at 1 (§8.8)."""
        # Check heartbeat
        now = time.time()
        if now - self._last_heartbeat_time >= self.config.heartbeat_interval:
            self.send_heartbeat()

        # 待命（未校正）時不領取 HIS_PUSH 任務：領取後才拒絕會把排隊中的任務標成 FAILED，
        # 校正完成後就永久遺失。任務留在伺服器佇列，等 READY 後再由正常流程處理。
        if not self._writeback_allowed():
            return None

        jobs = self.poll_pending_jobs()
        if not jobs:
            return None

        # Take the first job and attempt claim
        for candidate in jobs:
            job_id = candidate.get("job_id")
            if not job_id:
                continue
            if self.claim_job(job_id):
                return self.execute_job(candidate)

        return None
