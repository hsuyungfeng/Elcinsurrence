"""測試健保雲端病歷識別正規化、HMAC 盲索引、嚴格 3 取 2 核對與 TTL 清理（全合成資料）。"""

from __future__ import annotations

import datetime
import stat
from pathlib import Path

from elc_audit_engine.nhi_cloud import (
    NhiCloudStore,
    compute_identity_hmacs,
    load_or_create_secrets,
    mask_display,
    normalize_dob,
    normalize_name,
    normalize_national_id,
)


def test_normalize_name_and_id():
    assert normalize_name("　王　大 明 ") == "王大明"
    assert normalize_national_id(" a123 456 789 ") == "A123456789"
    assert normalize_national_id("AB12345678") == "AB12345678"
    assert normalize_national_id("INVALID") == ""


def test_normalize_dob_roc_and_ad():
    assert normalize_dob("1980-05-09") == "1980-05-09"
    assert normalize_dob("1980/5/9") == "1980-05-09"
    assert normalize_dob("19800509") == "1980-05-09"
    assert normalize_dob("069-05-09") == "1980-05-09"
    assert normalize_dob("69/05/09") == "1980-05-09"
    assert normalize_dob("0690509") == "1980-05-09"
    assert normalize_dob("113年02月29日") == "2024-02-29"
    assert normalize_dob("112-02-29") is None
    assert normalize_dob("bad-date") is None


def test_secrets_isolation_and_permissions(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("ELC_NHI_CLOUD_HMAC_KEY", raising=False)
    monkeypatch.delenv("ELC_NHI_CLOUD_EXTENSION_TOKEN", raising=False)
    sec_path = tmp_path / "cfg" / "nhi_cloud.secrets.json"
    s1 = load_or_create_secrets(sec_path)
    s2 = load_or_create_secrets(sec_path)
    assert s1 == s2
    assert len(s1["hmac_key"]) >= 32
    assert len(s1["extension_token"]) >= 20
    mode = stat.S_IMODE(sec_path.stat().st_mode)
    assert mode == 0o600


def test_mask_display_hides_full_phi():
    masked = mask_display("王大明", "A123456789", "069-05-09")
    assert "王大明" not in masked
    assert "A123456789" not in masked
    assert "1980-05-09" not in masked
    assert "王○明" in masked
    assert "A123***789" in masked
    assert "1980-05-**" in masked


def test_match_2of3_and_ambiguous_conflict(tmp_path: Path):
    store = NhiCloudStore(db_path=tmp_path / "nhi.sqlite3", hmac_key="test-key-1234567890")
    store.ingest_snapshot(
        name="王大明",
        national_id="A123456789",
        dob="069-05-09",
        records={"diagnoses": ["高血壓"]},
        source_pc="REG-01",
    )

    # 僅 1 欄位 -> fail-closed
    assert store.match_patient_2of3(name="王大明")["reason"] == "insufficient_fields"

    # 3 取 2 命中（民國生日＋姓名）
    hit = store.match_patient_2of3(name="王 大 明", dob="1980-05-09")
    assert hit["matched"] is True
    assert hit["matched_fields_count"] == 2

    # 新增同名同生日但不同身分證 -> 僅查 name+dob 必須 ambiguous_conflict
    store.ingest_snapshot(
        name="王大明",
        national_id="B223456789",
        dob="1980-05-09",
        records={"diagnoses": ["糖尿病"]},
        source_pc="REG-02",
    )
    conflict = store.match_patient_2of3(name="王大明", dob="1980-05-09")
    assert conflict["matched"] is False
    assert conflict["reason"] == "ambiguous_conflict"

    # 加入身分證 -> 精準區分並命中 3 欄位
    exact = store.match_patient_2of3(name="王大明", national_id="B223456789", dob="1980-05-09")
    assert exact["matched"] is True
    assert exact["matched_fields_count"] == 3


def test_ttl_purge(tmp_path: Path):
    store = NhiCloudStore(db_path=tmp_path / "nhi.sqlite3", hmac_key="test-key-1234567890", ttl_days=7)
    old_time = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=10)
    store.ingest_snapshot(
        name="李小華",
        national_id="C123456789",
        dob="1990-01-01",
        captured_at=old_time,
    )
    assert store.purge_expired() == 1
    assert store.list_recent_masked(hours=24 * 30) == []


def test_compute_identity_hmacs_domain_separation():
    h = compute_identity_hmacs("王大明", "A123456789", "0690509", "k")
    assert h["name_hmac"] and h["id_hmac"] and h["dob_hmac"]
    assert len({h["name_hmac"], h["id_hmac"], h["dob_hmac"]}) == 3
