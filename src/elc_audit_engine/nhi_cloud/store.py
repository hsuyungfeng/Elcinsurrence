"""健保雲端病歷獨立 SQLite 儲存層（WAL 模式、0600 權限、嚴格 3 取 2 核對與 TTL 清理）。"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import sqlite3
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from .identity import (
    compute_identity_hmacs,
    load_or_create_secrets,
    mask_display,
)

DEFAULT_TTL_DAYS = 7
DEFAULT_DB_PATH = Path(__file__).resolve().parents[3] / "data" / "db" / "nhi_cloud.sqlite3"

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS nhi_cloud_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    source_pc TEXT NOT NULL DEFAULT '',
    captured_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    name_hmac TEXT NOT NULL DEFAULT '',
    id_hmac TEXT NOT NULL DEFAULT '',
    dob_hmac TEXT NOT NULL DEFAULT '',
    masked_label TEXT NOT NULL DEFAULT '',
    records_json TEXT NOT NULL DEFAULT '{}',
    summary_status TEXT NOT NULL DEFAULT 'pending',
    summary_text TEXT NOT NULL DEFAULT '',
    summary_source TEXT NOT NULL DEFAULT '',
    summary_updated_at TEXT NOT NULL DEFAULT '',
    dedup_hash TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_nhi_cloud_expires ON nhi_cloud_snapshots(expires_at);
CREATE INDEX IF NOT EXISTS idx_nhi_cloud_captured ON nhi_cloud_snapshots(captured_at DESC);
CREATE INDEX IF NOT EXISTS idx_nhi_cloud_name_hmac ON nhi_cloud_snapshots(name_hmac);
CREATE INDEX IF NOT EXISTS idx_nhi_cloud_id_hmac ON nhi_cloud_snapshots(id_hmac);
CREATE INDEX IF NOT EXISTS idx_nhi_cloud_dob_hmac ON nhi_cloud_snapshots(dob_hmac);
"""


def _utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _iso_utc(dt: datetime.datetime) -> str:
    return dt.astimezone(datetime.timezone.utc).isoformat()


class NhiCloudStore:
    """獨立管理 data/db/nhi_cloud.sqlite3 的儲存層，絕不碰觸 cases.sqlite3。"""

    def __init__(
        self,
        db_path: Optional[Path] = None,
        hmac_key: Optional[str] = None,
        ttl_days: int = DEFAULT_TTL_DAYS,
    ) -> None:
        self.db_path = Path(db_path) if db_path else DEFAULT_DB_PATH
        self.ttl_days = ttl_days
        if hmac_key:
            self.hmac_key = hmac_key
        else:
            self.hmac_key = load_or_create_secrets()["hmac_key"]
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def _init_db(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(_SCHEMA_SQL)
        try:
            os.chmod(self.db_path, 0o600)
        except OSError:
            pass

    def ingest_snapshot(
        self,
        *,
        name: Optional[str] = None,
        national_id: Optional[str] = None,
        dob: Optional[str] = None,
        records: Optional[Dict[str, Any]] = None,
        source_pc: str = "",
        captured_at: Optional[datetime.datetime] = None,
    ) -> Dict[str, Any]:
        """寫入一筆健保雲端快照（自動清理過期資料）。"""
        now = captured_at or _utc_now()
        expires = now + datetime.timedelta(days=self.ttl_days)
        hmacs = compute_identity_hmacs(name, national_id, dob, self.hmac_key)
        masked = mask_display(name, national_id, dob)
        records_payload = records if isinstance(records, dict) else {}
        records_json = json.dumps(records_payload, ensure_ascii=False, sort_keys=True)
        dedup_hash = hashlib.sha256(
            f"{hmacs['name_hmac']}|{hmacs['id_hmac']}|{hmacs['dob_hmac']}|{records_json}".encode("utf-8")
        ).hexdigest()
        snapshot_id = uuid.uuid4().hex

        with self._lock, self._connect() as conn:
            conn.execute(
                "DELETE FROM nhi_cloud_snapshots WHERE expires_at < ?",
                (_iso_utc(now),),
            )
            conn.execute(
                """
                INSERT INTO nhi_cloud_snapshots (
                    snapshot_id, source_pc, captured_at, expires_at,
                    name_hmac, id_hmac, dob_hmac, masked_label,
                    records_json, summary_status, summary_text,
                    summary_source, summary_updated_at, dedup_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', '', '', '', ?)
                """,
                (
                    snapshot_id,
                    str(source_pc or "")[:64],
                    _iso_utc(now),
                    _iso_utc(expires),
                    hmacs["name_hmac"],
                    hmacs["id_hmac"],
                    hmacs["dob_hmac"],
                    masked,
                    records_json,
                    dedup_hash,
                ),
            )

        return {
            "snapshot_id": snapshot_id,
            "masked_label": masked,
            "captured_at": _iso_utc(now),
            "expires_at": _iso_utc(expires),
            "summary_status": "pending",
        }

    def update_summary(
        self,
        snapshot_id: str,
        *,
        summary_text: str,
        summary_source: str,
        summary_status: str = "ready",
    ) -> None:
        """更新快照的一年份疾病摘要與來源標記。"""
        now_iso = _iso_utc(_utc_now())
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE nhi_cloud_snapshots
                SET summary_status = ?, summary_text = ?, summary_source = ?, summary_updated_at = ?
                WHERE snapshot_id = ?
                """,
                (summary_status, summary_text, summary_source, now_iso, snapshot_id),
            )

    def get_snapshot(self, snapshot_id: str, include_records: bool = False) -> Optional[Dict[str, Any]]:
        """依 snapshot_id 查詢單筆快照（預設不回傳原始病歷明細）。"""
        now_iso = _iso_utc(_utc_now())
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM nhi_cloud_snapshots WHERE snapshot_id = ? AND expires_at >= ?",
                (snapshot_id, now_iso),
            ).fetchone()
        if not row:
            return None
        return self._row_to_public(row, include_records=include_records)

    def match_patient_2of3(
        self,
        *,
        name: Optional[str] = None,
        national_id: Optional[str] = None,
        dob: Optional[str] = None,
    ) -> Dict[str, Any]:
        """嚴格三取二病患核對（fail-closed 防跨人混淆）。"""
        q_hmacs = compute_identity_hmacs(name, national_id, dob, self.hmac_key)
        provided_fields = [k for k, v in q_hmacs.items() if v]
        if len(provided_fields) < 2:
            return {"matched": False, "reason": "insufficient_fields"}

        now_iso = _iso_utc(_utc_now())
        clauses = []
        params: List[str] = [now_iso]
        for field in ("name_hmac", "id_hmac", "dob_hmac"):
            if q_hmacs[field]:
                clauses.append(f"({field} != '' AND {field} = ?)")
                params.append(q_hmacs[field])

        sql = f"""
            SELECT * FROM nhi_cloud_snapshots
            WHERE expires_at >= ? AND ({' OR '.join(clauses)})
            ORDER BY captured_at DESC
        """
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()

        candidates: List[tuple[int, List[str], sqlite3.Row]] = []
        field_labels = {
            "name_hmac": "name",
            "id_hmac": "national_id",
            "dob_hmac": "dob",
        }
        for row in rows:
            matched: List[str] = []
            for field in ("name_hmac", "id_hmac", "dob_hmac"):
                if q_hmacs[field] and row[field] and row[field] == q_hmacs[field]:
                    matched.append(field_labels[field])
            if len(matched) >= 2:
                candidates.append((len(matched), matched, row))

        if not candidates:
            return {"matched": False, "reason": "not_found"}

        max_score = max(score for score, _, _ in candidates)
        top = [(matched, row) for score, matched, row in candidates if score == max_score]

        # 防跨人混淆：若最高命中集合中出現 >=2 個互異的非空 id_hmac → ambiguous_conflict
        distinct_ids = {row["id_hmac"] for _, row in top if row["id_hmac"]}
        if len(distinct_ids) >= 2:
            return {"matched": False, "reason": "ambiguous_conflict"}

        # 若僅命中 name+dob 且候選中有 >=2 筆 id_hmac 皆空且屬不同來源／遮罩標籤 → ambiguous_conflict
        if max_score == 2 and all(m == ["name", "dob"] for m, _ in top):
            empty_id_rows = [row for _, row in top if not row["id_hmac"]]
            if len(empty_id_rows) >= 2:
                identities = {(r["masked_label"], r["source_pc"]) for r in empty_id_rows}
                if len(identities) >= 2:
                    return {"matched": False, "reason": "ambiguous_conflict"}

        best_matched, best_row = top[0]
        return {
            "matched": True,
            "matched_fields": best_matched,
            "matched_fields_count": len(best_matched),
            "snapshot": self._row_to_public(best_row, include_records=False),
        }

    def list_recent_masked(self, hours: int = 24, limit: int = 50) -> List[Dict[str, Any]]:
        """列出近期未過期快照的遮罩清單與摘要狀態（零完整個資）。"""
        now = _utc_now()
        since_iso = _iso_utc(now - datetime.timedelta(hours=max(1, hours)))
        now_iso = _iso_utc(now)
        safe_limit = max(1, min(int(limit), 200))
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM nhi_cloud_snapshots
                WHERE expires_at >= ? AND captured_at >= ?
                ORDER BY captured_at DESC
                LIMIT ?
                """,
                (now_iso, since_iso, safe_limit),
            ).fetchall()
        return [self._row_to_public(r, include_records=False) for r in rows]

    def purge_expired(self) -> int:
        """刪除已過期快照並回傳刪除筆數。"""
        now_iso = _iso_utc(_utc_now())
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM nhi_cloud_snapshots WHERE expires_at < ?",
                (now_iso,),
            )
            return int(cur.rowcount or 0)

    @staticmethod
    def _row_to_public(row: sqlite3.Row, include_records: bool = False) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "snapshot_id": row["snapshot_id"],
            "source_pc": row["source_pc"],
            "captured_at": row["captured_at"],
            "expires_at": row["expires_at"],
            "masked_label": row["masked_label"],
            "summary_status": row["summary_status"],
            "summary_text": row["summary_text"],
            "summary_source": row["summary_source"],
            "summary_updated_at": row["summary_updated_at"],
        }
        if include_records:
            try:
                payload["records"] = json.loads(row["records_json"] or "{}")
            except json.JSONDecodeError:
                payload["records"] = {}
        return payload


_DEFAULT_STORE: Optional[NhiCloudStore] = None
_DEFAULT_STORE_LOCK = threading.Lock()


def get_default_nhi_cloud_store() -> NhiCloudStore:
    """取得行程級預設 NhiCloudStore（單例）。"""
    global _DEFAULT_STORE
    with _DEFAULT_STORE_LOCK:
        if _DEFAULT_STORE is None:
            _DEFAULT_STORE = NhiCloudStore()
        return _DEFAULT_STORE
