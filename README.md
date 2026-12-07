# OpenDesign Headless

Prebuilt **headless** artifacts for [nexu-io/open-design](https://github.com/nexu-io/open-design):
daemon + web, **no Electron**, on Linux, macOS and Windows. This is an
unofficial, third-party build harness — it is not published by or affiliated
with nexu-io. Bundles are built from upstream source with two small, auditable
source patches — an idempotent CMS-fingerprint guard and terminal-route fixes —
plus one packaging-time HTML shim for the narrow-window rail. There is no full
fork; every source patch fails the build if its upstream anchor moves. 0.27.3
already ships the CMS fix; upstream PR #8538 remains open.

Upstream publishes no Linux desktop artifact: the 0.27.3 release ships only
`mac-arm64.dmg`, `mac-x64.dmg` and `win-x64-setup.exe`, the stable release
lane keeps Linux disabled (`vars.ENABLE_STABLE_LINUX`), and the packaged
headless lifecycle (`tools-pack linux ... --headless`) exists for Linux only.
Tracked upstream issues: [#5531](https://github.com/nexu-io/open-design/issues/5531),
[#4368](https://github.com/nexu-io/open-design/issues/4368),
[#8363](https://github.com/nexu-io/open-design/issues/8363),
[#8840](https://github.com/nexu-io/open-design/issues/8840). This repository
fills those gaps with one install layout on Linux, macOS (arm64 and x64) and
Windows.

| Asset | Platform | Runtime |
|---|---|---|
| `OpenDesign-Headless-linux-x64.tar.gz` | Linux x64 | daemon + web, no Electron |
| `OpenDesign-Headless-macos-arm64.tar.gz` | macOS arm64 (Apple Silicon) | daemon + web, no Electron |
| `OpenDesign-Headless-macos-x64.tar.gz` | macOS x64 (Intel) | daemon + web, no Electron |
| `OpenDesign-Headless-windows-x64.zip` | Windows x64 | daemon + web, no Electron |
| `SHA256SUMS` | all platforms | checksum manifest for the four archives |

The release carries only the four archives above plus `SHA256SUMS`. Archives
are 614–715 MB; the extracted tree is about 2.3 GB. Legacy assets from the
retired Linux-only workflow — `od-headless-stable.tar.gz`,
`Open.Design-stable.AppImage` — are cleaned up from the release on update; do
not rely on them.

Each bundle is **platform-locked**: the bundled Node runtime is copied from the
build runner and native modules (`better-sqlite3`, `node-pty`,
`@ffmpeg-installer/ffmpeg`) are compiled there. There is no cross-platform
binary, by construction.

---

## Install

### npm (all four platforms)

```sh
npx opendesign-headless
# or
npm install -g opendesign-headless
opendesign-headless
```

The wrapper picks the archive for the current OS/arch, verifies it against the
release's `SHA256SUMS`, extracts it under
`~/.cache/opendesign-headless/<version>/<platform>-<arch>/`, and prints the web
URL. Source: [`npm/opendesign-headless`](npm/opendesign-headless).

The older Linux-only wrapper [`opendesign-linux`](https://www.npmjs.com/package/opendesign-linux)
still exists, but it downloads the legacy bundle from the retired
`240xu/opendesign-linux` release: it lacks the narrow-screen overlay and the
terminal-route fixes. Use `opendesign-headless` for the current bundle.

### Linux

```sh
tar -xzf OpenDesign-Headless-linux-x64.tar.gz
cd OpenDesign-Headless-linux-x64
./launcher/opendesign-headless-stable
```

The launcher prints the web URL and exits 0; the sidecar supervisor it spawned
is reparented and keeps serving. A plain `Type=simple` systemd unit would
therefore go inactive while the daemon still runs. Use the keep-alive wrapper
and unit in [`examples/systemd/`](examples/systemd/):

```sh
install -Dm755 examples/systemd/start.sh /opt/opendesign-headless/bin/start.sh
install -Dm644 examples/systemd/opendesign-headless.service /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now opendesign-headless
```

The unit defaults to `User=od` and `/opt/opendesign-headless`; edit both to the
user and path that own your bundle before enabling it.

The wrapper stays in the foreground, watches the detached tree by the bundle's
unique path, and exits non-zero when it disappears so systemd restarts it.

Behind nginx, **stripping `Origin` is mandatory** for writes. The narrow-window
rail overlay is built into current bundles (server-side HTML shim), so no nginx
`sub_filter` is needed. See
[`examples/nginx/od-headless.conf`](examples/nginx/od-headless.conf); analysis
and a post-upgrade checklist are in
[`docs/UPSTREAM-LIMITATIONS.md`](docs/UPSTREAM-LIMITATIONS.md).

### macOS

```sh
tar -xzf OpenDesign-Headless-macos-arm64.tar.gz
cd OpenDesign-Headless-macos-arm64
xattr -dr com.apple.quarantine .   # only for browser downloads
./launcher/opendesign-headless-stable
```

Unsigned (no Developer ID, no notarization). Download the bundle matching the
machine: `macos-arm64` for Apple Silicon, `macos-x64` for Intel. The bundled
Node binary and native modules are architecture-specific.

### Windows

```powershell
Expand-Archive .\OpenDesign-Headless-windows-x64.zip -DestinationPath .
cd OpenDesign-Headless-windows-x64
.\launcher\opendesign-headless-stable.cmd
```

Unsigned (no Authenticode). x64 only.

---

## What "headless" means here

The bundle contains upstream's packaged entry
(`@open-design/packaged/dist/headless.mjs`), the daemon, the web sidecar and the
web static export — but no Electron. One process tree serves the UI on an
ephemeral loopback port; you use it from a browser.

The supervisor is detached with stdio ignored, so the launcher does not parse
its output. It finds this bundle's own node processes by command line, lists
their listening TCP sockets (`/proc` on Linux, `lsof` on macOS,
`Get-NetTCPConnection` on Windows), probes the candidates over HTTP, and prints
the first 200 `text/html` answer. `OD_URL_WAIT` defaults to 90 seconds; a
timeout exits non-zero with the bundle pids and listening ports it saw.

What is **not** included: the desktop shell, auto-update payloads, installers,
menu entries, `od` CLI subcommands (`od media`, `od tools`, ...), and any
platform signing.

---

## Build matrix

One workflow, four independent runners (`.github/workflows/build-headless.yml`):

| Platform | Runner | tools-pack target | Archive |
|---|---|---|---|
| linux | `ubuntu-22.04` | `linux build --to dir` | `.tar.gz` |
| macos arm64 | `macos-15` | `mac build --to app` | `.tar.gz` |
| macos x64 | `macos-15-intel` | `mac build --to app` | `.tar.gz` |
| windows | `windows-latest` (x64) | `win build --to zip` | `.zip` |

All four run with `OD_WEB_OUTPUT_MODE=server` so the packed web payload matches
`headless.ts`'s hardcoded server output mode. Without it, macOS/Windows default
to `standalone` and install a prebundled web sidecar the headless entry never
uses.

### Native packaging boundary

Linux uses upstream's own `tools-pack linux build --to dir --portable` output and
the real `@open-design/packaged/dist/headless.mjs` entry. Upstream's official
`linux install --headless` writes a host-local launcher under `~/.local/bin` and
assumes the assembled tree stays at that path; a relocatable release archive
therefore ships a generated launcher with the same environment contract
(`OD_PACKAGED_NAMESPACE`, `OD_DATA_DIR`, `OD_RESOURCE_ROOT`) instead of invoking
`install` on the user's machine.

macOS and Windows have no official headless lifecycle. Their bundles invoke the
same packaged `headless.mjs` directly, with the platform's bundled Node and
native modules; CI smoke is the compatibility gate.

Every leg is gated on the same checks: headless entry present, daemon/web
sidecars present, web `out/index.html` present, bundled Node major 24, no
Electron in the payload, `next.config` carries the upstream CMS-fingerprint
fix. After packaging, each leg
extracts its own archive, starts the launcher, and requires an HTTP 200 from the
printed URL before the artifact is uploaded.

Triggering:

| How | Command |
|---|---|
| Auto (GitHub-native) | `schedule`, `cron: */10 * * * *` — polls the latest upstream release every 10 minutes |
| Optional external | `repository_dispatch` with `event_type=upstream-release` and `client_payload.tag=<ref>` |
| Manual | `gh workflow run build-headless.yml [-f upstream_ref=<ref>] [-f force=true]` |

The schedule is the default auto-update path and needs no external host. GitHub
does not guarantee exact cron timing, and public-repo schedules can be delayed
or disabled after 60 days without repository activity; `workflow_dispatch`
remains the fallback. The resolver checks the upstream release tag and skips
the four-platform build when that tag already has a release.

Each build leg has a 150-minute timeout and uploads its archive as a workflow
artifact with 7-day retention. All runs share one concurrency group
(`opendesign-headless-release`, `cancel-in-progress: false`), so a scheduled run
never races a manual one over the release.

With `upstream_ref` empty only the latest upstream **release tag** is built; the
workflow never falls back to `main`. To build `main`, pass it explicitly — the
resulting tag gets a `-main.<sha7>` suffix so provenance stays visible.

`force=true` rebuilds a tag whose release already exists: assets are replaced
and `SHA256SUMS` is regenerated. `namespace` (default `stable`) only changes the
`OD_PACKAGED_NAMESPACE` and payload path inside the bundle.

---

## How the build works

```
resolve upstream ref + version
   ↓
pnpm install (pinned 10.33.2)
   ↓
prepare-upstream.py: CMS guard + terminal-route patches
   ↓
web static export (apps/web/out)
   ↓
tools-pack <platform> build --portable --to dir|app|zip
   ↓
copy web out + bundled node into the payload → verify → launcher + README + manifest
   ↓
ensure node-pty addon (prebuild or compile) and rebuild better-sqlite3 (macOS/Windows)
   ↓
load native modules → archive with normalized metadata
   ↓
smoke-run (HTTP 200 + terminal stays running + stops after delete) → upload
   ↓
create/update release, tag pinned to the build commit
```

Build-only settings that do not exist in upstream CI:

| Setting | Why |
|---|---|
| `ONNXRUNTIME_NODE_INSTALL_CUDA=skip` | avoids a 404 on the optional CUDA download |
| pnpm `10.33.2` | root `engines` rejects newer pnpm outright |
| `OD_WEB_OUTPUT_MODE=server` | keeps mac/win on the same web payload as Linux |
| `--portable` | release artifacts must not bake local tools-pack runtime paths |
| not `--containerized` (linux) | upstream's containerized path is broken: `buildDockerArgs` does not pass `CI`, so pnpm aborts with `ERR_PNPM_ABORTED_REMOVE_MODULES_DIR_NO_TTY` |

### Local build

The harness builds **inside an upstream checkout**; it does not clone upstream
itself. Prerequisites: Node `24.22.3` (the CI pin; any Node 24 works locally)
and pnpm `10.33.2` (root `engines` rejects newer pnpm).

```sh
git clone https://github.com/nexu-io/open-design
cd open-design && git checkout open-design-v0.27.3
pnpm install --frozen-lockfile

# apply source patches first (idempotent; required on tags before the CMS fix)
python3 <harness>/scripts/prepare-upstream.py

# the web static export is not produced by tools-pack
ONNXRUNTIME_NODE_INSTALL_CUDA=skip pnpm --filter @open-design/web build

ONNXRUNTIME_NODE_INSTALL_CUDA=skip \
SOURCE_DATE_EPOCH=$(git log -1 --format=%ct) \
python3 <harness>/scripts/build-headless.py \
  --platform linux --arch x64 --version 0.27.3 \
  --upstream-ref open-design-v0.27.3 --out /tmp/od-out --dist dist
```

`build-headless.py` also re-applies `prepare-upstream.py` (idempotent), and
requires `apps/web/out/index.html` before it will stage anything. `--reuse`
reuses an existing tools-pack namespace when iterating on packaging only;
`--skip-smoke` skips the post-package smoke run. The archive lands in `dist/`.

### Artifacts, metadata and release

- `manifest.json` at the bundle root is the release provenance record:
  `schema`, `product`, `platform`, `arch`, `namespace`, `version`,
  `upstream_ref`, `node`, `built_at_epoch` (archive timestamp). Smoke
  cross-checks `/api/health.version` against `version`.
- Archives are normalized: entries are sorted, `uid`/`gid` are reset to 0,
  `uname`/`gname` to `root`, directory modes to `0755`, and all timestamps —
  including the gzip header — use `SOURCE_DATE_EPOCH`. CI pins that to the
  upstream commit time, so archive metadata does not drift between builds. The
  payload itself can still differ (Next build IDs, freshly compiled addons), so
  this is metadata stability, not bit-for-bit reproducibility.
- The release job fails unless exactly the four expected archives exist, writes
  `SHA256SUMS`, and prunes legacy assets that the current build does not
  produce.
- `publish-npm` rewrites `npm/opendesign-headless/package.json` to the release
  version, then publishes only when that version is absent from the registry
  (`NPM_TOKEN`; without the secret it falls back to OIDC trusted publishing with
  provenance).
- Trust model: artifacts are unsigned and `SHA256SUMS` is served next to them.
  The npm wrapper verifies its download against that manifest, which catches
  corrupted or mismatched downloads, not a compromised release. Manual check:
  `sha256sum -c SHA256SUMS`.

### Version alignment

The release version is the upstream tag version (`0.27.3`), not the mixed
workspace metadata upstream ships (`daemon`/`web` are still `0.27.2` while
`packaged` is `0.27.3`). The build:

- passes `OD_APP_VERSION=<version>` from the launcher, so `/api/health`,
  `/api/ready` and `/api/version` report the release version;
- rewrites every `@open-design/*` package already on the `0.27.x` line in the
  staged bundle to the same version, so runtime package metadata cannot drift;
- writes the same value to `manifest.json`;
- has smoke assert `/api/health.version == manifest.json.version`.

### CMS-fingerprint regression check

`scripts/patch-cms-fingerprint.py` guards the CMS-fingerprint fix tracked by
upstream PR #8538 in `apps/web/next.config.ts`. In a packaged layout `apps/web`
lives under `node_modules/@open-design/web`, so the old probe
(`existsSync(WEB_ROOT/src/...)`) reports "present" and then reads a
`WORKSPACE_ROOT/apps/web/app/layout.tsx` that does not exist → ENOENT →
`next.config` fails to load → web sidecar exits 1 → headless never starts.

0.27.3 already ships this fix, but upstream PR #8538 remains open
(merged=false); the fix reached the tag through other commits, and issue
#8536 is closed. On that tag the script exits as
`already patched (upstream merged it)` and changes nothing. It stays in the
pipeline as an idempotent regression guard only: if the anchor drifts, the
script aborts the build instead of silently shipping an unpatched config.

### Terminal route build patch

A project row can exist before its managed directory has been materialised.
Opening a terminal in that window used to return HTTP 200, then the shell
exited with code 1 because `chdir(cwd)` failed. The same route also sent only
SIGTERM on DELETE, which an interactive bash ignores. `scripts/patch-terminal.py`
adds an `ensureProject(...)` call before spawn and uses SIGKILL for the explicit
terminal lifecycle operation. It is applied before `tools-pack` compiles the
daemon; the smoke test now waits three seconds and fails if the terminal exits
instead of only checking the create response.

### Deployment workarounds (Linux only)

- `proxy_set_header Origin ""` — nginx-side; `PACKAGED_CHILD_ENV_ALLOWLIST`
  does not forward `OD_ALLOWED_ORIGINS`, so every proxied write returns 403.
- Narrow-window rail overlay — bundle-side, not nginx: `scripts/patch-web-overlay.py`
  injects the overlay drawer into HTML responses, so the upstream ≤1080px CSS
  defect no longer needs `sub_filter`.

Both must be re-verified after every upstream upgrade. See
`docs/UPSTREAM-LIMITATIONS.md`.

---

## Repository layout

```
.github/workflows/build-headless.yml   the whole pipeline (build → smoke → release → npm)
scripts/build-headless.py              build → stage → verify → archive → smoke
scripts/prepare-upstream.py            apply all source patches before the web/tools-pack builds
scripts/patch-cms-fingerprint.py       idempotent regression guard for the CMS-fingerprint fix (PR #8538)
scripts/patch-terminal.py              terminal cwd + SIGKILL route fixes
scripts/make-launcher.py               launcher generator (sh + cmd, URL discovery, OD_APP_VERSION)
scripts/make-readme.py                 bundle README generator
scripts/smoke-headless.py              post-package smoke run (web + terminal liveness + version)
scripts/patch-web-overlay.py           narrow-window rail shim injected into the web sidecar
scripts/test-web-overlay.py            regression tests for the shim (gzip/br, 404/500/206, ETag)
npm/opendesign-headless/               npm wrapper: platform pick, SHA256 verify, extract, exec
examples/nginx/od-headless.conf        the required Origin workaround
examples/systemd/                      keep-alive unit + wrapper (launcher exits, daemon stays)
docs/UPSTREAM-LIMITATIONS.md           why the workarounds exist, with evidence
docs/PROMO-SUPPRESSION.md              marketing surfaces, and why they are untouched
docs/PLATFORMS.md                      per-platform build notes and limitations
```

Authentication, fail2ban, nginx injection, and tokens all live on the deployment
host and are **not** in this repository.

---

## Upgrade

Replace the bundle directory with the new artifact, keep the `runtime/`
directory, and re-apply the nginx snippet on Linux. If you patched
`PACKAGED_CHILD_ENV_ALLOWLIST` instead of using the proxy workaround, re-apply
that patch — a fresh bundle does not carry it.

## Licence

Bundled artifacts contain upstream OpenDesign code, which is licensed under
Apache-2.0 (see the copied `LICENSE` in this repository). This repository holds
only the build harness; it carries no upstream trademark and is not an official
nexu-io release.
