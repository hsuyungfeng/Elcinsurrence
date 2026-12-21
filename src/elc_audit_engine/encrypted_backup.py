"""夜間端對端加密雲端災備模組（Phase 42 Workstream A）。

提供零外部 Python 套件依賴的 Encrypt-then-MAC 加密備份、可插拔雲端上傳
（local://、rclone://、cmd://）、7 天地端滾動留存，以及獨立 verify/restore/keygen CLI。
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

FORMAT_VERSION = 1
CIPHER_NAME = "aes-256-cbc+hmac-sha256"
PBKDF2_ITERATIONS = 600000
_CHUNK_SIZE = 65536
_STAMP_RE = re.compile(r"^elc-backup-(\d{8}T\d{6})\.tar\.gz\.enc$")
_FORBIDDEN_CMD_CHARS = set(";|&\n\r><`$")


def sha256_file(path: Path) -> str:
    """以 64 KiB 分塊串流計算檔案 SHA-256。"""
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(_CHUNK_SIZE)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def generate_key_file(path: Path, force: bool = False) -> Path:
    """產生 32 bytes 隨機熵（64 字元小寫 hex + 換行）並以 0o600 原子寫入。"""
    target = Path(path)
    if target.exists() and not force:
        raise FileExistsError(f"金鑰檔已存在，拒絕覆寫: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    key_text = secrets.token_hex(32) + "\n"
    tmp_path = target.with_name(f".{target.name}.tmp.{os.getpid()}")
    tmp_path.write_text(key_text, encoding="utf-8")
    os.chmod(tmp_path, 0o600)
    os.replace(str(tmp_path), str(target))
    os.chmod(target, 0o600)
    return target


def read_key_bytes(key_file: Path) -> bytes:
    """讀取金鑰檔第一行（與 OpenSSL -pass file: 一致），要求至少 32 bytes。"""
    kf = Path(key_file)
    if not kf.exists() or not kf.is_file():
        raise FileNotFoundError(f"找不到備份金鑰檔: {kf}")
    raw = kf.read_bytes()
    lines = raw.splitlines()
    if not lines:
        raise ValueError(f"備份金鑰檔為空: {kf}")
    key_bytes = lines[0].strip()
    if len(key_bytes) < 32:
        raise ValueError(f"備份金鑰長度不足 32 bytes: {kf}")
    return key_bytes


def derive_mac_key(key_bytes: bytes) -> bytes:
    """自加密金鑰衍生獨立 HMAC-SHA256 金鑰。"""
    return hashlib.sha256(b"elc-backup-mac-v1:" + key_bytes).digest()


def compute_ciphertext_hmac(archive_filename: str, archive_path: Path, mac_key: bytes) -> str:
    """計算密文 HMAC-SHA256（綁定檔名與完整密文串流）。"""
    mac = hmac.new(mac_key, digestmod=hashlib.sha256)
    mac.update(b"elc-backup-v1\n")
    mac.update(archive_filename.encode("utf-8"))
    mac.update(b"\n")
    with Path(archive_path).open("rb") as f:
        while True:
            chunk = f.read(_CHUNK_SIZE)
            if not chunk:
                break
            mac.update(chunk)
    return mac.hexdigest()


def _make_private_staging_dir(staging_parent: Path) -> Path:
    staging_parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        os.chmod(staging_parent, 0o700)
    except OSError:
        pass
    sub = Path(tempfile.mkdtemp(prefix="elc_enc_", dir=str(staging_parent)))
    os.chmod(sub, 0o700)
    return sub


def collect_backup_archive(
    data_dir: Path,
    tar_gz_path: Path,
    *,
    config_file: Optional[Path] = None,
    include_vault: bool = False,
    staging_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """收集 data_dir（SQLite 使用 Online Backup API）與選填 config_file，打包為確定性 tar.gz。"""
    data_path = Path(data_dir)
    entries: List[tuple[str, Path]] = []

    owned_staging: Optional[Path] = None
    if staging_dir is None:
        owned_staging = _make_private_staging_dir(Path(tar_gz_path).parent)
        snap_root = owned_staging
    else:
        snap_root = Path(staging_dir)

    try:
        if data_path.exists():
            for root_str, dirnames, files in os.walk(str(data_path)):
                root_p = Path(root_str)
                rel_dir = root_p.relative_to(data_path)
                if not include_vault:
                    dirnames[:] = sorted(
                        d for d in dirnames
                        if not (rel_dir == Path(".") and d in {"vault", "cycles"})
                    )
                else:
                    dirnames.sort()

                for fname in sorted(files):
                    if fname.endswith(("-wal", "-shm", "-journal", ".tmp")):
                        continue
                    file_p = root_p / fname
                    if not file_p.is_file():
                        continue
                    rel_parts = file_p.relative_to(data_path).parts
                    arcname = "data/" + "/".join(rel_parts)
                    if fname.endswith((".sqlite3", ".db")):
                        snap_p = snap_root / f"snap_{len(entries)}_{fname}"
                        with sqlite3.connect(str(file_p)) as src_conn, sqlite3.connect(str(snap_p)) as dst_conn:
                            src_conn.backup(dst_conn)
                        entries.append((arcname, snap_p))
                    else:
                        entries.append((arcname, file_p))

        if config_file is not None:
            cfg_p = Path(config_file)
            if cfg_p.exists() and cfg_p.is_file():
                entries.append(("config/facility.json", cfg_p))

        entries.sort(key=lambda item: item[0])

        with tarfile.open(str(tar_gz_path), "w:gz") as tf:
            for arcname, src_path in entries:
                tf.add(str(src_path), arcname=arcname, recursive=False)

        plaintext_sha = sha256_file(tar_gz_path)
        return {
            "plaintext_sha256": plaintext_sha,
            "file_count": len(entries),
        }
    finally:
        if owned_staging is not None:
            shutil.rmtree(owned_staging, ignore_errors=True)


def _atomic_write_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(str(tmp), str(path))


def create_encrypted_backup(
    *,
    data_dir: Path,
    output_dir: Path,
    key_file: Path,
    stamp: Optional[str] = None,
    config_file: Optional[Path] = None,
    include_vault: bool = False,
    staging_parent: Optional[Path] = None,
) -> Dict[str, Any]:
    """建立加密備份 .tar.gz.enc 與對應 .manifest.json。"""
    key_bytes = read_key_bytes(key_file)
    mac_key = derive_mac_key(key_bytes)

    stamp_str = stamp or datetime.now().strftime("%Y%m%dT%H%M%S")
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    archive_name = f"elc-backup-{stamp_str}.tar.gz.enc"
    manifest_name = f"elc-backup-{stamp_str}.manifest.json"
    archive_path = out_dir / archive_name
    manifest_path = out_dir / manifest_name

    if staging_parent is None:
        env_tmp = os.environ.get("ELC_ENCRYPTED_BACKUP_TMPDIR", "").strip()
        staging_root = Path(env_tmp) if env_tmp else (out_dir / ".staging")
    else:
        staging_root = Path(staging_parent)

    work_dir = _make_private_staging_dir(staging_root)
    try:
        plain_tar = work_dir / f"elc-backup-{stamp_str}.tar.gz"
        tmp_enc = work_dir / f"{archive_name}.tmp"

        meta = collect_backup_archive(
            data_dir=data_dir,
            tar_gz_path=plain_tar,
            config_file=config_file,
            include_vault=include_vault,
            staging_dir=work_dir,
        )

        cmd = [
            "openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-iter", str(PBKDF2_ITERATIONS),
            "-salt", "-md", "sha256",
            "-in", str(plain_tar),
            "-out", str(tmp_enc),
            "-pass", f"file:{key_file}",
        ]
        subprocess.run(cmd, shell=False, check=True, capture_output=True)

        ciphertext_sha = sha256_file(tmp_enc)
        ciphertext_hmac = compute_ciphertext_hmac(archive_name, tmp_enc, mac_key)
        ciphertext_size = tmp_enc.stat().st_size

        # 原子寫入最終輸出目錄
        out_tmp_enc = out_dir / f".{archive_name}.tmp.{os.getpid()}"
        shutil.copyfile(str(tmp_enc), str(out_tmp_enc))
        os.replace(str(out_tmp_enc), str(archive_path))

        manifest = {
            "format_version": FORMAT_VERSION,
            "stamp": stamp_str,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "cipher": CIPHER_NAME,
            "pbkdf2_iterations": PBKDF2_ITERATIONS,
            "archive_name": archive_name,
            "plaintext_sha256": meta["plaintext_sha256"],
            "ciphertext_sha256": ciphertext_sha,
            "ciphertext_hmac_sha256": ciphertext_hmac,
            "ciphertext_size": ciphertext_size,
            "warn_threshold_bytes": int(os.environ.get("ELC_BACKUP_WARN_BYTES", str(2 * 1024 * 1024 * 1024))),
            "size_warning": ciphertext_size > int(os.environ.get("ELC_BACKUP_WARN_BYTES", str(2 * 1024 * 1024 * 1024))),
            "file_count": meta["file_count"],
            "include_vault": bool(include_vault),
        }
        if manifest["size_warning"]:
            logger.warning(
                "備份單包容量超過告警閾值：%s bytes > %s bytes",
                ciphertext_size,
                manifest["warn_threshold_bytes"],
            )
        _atomic_write_json(manifest_path, manifest)

        return {
            "archive_path": archive_path,
            "manifest_path": manifest_path,
            "manifest": manifest,
        }
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def upload_encrypted_backup(
    archive_path: Path,
    manifest_path: Path,
    cloud_target: str,
) -> Dict[str, Any]:
    """依 cloud_target scheme（local://、rclone://、cmd://）上傳加密備份與 manifest。"""
    target = (cloud_target or "").strip()
    if not target:
        return {"uploaded": False, "reason": "not_configured"}

    enc_p = Path(archive_path)
    man_p = Path(manifest_path)

    if target.startswith("local://"):
        dest_dir = Path(target[len("local://"):])
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest_enc = dest_dir / enc_p.name
        dest_man = dest_dir / man_p.name

        tmp_enc = dest_dir / f".{enc_p.name}.tmp.{os.getpid()}"
        shutil.copyfile(str(enc_p), str(tmp_enc))
        os.replace(str(tmp_enc), str(dest_enc))

        tmp_man = dest_dir / f".{man_p.name}.tmp.{os.getpid()}"
        shutil.copyfile(str(man_p), str(tmp_man))
        os.replace(str(tmp_man), str(dest_man))

        src_sha = sha256_file(enc_p)
        dst_sha = sha256_file(dest_enc)
        if src_sha != dst_sha:
            raise RuntimeError(f"local:// 上傳校驗失敗: SHA-256 不符 ({src_sha} != {dst_sha})")
        return {"uploaded": True, "scheme": "local", "target": str(dest_dir)}

    if target.startswith("rclone://"):
        if not shutil.which("rclone"):
            raise RuntimeError("找不到 rclone 執行檔，無法執行 rclone:// 上傳")
        remote_base = target[len("rclone://"):].rstrip("/")
        for src in (enc_p, man_p):
            subprocess.run(
                ["rclone", "copyto", str(src), f"{remote_base}/{src.name}"],
                shell=False,
                check=True,
                capture_output=True,
            )
        return {"uploaded": True, "scheme": "rclone", "target": remote_base}

    if target.startswith("cmd://"):
        raw_cmd = target[len("cmd://"):].strip()
        if not raw_cmd or any(ch in _FORBIDDEN_CMD_CHARS for ch in raw_cmd):
            raise ValueError("cmd:// 目標含不安全字元或為空")
        argv = shlex.split(raw_cmd)
        if not argv:
            raise ValueError("cmd:// 解析後為空")
        subprocess.run(
            argv + [str(enc_p), str(man_p)],
            shell=False,
            check=True,
            capture_output=True,
        )
        return {"uploaded": True, "scheme": "cmd", "target": argv[0]}

    raise ValueError(f"不支援的雲端備份目標 scheme: {target}")


def prune_local_backups(output_dir: Path, retention_days: int = 7) -> List[str]:
    """依檔名時間戳清理超過 retention_days 的舊備份，永遠保留最新至少 1 份。"""
    days = max(1, int(retention_days))
    out_dir = Path(output_dir)
    if not out_dir.exists():
        return []

    found: List[tuple[str, Path]] = []
    for item in out_dir.iterdir():
        m = _STAMP_RE.match(item.name)
        if m and item.is_file():
            found.append((m.group(1), item))

    if len(found) <= 1:
        return []

    found.sort(key=lambda x: x[0])
    cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y%m%dT%H%M%S")
    removed: List[str] = []

    # 永遠保留最後一筆（最新）
    for stamp_str, enc_path in found[:-1]:
        if stamp_str < cutoff:
            man_path = out_dir / f"elc-backup-{stamp_str}.manifest.json"
            enc_path.unlink(missing_ok=True)
            man_path.unlink(missing_ok=True)
            removed.append(enc_path.name)

    return removed


def _resolve_manifest_path(archive_path: Path, manifest_path: Optional[Path]) -> Path:
    if manifest_path is not None:
        return Path(manifest_path)
    name = archive_path.name
    if name.endswith(".tar.gz.enc"):
        return archive_path.with_name(name[:-len(".tar.gz.enc")] + ".manifest.json")
    return archive_path.with_suffix(".manifest.json")


def _validate_tar_members(tf: tarfile.TarFile) -> List[str]:
    members = tf.getmembers()
    names: List[str] = []
    for member in members:
        m_name = member.name
        if m_name.startswith("/") or m_name.startswith("\\"):
            raise ValueError(f"tar 成員含絕對路徑，拒絕解壓: {m_name}")
        parts = Path(m_name).parts
        if ".." in parts:
            raise ValueError(f"tar 成員含路徑穿越 ..，拒絕解壓: {m_name}")
        if member.issym() or member.islnk() or member.isdev() or member.ischr() or member.isblk() or member.isfifo():
            raise ValueError(f"tar 成員含不安全連結或裝置檔，拒絕解壓: {m_name}")
        names.append(m_name)
    return names


def verify_encrypted_backup(
    archive_path: Path,
    key_file: Path,
    manifest_path: Optional[Path] = None,
    *,
    staging_parent: Optional[Path] = None,
) -> Dict[str, Any]:
    """Fail-Closed 驗證加密備份：先驗 HMAC 與密文 SHA-256，通過後才解密並檢查 tar 成員。"""
    enc_p = Path(archive_path)
    man_p = _resolve_manifest_path(enc_p, manifest_path)
    if not enc_p.exists():
        raise FileNotFoundError(f"找不到加密備份檔: {enc_p}")
    if not man_p.exists():
        raise FileNotFoundError(f"找不到 manifest 檔: {man_p}")

    manifest = json.loads(man_p.read_text(encoding="utf-8"))
    if manifest.get("format_version") != FORMAT_VERSION:
        raise ValueError(f"不支援的 manifest 版本: {manifest.get('format_version')}")
    expected_name = manifest.get("archive_name")
    if expected_name != enc_p.name:
        raise ValueError(f"manifest 檔名不符: {expected_name} != {enc_p.name}")

    key_bytes = read_key_bytes(key_file)
    mac_key = derive_mac_key(key_bytes)

    actual_cipher_sha = sha256_file(enc_p)
    if not hmac.compare_digest(actual_cipher_sha, str(manifest.get("ciphertext_sha256", ""))):
        raise ValueError("密文 SHA-256 驗證失敗，檔案可能已損毀或遭竄改")

    actual_hmac = compute_ciphertext_hmac(enc_p.name, enc_p, mac_key)
    if not hmac.compare_digest(actual_hmac, str(manifest.get("ciphertext_hmac_sha256", ""))):
        raise ValueError("密文 HMAC-SHA256 驗證失敗，拒絕解密")

    if staging_parent is None:
        env_tmp = os.environ.get("ELC_ENCRYPTED_BACKUP_TMPDIR", "").strip()
        staging_root = Path(env_tmp) if env_tmp else (enc_p.parent / ".staging")
    else:
        staging_root = Path(staging_parent)

    work_dir = _make_private_staging_dir(staging_root)
    try:
        plain_tar = work_dir / "verified.tar.gz"
        cmd = [
            "openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-iter", str(PBKDF2_ITERATIONS),
            "-md", "sha256",
            "-in", str(enc_p),
            "-out", str(plain_tar),
            "-pass", f"file:{key_file}",
        ]
        subprocess.run(cmd, shell=False, check=True, capture_output=True)

        actual_plain_sha = sha256_file(plain_tar)
        if not hmac.compare_digest(actual_plain_sha, str(manifest.get("plaintext_sha256", ""))):
            raise ValueError("明文 tar.gz SHA-256 驗證失敗")

        with tarfile.open(str(plain_tar), "r:gz") as tf:
            members = _validate_tar_members(tf)

        return {
            "verified": True,
            "stamp": manifest.get("stamp"),
            "file_count": len(members),
        }
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def restore_encrypted_backup(
    archive_path: Path,
    key_file: Path,
    target_dir: Path,
    *,
    manifest_path: Optional[Path] = None,
    overwrite: bool = False,
    staging_parent: Optional[Path] = None,
) -> Dict[str, Any]:
    """驗證並安全還原加密備份至 target_dir。"""
    enc_p = Path(archive_path)
    man_p = _resolve_manifest_path(enc_p, manifest_path)
    target = Path(target_dir)

    if target.exists() and any(target.iterdir()) and not overwrite:
        raise FileExistsError(f"還原目標目錄非空且 overwrite=False: {target}")

    # 先執行完整 Fail-Closed 驗證（含 HMAC、SHA-256、tar 成員安全檢查）
    verify_res = verify_encrypted_backup(
        enc_p, key_file, man_p, staging_parent=staging_parent
    )

    if staging_parent is None:
        env_tmp = os.environ.get("ELC_ENCRYPTED_BACKUP_TMPDIR", "").strip()
        staging_root = Path(env_tmp) if env_tmp else (enc_p.parent / ".staging")
    else:
        staging_root = Path(staging_parent)

    work_dir = _make_private_staging_dir(staging_root)
    try:
        plain_tar = work_dir / "restore.tar.gz"
        cmd = [
            "openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-iter", str(PBKDF2_ITERATIONS),
            "-md", "sha256",
            "-in", str(enc_p),
            "-out", str(plain_tar),
            "-pass", f"file:{key_file}",
        ]
        subprocess.run(cmd, shell=False, check=True, capture_output=True)

        target.mkdir(parents=True, exist_ok=True)
        with tarfile.open(str(plain_tar), "r:gz") as tf:
            _validate_tar_members(tf)
            tf.extractall(path=str(target), filter="data")

        return {
            "restored": True,
            "target_dir": str(target),
            "file_count": verify_res["file_count"],
        }
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def run_encrypted_backup(
    *,
    data_dir: Optional[Path] = None,
    output_dir: Optional[Path] = None,
    key_file: Optional[Path] = None,
    cloud_target: Optional[str] = None,
    include_vault: Optional[bool] = None,
    retention_days: Optional[int] = None,
    status_file: Optional[Path] = None,
    stamp: Optional[str] = None,
    config_file: Optional[Path] = None,
) -> int:
    """執行完整夜間加密備份流程並寫入 Zero-PHI 狀態檔。"""
    resolved_data = Path(data_dir or os.environ.get("ELC_DATA_DIR", "data"))
    resolved_out = Path(output_dir or os.environ.get("ELC_ENCRYPTED_BACKUP_DIR", "data/encrypted_backups"))
    resolved_key_str = str(key_file) if key_file is not None else os.environ.get("ELC_BACKUP_KEY_FILE", "").strip()
    resolved_status = Path(status_file or os.environ.get("ELC_ENCRYPTED_BACKUP_STATUS_FILE", "logs/encrypted-backup-status.json"))
    resolved_target = cloud_target if cloud_target is not None else os.environ.get("ELC_CLOUD_BACKUP_TARGET", "")
    resolved_vault = include_vault if include_vault is not None else (os.environ.get("ELC_ENCRYPTED_BACKUP_INCLUDE_VAULT", "0").strip() == "1")
    resolved_retention = retention_days if retention_days is not None else int(os.environ.get("ELC_ENCRYPTED_BACKUP_RETENTION_DAYS", "7") or "7")
    resolved_cfg = config_file if config_file is not None else (resolved_data.parent / "config" / "facility.json")

    if not resolved_key_str:
        _atomic_write_json(resolved_status, {
            "status": "error",
            "last_backup_at": datetime.now(timezone.utc).isoformat(),
            "error": "未設定 ELC_BACKUP_KEY_FILE",
        })
        return 1

    try:
        created = create_encrypted_backup(
            data_dir=resolved_data,
            output_dir=resolved_out,
            key_file=Path(resolved_key_str),
            stamp=stamp,
            config_file=resolved_cfg,
            include_vault=resolved_vault,
        )
        upload_res = upload_encrypted_backup(
            created["archive_path"],
            created["manifest_path"],
            resolved_target,
        )
        pruned = prune_local_backups(resolved_out, retention_days=resolved_retention)
        manifest = created["manifest"]
        _atomic_write_json(resolved_status, {
            "status": "success",
            "stamp": manifest["stamp"],
            "last_backup_at": manifest["created_at"],
            "archive_name": manifest["archive_name"],
            "ciphertext_size": manifest["ciphertext_size"],
            "file_count": manifest["file_count"],
            "include_vault": manifest["include_vault"],
            "uploaded": bool(upload_res.get("uploaded")),
            "pruned_count": len(pruned),
        })
        return 0
    except Exception as exc:
        logger.error("Encrypted backup failed: %s", exc)
        _atomic_write_json(resolved_status, {
            "status": "error",
            "last_backup_at": datetime.now(timezone.utc).isoformat(),
            "error": str(exc),
        })
        return 1


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="ELC 夜間端對端加密雲端災備 CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_keygen = sub.add_parser("keygen", help="產生 0600 備份金鑰檔")
    p_keygen.add_argument("--out", required=True, help="金鑰輸出路徑")
    p_keygen.add_argument("--force", action="store_true", help="允許覆寫既有金鑰")

    sub.add_parser("backup", help="執行加密備份與雲端上傳")

    p_verify = sub.add_parser("verify", help="驗證加密備份完整性")
    p_verify.add_argument("--archive", required=True, help=".tar.gz.enc 路徑")
    p_verify.add_argument("--key", required=True, help="金鑰檔路徑")
    p_verify.add_argument("--manifest", default=None, help="manifest.json 路徑（選填）")

    p_restore = sub.add_parser("restore", help="驗證並還原加密備份")
    p_restore.add_argument("--archive", required=True, help=".tar.gz.enc 路徑")
    p_restore.add_argument("--key", required=True, help="金鑰檔路徑")
    p_restore.add_argument("--target", required=True, help="還原目標目錄")
    p_restore.add_argument("--manifest", default=None, help="manifest.json 路徑（選填）")
    p_restore.add_argument("--overwrite", action="store_true", help="允許還原至非空目錄")

    args = parser.parse_args(argv)
    if args.command == "keygen":
        generate_key_file(Path(args.out), force=args.force)
        print(json.dumps({"status": "ok", "key_file": args.out}, ensure_ascii=False))
        return 0
    if args.command == "backup":
        return run_encrypted_backup()
    if args.command == "verify":
        res = verify_encrypted_backup(
            Path(args.archive),
            Path(args.key),
            Path(args.manifest) if args.manifest else None,
        )
        print(json.dumps(res, ensure_ascii=False))
        return 0
    if args.command == "restore":
        res = restore_encrypted_backup(
            Path(args.archive),
            Path(args.key),
            Path(args.target),
            manifest_path=Path(args.manifest) if args.manifest else None,
            overwrite=args.overwrite,
        )
        print(json.dumps(res, ensure_ascii=False))
        return 0
    return 1


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    sys.exit(main())
