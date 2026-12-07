#!/usr/bin/env python3
"""Generate the README that ships inside an OpenDesign-Headless bundle.

Usage: make-readme.py <platform> <pack> <namespace> <outfile> <arch> [version]
"""
from __future__ import annotations

import pathlib
import sys

PLATFORM_TITLES = {"linux": "Linux", "macos": "macOS", "windows": "Windows"}

# Harness repository slug (this repo, not the upstream project).
HARNESS_REPO = "240xu/OpenDesign-Headless"

COMMON_LAYOUT = """```
.
├── launcher/          start script (this is the CLI entry point)
├── out/{pack}/namespaces/{ns}/
│   ├── assembled/app/                 daemon, web, packaged entry
│   └── resources/open-design/         node runtime, skills, design systems, plugins
├── runtime/{pack}/                    data dir (created on first run)
├── docs/                              upstream limitations and platform notes
├── manifest.json                      build provenance (platform, arch, node, upstream ref)
├── LICENSE                            upstream Apache-2.0 license (NOTICE is included when the upstream tree ships one)
└── README.md
```
"""


def quick_start(platform: str, archive_name: str, deploy_dir: str, ns: str) -> str:
    if platform == "windows":
        return f"""```powershell
Expand-Archive .\\{archive_name} -DestinationPath .
cd {deploy_dir}
.\\launcher\\opendesign-headless-{ns}.cmd
```

The launcher prints the web URL (for example `http://127.0.0.1:53124`), then the
supervisor keeps running in the background. Open that URL in a browser."""
    if platform == "macos":
        return f"""```sh
tar -xzf {archive_name}
cd {deploy_dir}
# Only needed when the archive came from a browser download (quarantine bit):
xattr -dr com.apple.quarantine .
./launcher/opendesign-headless-{ns}
```

The launcher prints the web URL, then the supervisor keeps running. Open that
URL in a browser."""
    return f"""```sh
tar -xzf {archive_name}
cd {deploy_dir}
./launcher/opendesign-headless-{ns}
```

The launcher prints the web URL, then the supervisor keeps running. Open that
URL in a browser."""


def platform_notes(platform: str, arch: str) -> str:
    if platform == "macos":
        hardware = "Apple Silicon (arm64)" if arch == "arm64" else "Intel (x64)"
        return f"""## macOS notes

- **Unsigned build.** There is no Apple Developer ID signature or notarization.
  A browser-downloaded archive gets the quarantine bit; clear it with
  `xattr -dr com.apple.quarantine .` before the first launch. Downloads via
  `curl` do not set the bit.
- Built on a {hardware} runner. The bundled node and the native modules are
  {arch}-only; they will not run on the other Mac architecture.
- Agent CLIs (Claude Code, Codex, Cursor, OpenCode, Qwen, ...) must be on the
  `PATH` of the process that starts the launcher. Finder-launched apps do not
  inherit your shell `PATH`; run the launcher from Terminal (or add the CLIs to
  the login environment)."""
    if platform == "windows":
        return f"""## Windows notes

- **Unsigned build.** There is no Authenticode signature, so SmartScreen may
  warn on first launch. The archive is a plain zip, not an installer.
- Built on a Windows x64 runner. The bundled `node.exe` and the native modules
  (better-sqlite3, node-pty) are {arch}-only.
- Agent CLIs must be on `PATH` of the process that starts the launcher. If you
  launch from Explorer, the process inherits the user environment, not the
  shell's; run from PowerShell/CMD if a CLI is only visible there.
- Run the `.cmd` from a console; closing the console stops the launcher, but the
  sidecar supervisor may stay alive (see Stop)."""
    return """## Linux notes

- Built on `ubuntu-22.04` (glibc 2.35). Ubuntu 22.04+ and Debian 12+ are
  supported. Ubuntu 20.04 (glibc 2.31) is below the PTY baseline. Do not build
  Linux on `ubuntu-latest`/24.04: GCC 15 produces a `pty.node` that requires
  `GLIBC_2.42`, which even Ubuntu 24.04 cannot load.
- The bundle does not need Electron, FUSE, or a display server. It is intended
  for SSH/WSL2/headless servers.
- Behind nginx, blanking `Origin` is mandatory for writes. The narrow-window
  rail overlay is built into the bundle (injected by the web sidecar), so no
  `sub_filter` is needed. See `docs/nginx/od-headless.conf`."""


def main() -> None:
    if len(sys.argv) < 6:
        raise SystemExit("usage: make-readme.py <platform> <pack> <namespace> <outfile> <arch> [version]")
    platform, pack, namespace, outfile_raw, arch = sys.argv[1:6]
    version = sys.argv[6] if len(sys.argv) > 6 else ""
    if platform not in PLATFORM_TITLES:
        raise SystemExit(f"unsupported platform: {platform}")

    archive_name = f"OpenDesign-Headless-{platform}-{arch}." + ("zip" if platform == "windows" else "tar.gz")
    deploy_dir = f"OpenDesign-Headless-{platform}-{arch}"
    version_line = f"Upstream OpenDesign **{version}**. " if version else ""

    text = f"""# OpenDesign Headless — {PLATFORM_TITLES[platform]} {arch}

{version_line}Headless runtime for
[nexu-io/open-design](https://github.com/nexu-io/open-design): daemon + web,
**no Electron**. Built from upstream source with two small, auditable source
patches (a CMS-fingerprint guard and terminal-route fixes) plus one
packaging-time HTML shim for the narrow-window rail. The packaged payload
keeps the upstream Apache-2.0 license.

Build harness: [`{HARNESS_REPO}`](https://github.com/{HARNESS_REPO}) (unofficial
third-party; not affiliated with nexu-io). The bundle root carries the upstream
Apache-2.0 `LICENSE`; if the upstream tree ships a `NOTICE`, it is placed at the
bundle root as well. The 0.27.3 upstream snapshot has no NOTICE, so shipped
bundles carry `LICENSE` only.

## Quick start

{quick_start(platform, archive_name, deploy_dir, namespace)}

## Layout

{COMMON_LAYOUT.format(pack=pack, ns=namespace)}

## Data, port, environment

- Bundle version: `manifest.json` `version` is the release version. The
  launcher passes `OD_APP_VERSION`, so `/api/health`, `/api/ready` and
  `/api/version` report the same value instead of upstream's mixed workspace
  metadata.
- Data directory: `runtime/{pack}/` inside the bundle. Override with an
  **absolute** `OD_DATA_DIR`.
- The daemon and web sidecar bind loopback and pick an ephemeral port; the URL
  is printed at startup. There is no fixed port to configure. `OD_URL_WAIT`
  (milliseconds, default 90000) bounds how long the launcher waits for it.
- `OD_ROOT` relocates the bundle root for the launcher.
- `OD_RESOURCE_ROOT` and `OD_PACKAGED_NAMESPACE` are set by the launcher; do not
  override them unless you moved the payload.
- `OD_ALLOWED_ORIGINS` is read by the daemon but **not forwarded** to it in
  packaged builds (`PACKAGED_CHILD_ENV_ALLOWLIST` omits it). Behind a reverse
  proxy, use the nginx `Origin` workaround instead of this variable.

## Limits

- No auto-update: upgrade by replacing the bundle directory, keeping
  `runtime/{pack}/`.
- No `od` CLI subcommands (`od media`, `od tools`, ...); only this launcher is
  shipped.
- Unsigned build (see the platform notes above); artifacts carry no code
  signature.

## Stop

`Ctrl+C` in the console stops the launcher process. The sidecar supervisor may
be reparented and keep running:

{"```powershell" if platform == "windows" else "```sh"}
{"Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*OpenDesign-Headless*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }" if platform == "windows" else "pkill -f 'OpenDesign-Headless'"}
```

## Upgrade

Replace the bundle directory with the new artifact and keep `runtime/{pack}/`.
Re-apply the nginx snippet on Linux after every upgrade — a fresh bundle does
not carry proxy-side fixes.

{platform_notes(platform, arch)}
"""

    dest = pathlib.Path(outfile_raw)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(text, encoding="utf-8", newline="\n")
    print(f"readme written: {dest}")


if __name__ == "__main__":
    main()
