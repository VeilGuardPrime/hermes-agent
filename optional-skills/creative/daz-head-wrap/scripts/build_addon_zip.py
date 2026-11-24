"""Package the g9_head_wrap add-on as an installable Blender zip.

    python build_addon_zip.py [OUT_DIR]

Install in Blender 4.2+: Edit > Preferences > Get Extensions > (menu) >
Install from Disk... > g9_head_wrap-<version>.zip
"""
from __future__ import annotations

import re
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PKG = HERE / "g9_head_wrap"


def build(out_dir: Path) -> Path:
    version = re.search(r'^version = "([^"]+)"', (PKG / "blender_manifest.toml").read_text(), re.M).group(1)
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"g9_head_wrap-{version}.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(PKG.rglob("*")):
            if f.is_file() and "__pycache__" not in f.parts and f.suffix != ".pyc":
                z.write(f, Path("g9_head_wrap") / f.relative_to(PKG))
    return out


if __name__ == "__main__":
    print(build(Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd()))
