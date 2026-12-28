"""打包多電腦共用之 MV3 瀏覽器擴充 zip（注入精確 host_permissions，不含 port、不含萬用 IP）。"""

from __future__ import annotations

import argparse
import json
import sys
import zipfile
from pathlib import Path
from urllib.parse import urlparse

EXT_DIR = Path(__file__).resolve().parent
REPO_ROOT = EXT_DIR.parents[1]
DEFAULT_OUT = REPO_ROOT / "data" / "output" / "nhi-cloud-extension-clinic.zip"
DEFAULT_SECRETS = Path.home() / ".config" / "elc_audit_engine" / "nhi_cloud.secrets.json"

FILES_TO_COPY = (
    "background.js",
    "content_readonly.js",
    "popup.html",
    "popup.js",
    "README.md",
)


def _host_pattern_from_url(server_url: str) -> str:
    parsed = urlparse(server_url)
    if not parsed.scheme or not parsed.hostname:
        raise ValueError(f"無效的 server_url：{server_url}")
    return f"{parsed.scheme}://{parsed.hostname}/*"


def build_extension_zip(
    server_url: str,
    token: str = "",
    out_path: Path = DEFAULT_OUT,
) -> Path:
    if not token and DEFAULT_SECRETS.exists():
        try:
            token = str(json.loads(DEFAULT_SECRETS.read_text(encoding="utf-8")).get("extension_token") or "")
        except (OSError, json.JSONDecodeError):
            token = ""

    manifest = json.loads((EXT_DIR / "manifest.json").read_text(encoding="utf-8"))
    pattern = _host_pattern_from_url(server_url)
    perms = list(manifest.get("host_permissions") or [])
    if pattern not in perms:
        perms.append(pattern)
    manifest["host_permissions"] = perms

    default_cfg = {
        "server_url": server_url.rstrip("/"),
        "extension_token": token,
        "source_pc": "",
    }

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        zf.writestr("default_config.json", json.dumps(default_cfg, ensure_ascii=False, indent=2))
        for name in FILES_TO_COPY:
            src = EXT_DIR / name
            if src.exists():
                zf.write(src, arcname=name)
    return out_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build clinic MV3 extension zip")
    parser.add_argument("--server-url", default="http://192.168.68.117:5000")
    parser.add_argument("--token", default="")
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    args = parser.parse_args(argv)
    out = build_extension_zip(args.server_url, token=args.token, out_path=Path(args.out))
    print(f"已產出：{out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
