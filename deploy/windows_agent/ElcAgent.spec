# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec file for ElcAgent (Phase 30: D-30-06, D-30-07).

One-folder portable distribution format.
Excludes sensitive configuration, environment files, and local calibration files.
"""

import os
from pathlib import Path

block_cipher = None
agent_dir = Path(SPECPATH).resolve()
root_dir = agent_dir.parent.parent

datas = [
    # 建置時可用 ELC_BUILD_TEMPLATE 指向含 operator_key 的暫存範本（不進 repo）
    (os.environ.get("ELC_BUILD_TEMPLATE") or str(agent_dir / "config.template.json"), "."),
    (str(agent_dir / "bin"), "bin"),
]

hiddenimports = [
    "elc_audit_engine.agent_desktop_bridge",
    "elc_audit_engine.his_calibration",
    "elc_audit_engine.visual_fallback",
    "elc_audit_engine.visual_fallback.ril_parser",
    "elc_audit_engine.visual_fallback.safety_gate",
    "elc_audit_engine.visual_fallback.vlm_client",
    "elc_audit_engine.visual_fallback.handler",
    "deploy.windows_agent.win32_visual_driver",
    "PIL.ImageGrab",
    "deploy.windows_agent.discovery",
    "deploy.windows_agent.config",
    "deploy.windows_agent.review_client",
    "deploy.windows_agent.review_window",
    "deploy.windows_agent.calibration_wizard",
    "deploy.windows_agent.calibration_view",
    "deploy.windows_agent.window_utils",
    # Phase 32-A（B1）：快捷列（紅綠黃燈）必須一併打包，否則醫師拿到的
    # 執行檔看不到快捷列——Phase 31 交付了這些模組但未收錄進 spec。
    "deploy.windows_agent.traffic_bar",
    "deploy.windows_agent.traffic_bar.bar_window",
    "deploy.windows_agent.traffic_bar.bar_state",
    "deploy.windows_agent.traffic_bar.bar_position",
    "deploy.windows_agent.traffic_bar.controller",
    "deploy.windows_agent.traffic_bar.server_client",
    "deploy.windows_agent.traffic_bar.soapvoice_client",
    "deploy.windows_agent.traffic_bar.live_sse_client",
    "deploy.windows_agent.traffic_bar.decision_overlay",
    # config/ 為 namespace 套件（無 __init__.py），PyInstaller 不會自動收集；
    # case_store 透過 `from config.settings import ...` 匯入，缺它會在校正精靈關閉後崩潰。
    "config",
    "config.settings",
]

a = Analysis(
    [str(agent_dir / "main.py")],
    pathex=[str(root_dir), str(root_dir / "src"), str(agent_dir)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter.test",
        "unittest",
        "llama_cpp",
        "whisper",
        "faster_whisper",
        "sherpa_onnx",
        "opencc",
        "torch",
        "transformers",
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="ElcAgent",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    # Phase 32-A（B2）：無主控台視窗。原本 console=True 會在醫師雙擊後彈出
    # 黑色命令視窗，是「不會用電腦的醫師」最明顯的障礙。
    # 診斷輸出改寫入 %LOCALAPPDATA%\\ElcAgent\\logs\\agent.log（見 main.py
    # 的 _setup_file_logging）；工程師排錯可用 --no-bar 搭配 python -m 執行。
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="ElcAgent",
)
