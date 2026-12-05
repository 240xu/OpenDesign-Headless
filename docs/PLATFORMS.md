# Platform notes

Four bundles, one layout. This document records what differs between them and
what is deliberately out of scope.

## Why four builds

`tools-pack` copies the build machine's Node binary into
`resources/open-design/bin/node` (`tools/pack/src/linux.ts`, and the equivalent
per-platform resource trees). The daemon also depends on native modules:

| Module | Why it is platform-bound |
|---|---|
| `better-sqlite3` | compiled `.node` binding per OS/arch |
| `node-pty` | compiled terminal binding per OS/arch |
| `@ffmpeg-installer/ffmpeg` | ships a per-platform ffmpeg binary |
| `blake3-wasm` | wasm, platform-neutral (listed for completeness) |

A bundle built on Linux therefore cannot run on macOS or Windows, and vice
versa. "Universal CLI+web" is only achievable at the container layer (upstream
publishes `ghcr.io/nexu-io/od`) or by building once per platform, which is what
this repository does.

### macOS / Windows need one extra ABI fix

`tools-pack` runs `@electron/rebuild` on `better-sqlite3` while packaging macOS
and Windows apps, so the Electron desktop shell can load it. This bundle ships
no Electron and runs the daemon under the bundled Node 24, so an Electron-ABI
binding fails with `NODE_MODULE_VERSION` mismatch and the daemon never starts.

`build-headless.py` therefore runs `npm rebuild better-sqlite3` in the staged
app after copying, then loads both native modules with the bundled Node:

```js
const Database = require('better-sqlite3');
new Database(':memory:').exec('create table t(x)');
require('node-pty');
```

A failure aborts the build before archiving. Linux does not need the rebuild
because its packaging path never invokes Electron.

## What each bundle contains

```
launcher/opendesign-headless-<ns>[.cmd]
out/<pack>/namespaces/<ns>/assembled/app/      # daemon, web, packaged headless entry
out/<pack>/namespaces/<ns>/resources/open-design/
    bin/node[.exe]                            # standalone runtime copied from the runner
    skills/ design-systems/ design-templates/ craft/ plugins/ ...
runtime/<pack>/                               # data dir, created on first run
```

Not included: Electron, installers, auto-update payloads, menu/desktop entries,
`od` CLI subcommands, code signing.

## Linux

- Runner: `ubuntu-latest` (Ubuntu 24.04 at the time of writing). The artifact
  links against that image's glibc. Ubuntu 22.04 / Debian 12 may refuse to run
  it. Upstream's own release lane uses `--containerized` (Ubuntu 18.04 /
  glibc 2.27) for a wider baseline, but that path is currently broken upstream
  (`buildDockerArgs` does not pass `CI`; pnpm exits with
  `ERR_PNPM_ABORTED_REMOVE_MODULES_DIR_NO_TTY`). If you need an older baseline,
  run the build inside an older container yourself and point `tools-pack` at it.
- No display, FUSE or Electron required. Works over SSH and in WSL2.
- Reverse proxy: the two nginx fixes are mandatory. Without them every write
  returns 403 and the sidebar toggle dies below 1080px. See
  [`examples/nginx/od-headless.conf`](../../examples/nginx/od-headless.conf)
  (inside a shipped bundle the same snippet is copied to `docs/nginx/`).
- The web sidecar binds an ephemeral loopback port. Put nginx in front and
  authenticate there; the daemon's own origin check is effectively disabled by
  the `Origin` workaround.

## macOS

- Runners: `macos-15` → arm64 and `macos-15-intel` → x64. The bundled Node
  binary and native modules are built per architecture and cannot be reused
  across them.
- **Unsigned.** No Developer ID, no notarization, no hardened runtime. Browser
  downloads get the quarantine bit; `xattr -dr com.apple.quarantine .` clears it.
  `curl` downloads do not set it.
- Upstream has no `tools-pack mac ... --headless` lifecycle. The packaged entry
  does understand `--headless` (the MCP bootstrap uses
  `/usr/bin/open -g -j App.app --args --headless`), so this bundle invokes
  `@open-design/packaged/dist/headless.mjs` directly with the bundled Node. It is
  the same code path as Linux, but it is **not** an upstream-supported lifecycle
  for macOS — the smoke test in CI is the guard.
- Finder-launched processes do not inherit the shell `PATH`. Agent CLIs
  (Claude Code, Codex, Cursor, OpenCode, Qwen) must be visible to the process
  that starts the launcher; run from Terminal when in doubt.

### Intel Mac build

The workflow matrix already carries the Intel leg:

```yaml
          - platform: macos
            os: macos-15-intel
            arch: x64
            archive: tar.gz
```

Artifact name is `OpenDesign-Headless-macos-x64.tar.gz`. Both mac legs run in
parallel; they only differ in the runner architecture and the resulting
bundled Node/native modules.

## Windows

- Runner: `windows-latest` → x64. `resources/open-design/bin/node.exe` is copied
  from the runner; native modules are rebuilt there.
- **Unsigned.** No Authenticode, so SmartScreen may warn. The archive is a plain
  zip, not an installer.
- `tools-pack win build --to zip` is used instead of `--to dir` because only
  non-`dir` targets materialize the resource tree at
  `out/win/namespaces/<ns>/resources/open-design`. `--to dir` keeps it in the
  tools-pack cache, which would make the staged bundle depend on cache internals.
- Windows sidecar IPC uses named pipes (`\\.\pipe\open-design-sidecar-*`), not
  unix sockets. The upstream sidecar package already supports this; no patch is
  applied.
- The headless supervisor is detached from the console. Closing the console does
  not necessarily stop the daemon; use the Stop snippet in the bundle README.

## Verification gates (all platforms)

`scripts/build-headless.py` fails the leg before archiving if any of these is
missing:

- `assembled/app/node_modules/@open-design/packaged/dist/headless.mjs`
- `assembled/app/node_modules/@open-design/daemon/dist/sidecar/index.js`
- `assembled/app/node_modules/@open-design/web/dist/sidecar/index.js`
- `assembled/app/node_modules/@open-design/web/out/index.html`
- `resources/open-design/bin/node[.exe]`, running `--version` major 24
- `resources/open-design/skills/`
- no `assembled/app/node_modules/electron`
- `next.config.ts` carries the CMS-fingerprint fix tracked by upstream PR #8538

After archiving, `scripts/smoke-headless.py` extracts the archive, starts the
launcher, waits for a loopback URL, and requires HTTP 200 from it. A leg that
cannot serve the UI never uploads an artifact.

## Known limitations

| Limitation | Consequence |
|---|---|
| No auto-update | Upgrade by replacing the bundle directory |
| No `od` subcommands | Only the launcher is shipped; media/tools CLIs stay in the upstream source tree |
| One namespace per bundle | The launcher pins `OD_PACKAGED_NAMESPACE`; run multiple copies in separate directories |
| Data under the bundle by default | Set an absolute `OD_DATA_DIR` to keep data outside the install |
| mac/win headless is not an upstream lifecycle | CI smoke is the only compatibility guarantee |
| `OD_ALLOWED_ORIGINS` not forwarded | Use the nginx `Origin` workaround on Linux; mac/win bundles normally run loopback-only |

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| `ENOENT ... apps/web/app/layout.tsx` | CMS-fingerprint fix missing; re-run the patch-cms-fingerprint guard step |
| Every write returns 403 behind nginx | `Origin` not stripped; see [`examples/nginx/od-headless.conf`](../../examples/nginx/od-headless.conf) |
| Sidebar toggle dead below 1080px | rail CSS injection missing or `Accept-Encoding` not cleared |
| `Cannot find module @open-design/web/sidecar` | bundle built with `standalone` web output; set `OD_WEB_OUTPUT_MODE=server` |
| macOS: "cannot be opened because the developer cannot be verified" | quarantine bit; `xattr -dr com.apple.quarantine .` |
| Windows: SmartScreen warning | unsigned build; expected |
