#!/usr/bin/env python3
"""Apply the headless build harness's small upstream patches.

Run this from the upstream checkout before `pnpm --filter @open-design/web
build`, so source-level fixes are present for both the web build and the
tools-pack build. It is idempotent and safe to run again inside
`build-headless.py` after the web export.
"""
from __future__ import annotations

import pathlib
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
PATCHES = ("patch-cms-fingerprint.py", "patch-terminal.py")


def main() -> None:
    for name in PATCHES:
        script = HERE / name
        if not script.is_file():
            raise SystemExit(f"missing patch script: {script}")
        print(f"==> {name}", flush=True)
        subprocess.run([sys.executable, str(script)], check=True)


if __name__ == "__main__":
    main()
