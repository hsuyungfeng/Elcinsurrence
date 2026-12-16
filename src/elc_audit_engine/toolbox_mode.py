"""Phase 43: Doctor Toolbox 模式 B 功能旗標與持久化模組.

提供階段 B1（自費先行）與階段 B2（健保＋自費並行）之設定解析、
環境變數覆寫與 facility.json 原子讀寫（壞檔拒絕覆寫）。
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from config import settings as config_settings

STAGE_HIS_OVERLAY = "his_overlay"
STAGE_TOOLBOX_B1 = "toolbox_b1"
STAGE_TOOLBOX_B2 = "toolbox_b2"
VALID_STAGES = frozenset({STAGE_HIS_OVERLAY, STAGE_TOOLBOX_B1, STAGE_TOOLBOX_B2})

_TRUTHY = frozenset({"1", "true", "yes", "on"})
_FALSY = frozenset({"0", "false", "no", "off"})


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_bool_env(raw: Optional[str]) -> Optional[bool]:
    if raw is None:
        return None
    val = raw.strip().lower()
    if val in _TRUTHY:
        return True
    if val in _FALSY:
        return False
    return None


def _allowed_scopes_for(nhi_enabled: bool) -> List[str]:
    if nhi_enabled:
        return ["selfpay", "nhi", "parallel"]
    return ["selfpay"]


def _enabled_modules_for(stage: str, nhi_enabled: bool) -> List[str]:
    modules = ["soap", "handoff", "selfpay", "crm_preschedule"]
    if nhi_enabled:
        modules.extend(["nhi_rationality", "nhi_track_links", "parallel_commit"])
    if stage == STAGE_HIS_OVERLAY:
        modules.append("his_overlay")
    return modules


def resolve_toolbox_profile(facility_cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """解析 Doctor Toolbox 模式設定（環境變數優先於 facility.json）。"""
    cfg_profile: Dict[str, Any] = {}
    if isinstance(facility_cfg, dict):
        raw_profile = facility_cfg.get("toolbox_profile")
        if isinstance(raw_profile, dict):
            cfg_profile = raw_profile

    stage = str(cfg_profile.get("stage") or "").strip()
    if stage not in VALID_STAGES:
        stage = STAGE_TOOLBOX_B1

    env_stage = str(os.environ.get("ELC_TOOLBOX_STAGE") or "").strip()
    if env_stage in VALID_STAGES:
        stage = env_stage

    env_nhi = _parse_bool_env(os.environ.get("ELC_TOOLBOX_NHI_ENABLED"))
    if env_nhi is not None:
        nhi_enabled = env_nhi
        if nhi_enabled and stage == STAGE_TOOLBOX_B1:
            stage = STAGE_TOOLBOX_B2
        elif not nhi_enabled and stage == STAGE_TOOLBOX_B2:
            stage = STAGE_TOOLBOX_B1
    else:
        nhi_enabled = stage == STAGE_TOOLBOX_B2

    return {
        "stage": stage,
        "nhi_enabled": nhi_enabled,
        "selfpay_enabled": True,
        "his_overlay_required": stage == STAGE_HIS_OVERLAY,
        "allowed_record_scopes": _allowed_scopes_for(nhi_enabled),
        "enabled_modules": _enabled_modules_for(stage, nhi_enabled),
    }


def load_toolbox_profile(facility_path: Optional[Path] = None) -> Dict[str, Any]:
    """讀取 facility.json 並解析 toolbox_profile（缺檔或損毀時回傳預設 B1）。"""
    target_path = Path(facility_path) if facility_path is not None else Path(config_settings.FACILITY_CONFIG_PATH)
    facility_cfg: Optional[Dict[str, Any]] = None
    if target_path.exists():
        try:
            raw = target_path.read_text(encoding="utf-8")
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                facility_cfg = parsed
        except (OSError, json.JSONDecodeError, ValueError):
            facility_cfg = None
    return resolve_toolbox_profile(facility_cfg)


def save_toolbox_profile(stage: str, *, facility_path: Optional[Path] = None) -> Dict[str, Any]:
    """原子寫入 toolbox_profile 至 facility.json；既有檔案損毀時拒絕覆寫。"""
    clean_stage = str(stage or "").strip()
    if clean_stage not in VALID_STAGES:
        raise ValueError(f"不合法的 toolbox stage: {stage!r}")

    target_path = Path(facility_path) if facility_path is not None else Path(config_settings.FACILITY_CONFIG_PATH)

    if target_path.exists():
        try:
            raw = target_path.read_text(encoding="utf-8")
            current = json.loads(raw)
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            raise ValueError("facility.json 格式損毀，拒絕覆寫") from exc
        if not isinstance(current, dict):
            raise ValueError("facility.json 格式損毀，拒絕覆寫")
    else:
        current = {}

    current["toolbox_profile"] = {
        "stage": clean_stage,
        "nhi_enabled": clean_stage == STAGE_TOOLBOX_B2,
        "updated_at": _now_iso(),
    }

    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(current, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp_path, target_path)
    return resolve_toolbox_profile(current)
