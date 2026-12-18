"""Filesystem-backed atomic JSON + Markdown store for patient clinical archives."""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

from .consolidator import merge_daily_versions
from .renderer import render_archive_markdown
from .schema import (
    build_version_record,
    now_taipei_iso,
    sanitize_patient_key,
    validate_visit_date,
)

_VERSION_FILE_RE = re.compile(r"^v(\d+)(?:_.*)?\.json$")


def _default_archive_root() -> Path:
    env_dir = os.environ.get("ELC_PATIENT_ARCHIVE_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    # 專案根目錄/data/patient_archives（受 .gitignore 保護）
    repo_root = Path(__file__).resolve().parents[3]
    return repo_root / "data" / "patient_archives"


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + f".tmp.{os.getpid()}.{threading.get_ident()}")
    tmp_path.write_text(text, encoding="utf-8")
    os.replace(tmp_path, path)


def _atomic_write_json(path: Path, obj: Dict[str, Any]) -> None:
    _atomic_write_text(path, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


class PatientArchiveStore:
    """病患臨床分析歸檔儲存庫（JSON 主檔 + Markdown 同步渲染，每人每日最多 1 份正式檔）。"""

    def __init__(self, base_dir: Optional[Path] = None) -> None:
        self.base_dir = Path(base_dir) if base_dir else _default_archive_root()
        self._lock = threading.RLock()

    def _patient_dir(self, patient_key: str) -> Path:
        pk = sanitize_patient_key(patient_key)
        return self.base_dir / pk

    def _versions_dir(self, patient_key: str, visit_date: str) -> Path:
        vdate = validate_visit_date(visit_date)
        return self._patient_dir(patient_key) / "versions" / vdate

    def _next_version_number(self, versions_dir: Path) -> int:
        if not versions_dir.is_dir():
            return 1
        max_v = 0
        for p in versions_dir.iterdir():
            m = _VERSION_FILE_RE.match(p.name)
            if m:
                max_v = max(max_v, int(m.group(1)))
        return max_v + 1

    def list_patients(self) -> List[str]:
        if not self.base_dir.is_dir():
            return []
        result: List[str] = []
        for p in sorted(self.base_dir.iterdir(), key=lambda x: x.name):
            if not p.is_dir() or p.name.startswith((".", "_")):
                continue
            try:
                sanitize_patient_key(p.name)
            except ValueError:
                continue
            result.append(p.name)
        return result

    def list_daily_versions(self, patient_key: str, visit_date: str) -> List[Dict[str, Any]]:
        vdir = self._versions_dir(patient_key, visit_date)
        if not vdir.is_dir():
            return []
        items: List[tuple[int, Dict[str, Any]]] = []
        for p in vdir.iterdir():
            m = _VERSION_FILE_RE.match(p.name)
            if not m:
                continue
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    items.append((int(m.group(1)), data))
            except (OSError, ValueError):
                continue
        items.sort(key=lambda pair: pair[0])
        return [pair[1] for pair in items]

    def _update_patient_index(self, patient_key: str, daily_record: Dict[str, Any]) -> Dict[str, Any]:
        pdir = self._patient_dir(patient_key)
        idx_path = pdir / "index.json"
        if idx_path.is_file():
            try:
                index_data = json.loads(idx_path.read_text(encoding="utf-8"))
                if not isinstance(index_data, dict):
                    index_data = {}
            except (OSError, ValueError):
                index_data = {}
        else:
            index_data = {}

        meta = daily_record.get("meta") or {}
        ctx = daily_record.get("clinical_context") or {}
        ana = daily_record.get("analytics") or {}
        vdate = str(meta.get("visit_date") or "")

        visits: Dict[str, Dict[str, Any]] = dict(index_data.get("visits") or {})
        visits[vdate] = {
            "visit_date": vdate,
            "consolidation_state": meta.get("consolidation_state"),
            "version_count": ana.get("version_count", 1),
            "audit_light": ana.get("audit_light", "UNKNOWN"),
            "icd10_codes": ctx.get("icd10_codes") or [],
            "override_count": ana.get("override_count", 0),
            "selfpay_recommended_count": ana.get("selfpay_recommended_count", 0),
            "selfpay_accepted_count": ana.get("selfpay_accepted_count", 0),
            "doctor_count": ana.get("doctor_count", 0),
            "json_file": f"{vdate}.json",
            "md_file": f"{vdate}.md",
            "sha256": meta.get("sha256"),
            "updated_at": meta.get("updated_at") or now_taipei_iso(),
        }

        ordered_visits = {k: visits[k] for k in sorted(visits.keys(), reverse=True)}
        updated_index = {
            "patient_key": sanitize_patient_key(patient_key),
            "crm_chart_no": meta.get("crm_chart_no") or index_data.get("crm_chart_no"),
            "clinic_id": meta.get("clinic_id") or index_data.get("clinic_id") or "default",
            "total_visit_days": len(ordered_visits),
            "updated_at": now_taipei_iso(),
            "visits": ordered_visits,
        }
        _atomic_write_json(idx_path, updated_index)
        return updated_index

    def write_daily_official(
        self,
        patient_key: str,
        visit_date: str,
        daily_record: Dict[str, Any],
        md_text: Optional[str] = None,
    ) -> Dict[str, Any]:
        """原子寫入病患當日唯一正式檔（YYYY-MM-DD.json + YYYY-MM-DD.md）並更新 index.json。"""
        pk = sanitize_patient_key(patient_key)
        vdate = validate_visit_date(visit_date)
        rendered_md = md_text if md_text is not None else render_archive_markdown(daily_record)

        with self._lock:
            pdir = self._patient_dir(pk)
            daily_json = pdir / f"{vdate}.json"
            daily_md = pdir / f"{vdate}.md"
            _atomic_write_json(daily_json, daily_record)
            _atomic_write_text(daily_md, rendered_md)
            self._update_patient_index(pk, daily_record)

        return {
            "patient_key": pk,
            "visit_date": vdate,
            "daily_json_path": str(daily_json),
            "daily_md_path": str(daily_md),
            "consolidation_state": (daily_record.get("meta") or {}).get("consolidation_state"),
            "sha256": (daily_record.get("meta") or {}).get("sha256"),
        }

    def save_version(
        self,
        *,
        patient_key: str,
        visit_date: str,
        clinic_id: str = "default",
        crm_chart_no: Optional[str] = None,
        cycle_id: Optional[str] = None,
        doctor_id: Optional[str] = None,
        source: str = "auto_brain",
        soap: Optional[Dict[str, Any]] = None,
        icd10_codes: Optional[List[str]] = None,
        proposed_orders: Optional[List[Any]] = None,
        extracted_care_plan: Optional[List[str]] = None,
        rationality: Optional[Dict[str, Any]] = None,
        handoff: Optional[Dict[str, Any]] = None,
        selfpay: Optional[Dict[str, Any]] = None,
        physician_decisions: Optional[List[Dict[str, Any]]] = None,
        selfpay_feedback: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """寫入新版本（v1, v2...）JSON+MD，並即時合併產出當日唯一正式檔。"""
        pk = sanitize_patient_key(patient_key)
        vdate = validate_visit_date(visit_date)

        with self._lock:
            vdir = self._versions_dir(pk, vdate)
            ver_num = self._next_version_number(vdir)
            safe_tag = re.sub(r"[^A-Za-z0-9_-]", "", str(doctor_id or cycle_id or source or "sys"))[:24] or "sys"
            version_id = f"v{ver_num}_{safe_tag}"

            ver_record = build_version_record(
                patient_key=pk,
                visit_date=vdate,
                version=ver_num,
                version_id=version_id,
                clinic_id=clinic_id,
                crm_chart_no=crm_chart_no,
                cycle_id=cycle_id,
                doctor_id=doctor_id,
                source=source,
                soap=soap,
                icd10_codes=icd10_codes,
                proposed_orders=proposed_orders,
                extracted_care_plan=extracted_care_plan,
                rationality=rationality,
                handoff=handoff,
                selfpay=selfpay,
                physician_decisions=physician_decisions,
                selfpay_feedback=selfpay_feedback,
            )
            ver_md = render_archive_markdown(ver_record)

            ver_json_path = vdir / f"{version_id}.json"
            ver_md_path = vdir / f"{version_id}.md"
            _atomic_write_json(ver_json_path, ver_record)
            _atomic_write_text(ver_md_path, ver_md)

            all_versions = self.list_daily_versions(pk, vdate)
            daily_record = merge_daily_versions(all_versions, consolidation_state="live_merged")
            daily_info = self.write_daily_official(pk, vdate, daily_record)

        return {
            "archive_id": f"{pk}:{vdate}:v{ver_num}",
            "patient_key": pk,
            "visit_date": vdate,
            "version": ver_num,
            "version_id": version_id,
            "version_count": len(all_versions),
            "version_json_path": str(ver_json_path),
            "version_md_path": str(ver_md_path),
            "daily_json_path": daily_info["daily_json_path"],
            "daily_md_path": daily_info["daily_md_path"],
            "consolidation_state": daily_info["consolidation_state"],
            "sha256": daily_info["sha256"],
            "daily_record": daily_record,
        }

    def get_patient_index(self, patient_key: str) -> Optional[Dict[str, Any]]:
        pk = sanitize_patient_key(patient_key)
        idx_path = self._patient_dir(pk) / "index.json"
        if not idx_path.is_file():
            return None
        return json.loads(idx_path.read_text(encoding="utf-8"))

    def get_daily_archive(
        self,
        patient_key: str,
        visit_date: str,
        *,
        fmt: str = "json",
    ) -> Optional[Any]:
        pk = sanitize_patient_key(patient_key)
        vdate = validate_visit_date(visit_date)
        pdir = self._patient_dir(pk)
        if fmt == "md":
            md_path = pdir / f"{vdate}.md"
            return md_path.read_text(encoding="utf-8") if md_path.is_file() else None
        json_path = pdir / f"{vdate}.json"
        if not json_path.is_file():
            return None
        return json.loads(json_path.read_text(encoding="utf-8"))

    def compute_stats(
        self,
        *,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        patient_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """彙整跨次病患歸檔統計（供 Elcinsurrence 內部統計與 Doctor Toolbox 報表）。"""
        d_from = validate_visit_date(date_from) if date_from else None
        d_to = validate_visit_date(date_to) if date_to else None

        patients = [sanitize_patient_key(patient_key)] if patient_key else self.list_patients()
        light_counts = {"GREEN": 0, "YELLOW": 0, "RED": 0, "UNKNOWN": 0}
        total_visits = 0
        total_versions = 0
        total_overrides = 0
        total_selfpay_rec = 0
        total_selfpay_acc = 0
        finalized_days = 0
        active_patients = 0

        for pk in patients:
            idx = self.get_patient_index(pk)
            if not idx:
                continue
            matched_for_patient = 0
            for vdate, info in (idx.get("visits") or {}).items():
                if d_from and vdate < d_from:
                    continue
                if d_to and vdate > d_to:
                    continue
                matched_for_patient += 1
                total_visits += 1
                total_versions += int(info.get("version_count") or 1)
                total_overrides += int(info.get("override_count") or 0)
                total_selfpay_rec += int(info.get("selfpay_recommended_count") or 0)
                total_selfpay_acc += int(info.get("selfpay_accepted_count") or 0)
                if info.get("consolidation_state") == "nightly_finalized":
                    finalized_days += 1
                light = str(info.get("audit_light") or "UNKNOWN").upper()
                light_counts[light if light in light_counts else "UNKNOWN"] += 1
            if matched_for_patient > 0:
                active_patients += 1

        return {
            "patient_count": active_patients,
            "visit_day_count": total_visits,
            "total_version_count": total_versions,
            "nightly_finalized_count": finalized_days,
            "light_distribution": light_counts,
            "override_count": total_overrides,
            "selfpay_recommended_count": total_selfpay_rec,
            "selfpay_accepted_count": total_selfpay_acc,
            "date_from": d_from,
            "date_to": d_to,
        }


_DEFAULT_STORE: Optional[PatientArchiveStore] = None


def get_default_archive_store() -> PatientArchiveStore:
    """取得預設單例 PatientArchiveStore（環境變數改變時自動重建以利測試隔離）。"""
    global _DEFAULT_STORE
    expected = _default_archive_root()
    if _DEFAULT_STORE is None or _DEFAULT_STORE.base_dir != expected:
        _DEFAULT_STORE = PatientArchiveStore(expected)
    return _DEFAULT_STORE
