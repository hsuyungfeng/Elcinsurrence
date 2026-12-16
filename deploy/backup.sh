#!/usr/bin/env bash
# ELC Audit Engine 每日備份任務（外接硬碟增量備份 ＋ 夜間端對端加密雲端備份）
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
export ELC_DATA_DIR="${ELC_DATA_DIR:-$ROOT/data}"
export ELC_BACKUP_STATUS_FILE="${ELC_BACKUP_STATUS_FILE:-$ROOT/logs/backup-status.json}"
export ELC_ENCRYPTED_BACKUP_STATUS_FILE="${ELC_ENCRYPTED_BACKUP_STATUS_FILE:-$ROOT/logs/encrypted-backup-status.json}"

mkdir -p "$(dirname "$ELC_BACKUP_STATUS_FILE")"
mkdir -p "$(dirname "$ELC_ENCRYPTED_BACKUP_STATUS_FILE")"

cd "$ROOT"

_run_py() {
    if command -v uv >/dev/null 2>&1; then
        uv run --no-config python "$@"
    elif [ -x "$ROOT/.venv/bin/python" ]; then
        "$ROOT/.venv/bin/python" "$@"
    else
        python3 "$@"
    fi
}

rc_disk=0
rc_cloud=0

if [ -n "${ELC_BACKUP_ROOT:-}" ] && [ -n "${ELC_BACKUP_KEY_FILE:-}" ]; then
    set +e
    _run_py -m elc_audit_engine.backup_job
    rc_disk=$?
    _run_py -m elc_audit_engine.encrypted_backup backup
    rc_cloud=$?
    set -e
elif [ -n "${ELC_BACKUP_ROOT:-}" ]; then
    set +e
    _run_py -m elc_audit_engine.backup_job
    rc_disk=$?
    set -e
elif [ -n "${ELC_BACKUP_KEY_FILE:-}" ]; then
    set +e
    _run_py -m elc_audit_engine.encrypted_backup backup
    rc_cloud=$?
    set -e
else
    set +e
    _run_py -m elc_audit_engine.backup_job
    rc_disk=$?
    set -e
fi

if [ "$rc_disk" -ne 0 ] || [ "$rc_cloud" -ne 0 ]; then
    exit 1
fi
exit 0
