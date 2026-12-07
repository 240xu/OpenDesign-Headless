# OpenDesign Headless

Run the OpenDesign daemon and web UI on a server, container, or headless VM —
without Electron, FUSE, or a display server.

```bash
npm install -g opendesign-headless
opendesign-headless
```

Or without a global install:

```bash
npx opendesign-headless
```

On first launch the package downloads the bundle for the current platform from
the matching GitHub release (about 500–700 MB), verifies it against the
release's `SHA256SUMS`, extracts it under the user cache directory, and runs the
bundle's launcher. Later launches reuse the cache.

## Platforms

| npm / Node target | Bundle | Archive |
|---|---|---|
| Linux x64 | `OpenDesign-Headless-linux-x64.tar.gz` | tar.gz |
| macOS arm64 (Apple Silicon) | `OpenDesign-Headless-macos-arm64.tar.gz` | tar.gz |
| macOS x64 (Intel) | `OpenDesign-Headless-macos-x64.tar.gz` | tar.gz |
| Windows x64 | `OpenDesign-Headless-windows-x64.zip` | zip |

The bundled Node binary and native modules are platform-specific; a bundle
cannot run on another OS or CPU architecture.

## Version alignment

A package version pins exactly one release: `0.27.3` downloads `v0.27.3`
assets. That same version is written into the bundle's `manifest.json`, passed
to the runtime as `OD_APP_VERSION`, and reported by `/api/health`, `/api/ready`
and `/api/version`. Every `@open-design/*` package on the `0.27.x` line inside
the bundle is rewritten to it, so upstream's mixed workspace metadata
(`daemon`/`web` still at `0.27.2` on the `0.27.3` tag) cannot leak into the
running product.

Set `OD_HEADLESS_VERSION` only to test a different release; the bundle and the
reported version always come from the same release tag.

## What you get

- `opendesign-headless` starts the daemon + web sidecar and prints the local web
  URL, for example `http://127.0.0.1:42465/`.
- Open that URL in a browser. The process tree keeps running after the launcher
  exits; the launcher prints the URL once and returns.
- Runtime data is stored inside the extracted bundle's `runtime/` directory by
  default. Set `OD_DATA_DIR` to an absolute path to keep data outside the cache.

## Environment

| Variable | Meaning |
|---|---|
| `OD_HEADLESS_VERSION` | Release version to download (default: this package's version). |
| `OD_HEADLESS_REPO` | GitHub `owner/repo` holding the release (default: `240xu/OpenDesign-Headless`). |
| `OD_HEADLESS_BASE_URL` | Override the release download base URL (useful for a mirror). |
| `OD_HEADLESS_CACHE` | Override the cache root. |
| `OD_HEADLESS_NAMESPACE` | Bundle namespace (default: `stable`). |
| `OD_DATA_DIR` | Passed through to the bundle; absolute path for runtime data. |
| `OD_RESOURCE_ROOT` | Passed through to the bundle; defaults to the bundled resources. |

## Cache layout

- Linux/macOS: `${XDG_CACHE_HOME:-~/.cache}/opendesign-headless/<version>/<platform>-<arch>/`
- Windows: `%LOCALAPPDATA%\opendesign-headless\<version>\<platform>-<arch>\`

Delete that directory to force a clean download. Expect roughly 2.3 GB on disk
after extraction (the archive is 500–700 MB).

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `unsupported platform` | only linux-x64, macos-arm64, macos-x64 and windows-x64 bundles exist |
| `SHA-256 mismatch` | cached download or interrupted extraction; delete the cache directory and retry |
| `EACCES` under the cache root | set `OD_HEADLESS_CACHE` to a writable absolute path |
| No URL printed within 90 s | inspect the bundle log under the cache directory; raise `OD_URL_WAIT` (ms) if the host is slow |

## Notes

- The bundles are unsigned. macOS Gatekeeper and Windows SmartScreen may warn on
  first launch. The npm wrapper does not code-sign or notarize them.
- The download is verified with SHA-256 from the same GitHub release. This
  protects against corrupt downloads, not against a compromised release.
- Agent CLIs (Claude Code, Codex, Cursor, OpenCode, Qwen, ...) must be on the
  `PATH` of the process that starts `opendesign-headless`.
- License: Apache-2.0. Upstream OpenDesign is Apache-2.0.
