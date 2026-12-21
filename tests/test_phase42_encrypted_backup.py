"""Phase 42 Workstream A: 夜間端對端加密雲端備份測試。"""

from __future__ import annotations

from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tarfile
import pytest

from elc_audit_engine import encrypted_backup as eb


def _make_sample_data(root: Path) -> tuple[Path, Path]:
    data_dir = root / "data"
    (data_dir / "db").mkdir(parents=True)
    (data_dir / "vault").mkdir(parents=True)
    (data_dir / "cycles").mkdir(parents=True)
    (root / "config").mkdir(parents=True)

    db_path = data_dir / "db" / "cases.sqlite3"
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute("CREATE TABLE cases (id TEXT PRIMARY KEY, note TEXT)")
        conn.execute("INSERT INTO cases VALUES ('C001', '測試病歷')")
        conn.commit()

    (data_dir / "vault" / "secret_audio.opus").write_bytes(b"OPUSDATA")
    (data_dir / "cycles" / "chunk.wav").write_bytes(b"WAVDATA")
    cfg = root / "config" / "facility.json"
    cfg.write_text(json.dumps({"facility_code": "1234567890"}), encoding="utf-8")
    return data_dir, cfg


def test_keygen_permissions_and_no_overwrite(tmp_path: Path):
    key_path = tmp_path / "backup.key"
    eb.generate_key_file(key_path)
    assert key_path.exists()
    content = key_path.read_text(encoding="utf-8")
    assert len(content.strip()) == 64
    assert (key_path.stat().st_mode & 0o777) == 0o600

    with pytest.raises(FileExistsError):
        eb.generate_key_file(key_path, force=False)

    eb.generate_key_file(key_path, force=True)


def test_backup_verify_restore_and_vault_exclusion(tmp_path: Path):
    data_dir, cfg = _make_sample_data(tmp_path)
    key_path = tmp_path / "backup.key"
    eb.generate_key_file(key_path)
    out_dir = tmp_path / "enc_out"

    res = eb.create_encrypted_backup(
        data_dir=data_dir,
        output_dir=out_dir,
        key_file=key_path,
        stamp="20261216T020000",
        config_file=cfg,
        include_vault=False,
    )
    enc_path = res["archive_path"]
    man_path = res["manifest_path"]
    assert enc_path.exists()
    assert man_path.exists()

    # 私有暫存目錄應已清除
    staging = out_dir / ".staging"
    if staging.exists():
        assert list(staging.iterdir()) == []

    v_res = eb.verify_encrypted_backup(enc_path, key_path, man_path)
    assert v_res["verified"] is True

    restore_dir = tmp_path / "restored"
    r_res = eb.restore_encrypted_backup(enc_path, key_path, restore_dir, manifest_path=man_path)
    assert r_res["restored"] is True
    assert (restore_dir / "data" / "db" / "cases.sqlite3").exists()
    assert (restore_dir / "config" / "facility.json").exists()
    # 預設排除 vault 與 cycles
    assert not (restore_dir / "data" / "vault" / "secret_audio.opus").exists()
    assert not (restore_dir / "data" / "cycles" / "chunk.wav").exists()

    # include_vault=True 時納入
    out_dir2 = tmp_path / "enc_out_vault"
    res2 = eb.create_encrypted_backup(
        data_dir=data_dir,
        output_dir=out_dir2,
        key_file=key_path,
        stamp="20261216T020001",
        config_file=cfg,
        include_vault=True,
    )
    restore_dir2 = tmp_path / "restored_vault"
    eb.restore_encrypted_backup(res2["archive_path"], key_path, restore_dir2)
    assert (restore_dir2 / "data" / "vault" / "secret_audio.opus").exists()


def test_tamper_1_byte_and_wrong_key_fail_closed(tmp_path: Path):
    data_dir, cfg = _make_sample_data(tmp_path)
    key_path = tmp_path / "backup.key"
    eb.generate_key_file(key_path)
    wrong_key = tmp_path / "wrong.key"
    eb.generate_key_file(wrong_key)
    out_dir = tmp_path / "enc_out"

    res = eb.create_encrypted_backup(
        data_dir=data_dir,
        output_dir=out_dir,
        key_file=key_path,
        stamp="20261216T020000",
        config_file=cfg,
    )
    enc_path = res["archive_path"]

    # 錯誤金鑰應於 HMAC 階段拒絕
    with pytest.raises(ValueError, match="HMAC"):
        eb.verify_encrypted_backup(enc_path, wrong_key)

    # 竄改 1 byte 應於 SHA-256 / HMAC 階段拒絕
    raw = bytearray(enc_path.read_bytes())
    raw[-1] ^= 0x01
    enc_path.write_bytes(bytes(raw))
    with pytest.raises(ValueError):
        eb.verify_encrypted_backup(enc_path, key_path)


def test_malicious_tar_members_rejected(tmp_path: Path):
    evil_tar = tmp_path / "evil.tar.gz"
    src_file = tmp_path / "payload.txt"
    src_file.write_text("hi", encoding="utf-8")

    with tarfile.open(str(evil_tar), "w:gz") as tf:
        tf.add(str(src_file), arcname="../evil.txt")

    with tarfile.open(str(evil_tar), "r:gz") as tf:
        with pytest.raises(ValueError, match="路徑穿越"):
            eb._validate_tar_members(tf)

    symlink_tar = tmp_path / "sym.tar.gz"
    ti = tarfile.TarInfo("sym_link")
    ti.type = tarfile.SYMTYPE
    ti.linkname = "/etc/passwd"
    with tarfile.open(str(symlink_tar), "w:gz") as tf:
        tf.addfile(ti)

    with tarfile.open(str(symlink_tar), "r:gz") as tf:
        with pytest.raises(ValueError, match="不安全連結"):
            eb._validate_tar_members(tf)


def test_local_upload_retention_and_status_zero_phi(tmp_path: Path):
    data_dir, cfg = _make_sample_data(tmp_path)
    key_path = tmp_path / "backup.key"
    eb.generate_key_file(key_path)
    out_dir = tmp_path / "enc_out"
    cloud_dir = tmp_path / "cloud_mirror"
    status_file = tmp_path / "logs" / "encrypted-backup-status.json"

    # 建立一個 10 天前的舊備份
    old_stamp = (datetime.now() - timedelta(days=10)).strftime("%Y%m%dT%H%M%S")
    eb.create_encrypted_backup(
        data_dir=data_dir,
        output_dir=out_dir,
        key_file=key_path,
        stamp=old_stamp,
        config_file=cfg,
    )

    rc = eb.run_encrypted_backup(
        data_dir=data_dir,
        output_dir=out_dir,
        key_file=key_path,
        cloud_target=f"local://{cloud_dir}",
        retention_days=7,
        status_file=status_file,
        stamp=datetime.now().strftime("%Y%m%dT%H%M%S"),
        config_file=cfg,
    )
    assert rc == 0
    assert not (out_dir / f"elc-backup-{old_stamp}.tar.gz.enc").exists()
    assert len(list(cloud_dir.glob("*.tar.gz.enc"))) == 1


def test_backup_includes_clinical_photos_and_size_warning(tmp_path: Path, monkeypatch):
    """驗證 clinical_photos/ 與 db/clinical_photos.sqlite3 皆被打包涵蓋，且超過閾值會標記 size_warning。"""
    data_dir = tmp_path / "data"
    (data_dir / "db").mkdir(parents=True)
    (data_dir / "clinical_photos" / "3503190424" / "inc-1").mkdir(parents=True)
    photo_file = data_dir / "clinical_photos" / "3503190424" / "inc-1" / "sample.jpg"
    photo_file.write_bytes(b"\xff\xd8\xff\xe0" + b"x" * 2048)
    photo_db = data_dir / "db" / "clinical_photos.sqlite3"
    with sqlite3.connect(str(photo_db)) as conn:
        conn.execute("CREATE TABLE clinical_photos (photo_id TEXT PRIMARY KEY)")
        conn.execute("INSERT INTO clinical_photos VALUES ('p1')")
        conn.commit()

    key_file = tmp_path / "backup.key"
    eb.generate_key_file(key_file)
    out_dir = tmp_path / "out"
    restore_dir = tmp_path / "restore"

    monkeypatch.setenv("ELC_BACKUP_WARN_BYTES", "16")
    result = eb.create_encrypted_backup(
        data_dir=data_dir,
        output_dir=out_dir,
        key_file=key_file,
        stamp="20261221T000000",
        include_vault=False,
    )
    assert result["manifest"]["size_warning"] is True
    assert result["manifest"]["warn_threshold_bytes"] == 16

    eb.restore_encrypted_backup(
        result["archive_path"],
        key_file,
        restore_dir,
        manifest_path=result["manifest_path"],
    )
    assert (restore_dir / "data" / "clinical_photos" / "3503190424" / "inc-1" / "sample.jpg").is_file()
    assert (restore_dir / "data" / "db" / "clinical_photos.sqlite3").is_file()

    st_text = status_file.read_text(encoding="utf-8")
    st_json = json.loads(st_text)
    assert st_json["status"] == "success"
    assert st_json["uploaded"] is True
    assert "測試病歷" not in st_text


def test_backup_sh_cloud_only_and_cli(tmp_path: Path):
    data_dir, cfg = _make_sample_data(tmp_path)
    key_path = tmp_path / "backup.key"

    # CLI keygen
    p_key = subprocess.run(
        [sys.executable, "-m", "elc_audit_engine.encrypted_backup", "keygen", "--out", str(key_path)],
        capture_output=True,
        text=True,
    )
    assert p_key.returncode == 0

    out_dir = tmp_path / "enc_out"
    cloud_dir = tmp_path / "cloud_dir"
    status_file = tmp_path / "enc_status.json"

    env = os.environ.copy()
    env.pop("ELC_BACKUP_ROOT", None)
    env["ELC_DATA_DIR"] = str(data_dir)
    env["ELC_BACKUP_KEY_FILE"] = str(key_path)
    env["ELC_ENCRYPTED_BACKUP_DIR"] = str(out_dir)
    env["ELC_CLOUD_BACKUP_TARGET"] = f"local://{cloud_dir}"
    env["ELC_ENCRYPTED_BACKUP_STATUS_FILE"] = str(status_file)

    p_sh = subprocess.run(["bash", "deploy/backup.sh"], env=env, capture_output=True, text=True)
    assert p_sh.returncode == 0, f"STDERR: {p_sh.stderr}"
    assert len(list(cloud_dir.glob("*.tar.gz.enc"))) == 1


def test_backup_includes_clinical_photos_and_size_warning(tmp_path: Path, monkeypatch):
    """驗證 clinical_photos/ 與 db/clinical_photos.sqlite3 皆被打包涵蓋，且超過閾值會標記 size_warning。"""
    data_dir = tmp_path / "data"
    (data_dir / "db").mkdir(parents=True)
    (data_dir / "clinical_photos" / "3503190424" / "inc-1").mkdir(parents=True)
    photo_file = data_dir / "clinical_photos" / "3503190424" / "inc-1" / "sample.jpg"
    photo_file.write_bytes(b"\xff\xd8\xff\xe0" + b"x" * 2048)
    photo_db = data_dir / "db" / "clinical_photos.sqlite3"
    with sqlite3.connect(str(photo_db)) as conn:
        conn.execute("CREATE TABLE clinical_photos (photo_id TEXT PRIMARY KEY)")
        conn.execute("INSERT INTO clinical_photos VALUES ('p1')")
        conn.commit()

    key_file = tmp_path / "backup.key"
    eb.generate_key_file(key_file)
    out_dir = tmp_path / "out"
    restore_dir = tmp_path / "restore"

    monkeypatch.setenv("ELC_BACKUP_WARN_BYTES", "16")
    result = eb.create_encrypted_backup(
        data_dir=data_dir,
        output_dir=out_dir,
        key_file=key_file,
        stamp="20261221T000000",
        include_vault=False,
    )
    assert result["manifest"]["size_warning"] is True
    assert result["manifest"]["warn_threshold_bytes"] == 16

    eb.restore_encrypted_backup(
        result["archive_path"],
        key_file,
        restore_dir,
        manifest_path=result["manifest_path"],
    )
    assert (restore_dir / "data" / "clinical_photos" / "3503190424" / "inc-1" / "sample.jpg").is_file()
    assert (restore_dir / "data" / "db" / "clinical_photos.sqlite3").is_file()
