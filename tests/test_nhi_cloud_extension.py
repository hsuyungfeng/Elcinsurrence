"""驗證 deploy/nhi_cloud_extension/ MV3 合法性、純唯讀性與 build_zip.py 打包。"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from deploy.nhi_cloud_extension.build_zip import build_extension_zip

EXT_DIR = Path(__file__).resolve().parents[1] / "deploy" / "nhi_cloud_extension"


def test_manifest_mv3_valid_patterns():
    manifest = json.loads((EXT_DIR / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["manifest_version"] == 3
    perms = manifest["host_permissions"]
    for p in perms:
        assert "192.168.*" not in p
        # host_permissions 不得包含 port
        without_scheme = p.split("://", 1)[1]
        host_part = without_scheme.split("/", 1)[0]
        assert ":" not in host_part


def test_content_script_is_readonly():
    src = (EXT_DIR / "content_readonly.js").read_text(encoding="utf-8")
    for forbidden in ("innerHTML =", "outerHTML =", "appendChild(", "removeChild(", "chrome.storage.session"):
        assert forbidden not in src


def test_build_zip_injects_exact_host(tmp_path: Path):
    out = build_extension_zip(
        server_url="http://192.168.68.117:5000",
        token="dummy-token",
        out_path=tmp_path / "ext.zip",
    )
    assert out.exists()
    with zipfile.ZipFile(out, "r") as zf:
        names = set(zf.namelist())
        assert {"manifest.json", "default_config.json", "background.js", "content_readonly.js"} <= names
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert "http://192.168.68.117/*" in manifest["host_permissions"]
        assert all(":5000" not in p for p in manifest["host_permissions"])
        cfg = json.loads(zf.read("default_config.json").decode("utf-8"))
        assert cfg["server_url"] == "http://192.168.68.117:5000"
        assert cfg["extension_token"] == "dummy-token"
