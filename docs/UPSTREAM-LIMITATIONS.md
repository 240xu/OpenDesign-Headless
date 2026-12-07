# Upstream limitations: one proxy-side workaround and one bundle-side shim

The Linux bundle is built from upstream source with two small, auditable
build-time patches: the terminal-route fixes and, on older tags, the CMS-fingerprint
backport. Behind a reverse proxy it needs one nginx-side workaround (`Origin`
blanking); the narrow-window rail is fixed by a small server-side HTML shim
added during packaging, not by a source change. These are scoped to Linux
reverse-proxy deployments; macOS/Windows bundles normally run loopback-only and
do not need them.

This document records the evidence, the exact fix, and the trade-offs, so the
workarounds can be re-verified after every upstream upgrade.

Ready-to-include snippet: [`examples/nginx/od-headless.conf`](../examples/nginx/od-headless.conf).

---

## Fix 1 — blank `Origin`, or every write request returns 403

### Symptom

A browser opening the deployment cannot create a project or send a message.
The UI reports *"could not create project"*. The daemon logs 403 on
`POST /api/projects` and on `POST /api/runs`.

### Cause: `PACKAGED_CHILD_ENV_ALLOWLIST` omits `OD_ALLOWED_ORIGINS`

`apps/packaged/dist/headless.mjs` filters the environment before spawning the
daemon:

```js
var PACKAGED_CHILD_ENV_ALLOWLIST = [
  "CODEX_HOME", "HOME", "HTTP_PROXY", "HTTPS_PROXY", "LANG", "LC_ALL",
  "LOGNAME", "ALL_PROXY", "NODE_USE_ENV_PROXY", "NO_PROXY", "TMPDIR", "USER",
  "VP_HOME", "all_proxy", "http_proxy", "https_proxy", "no_proxy",
  "OD_ALLOWED_INTERNAL_HOSTS", "OD_JSON_IPC_TRACE", "OD_TELEMETRY_ENV"
];

function shouldForwardPackagedChildEnv(key, includeProviderSecrets = false) {
  return PACKAGED_CHILD_ENV_ALLOWLIST.includes(key)
      || includeProviderSecrets && (key.endsWith("_API_KEY") || key.endsWith("_TOKEN"));
}
```

Twenty entries, none of them `OD_ALLOWED_ORIGINS`. Verified on a live
deployment: setting `OD_ALLOWED_ORIGINS` in the launcher leaves the daemon
environment untouched — `grep OD_ALLOWED_ORIGINS /proc/<daemon>/environ` returns
zero matches.

Without the variable, the daemon falls back to rejecting any request that
carries an `Origin` header. Because the browser sends `Origin` even for
same-origin `POST`, every write fails.

### Fix

Strip the header in nginx — the proxy already authenticated the request:

```nginx
proxy_set_header Origin "";
```

### Trade-off

The daemon's own origin check is effectively disabled; the security boundary
moves entirely to nginx. That is acceptable only if the proxy really does
authenticate. This repository's reference deployment gates every request on a
token or cookie before proxying.

### Permanent alternative

Add `"OD_ALLOWED_ORIGINS"` to `PACKAGED_CHILD_ENV_ALLOWLIST`, rebuild, and
re-apply on every upgrade. This diverges from the official packaged tree by one
line, and forgetting it on upgrade brings the 403s straight back. The proxy
workaround has no such recurring cost.

---

## Fix 2 — the sidebar toggle does nothing below 1080px (handled in the bundle)

### Symptom

Narrow the window below 1080px and the sidebar button stops working. Its
`aria-expanded` flips, but no menu appears, so Projects, Design systems,
Plugins and Settings are unreachable.

### Cause: upstream zeroes the docked rail and never builds the narrow fallback

`apps/web/src/styles/home/entry-layout.css`:

```css
@media (max-width:1080px){
  .entry-shell--no-header .entry.entry--rail-open{
    grid-template-columns: 0 minmax(0,1fr);   /* rail track → 0 */
  }
  .entry--rail-open .entry-nav-rail{
    pointer-events: none;                    /* rail → not clickable */
    overflow: hidden;                        /* rail → clipped */
  }
}
```

The upstream comment on `railOpen` describes the intended behaviour — "opens it
as an overlay that dismisses on selection / backdrop click / Escape" — but that
overlay was never implemented. The real fix is upstream PR **#9306**, still
unmerged as of 2026-12-06.

### Fix in current bundles: a server-side overlay shim

Rebuilding the Next app just for this CSS is wasteful. `scripts/build-headless.py`
runs `scripts/patch-web-overlay.py` against the packaged web sidecar, wrapping
its HTTP handler and injecting one style + one script into HTML responses.
The shim:

- keeps the rail track at 0 and makes the open rail a fixed overlay at
  `var(--entry-rail-width, 236px)`, starting below the workspace tab strip
  (`var(--workspace-tabs-chrome-height, 44px)`) so it never covers the rail
  toggle; the dimmed backdrop is a child of `.entry` (not `body`) so it does not
  paint above the rail and block its buttons; the content stays full width;
- closes on backdrop click, `Escape`, or a nav/recent-project selection;
- adds a floating hamburger when the rail is closed at ≤1080px (the upstream
  toggle lives inside the now-zero-width rail and is `inert`, so it cannot be
  clicked);
- handles Next.js gzip/br HTML itself, and removes any stale
  `Content-Length` on uncompressed responses (otherwise Node truncates the
  HTML before the injected script); it also drops the old `ETag`,
  `Last-Modified` and `Content-MD5` after rewriting the body, because Next's
  `setHeader` leaves them behind and a conditional request would otherwise get
  a 304 for a body that no longer matches. No nginx `sub_filter` and no
  `Accept-Encoding ""` workaround are needed;
- is idempotent and only targets status-200 `text/html` responses; 404/500/206,
  API/RSC/project pages, CSS and other assets pass through untouched;

The direct launcher URL works; nginx remains required only for the `Origin`
fix above (and for auth/TLS).

### Legacy bundles (the retired Linux-only line)

Those bundles — including `240xu/opendesign-linux` v0.27.3, which shares the
version number but is a different artifact — predate the shim. If you cannot
upgrade, the old CSS-only nginx workaround still restores the rail width (but
not the backdrop/JS close behaviour):

```nginx
proxy_set_header Accept-Encoding "";
gzip off;
sub_filter_once on;
sub_filter_types text/html;
sub_filter '</head>' '<style id="od-rail-fix">@media (max-width:1080px){.entry-shell--no-header .entry.entry--rail-open{grid-template-columns:var(--entry-rail-width,236px) minmax(0,1fr)!important}.entry--rail-open .entry-nav-rail{pointer-events:auto!important;overflow:visible!important}}</style></head>';
```

`sub_filter` only sees plain text, so disabling compression is mandatory for
that legacy path. Prefer rebuilding with the current harness.

### When this becomes unnecessary

Once upstream merges PR #9306, check `entry-layout.css` for
`entry--rail-overlay` and drop the shim on the next upgrade. The build smoke test
asserts the shim is present, so a silent regression fails CI.

## Verification checklist (run after every upgrade)

```bash
# 1. Origin stripping present and write path works
curl -sS -X POST -H 'Content-Type: application/json' \
  -d '{"id":"probe","name":"probe"}' http://127.0.0.1:7457/api/projects
# expect 200 with a project object

# 2. Overlay shim reaches the browser, including compressed HTML
curl -sS --compressed -H 'Accept-Encoding: gzip, deflate, br' https://<host>/ | grep -c 'od-rail-overlay-fix'
# expect 1

# 3. PTY can actually spawn and stay alive on the deployed host
curl -sS -X POST -H 'Content-Type: application/json' -d '{"cols":80,"rows":24}' \
  https://<host>/api/projects/<project-id>/terminals
# expect 200 with terminal.id, then GET /api/projects/<project-id>/terminals
# and expect status="running", exitCode=null after a short delay

# 4. Version metadata matches the bundle release
curl -sS http://127.0.0.1:7457/api/health
curl -sS http://127.0.0.1:7457/api/version
# expect the release version (e.g. 0.27.3), not upstream's mixed 0.27.2
# workspace metadata; the launcher passes OD_APP_VERSION and the build
# rewrites every @open-design/* 0.27.x package.json in the staged bundle.

# 5. Upstream has not shipped its own narrow-window fix
#    (if it has, drop the shim — see "When this becomes unnecessary")
grep -c 'entry--rail-overlay' \
  out/linux/namespaces/*/assembled/app/node_modules/@open-design/web/out/_next/static/chunks/*.css
# expect 0

# 6. Fix survives a config reload
nginx -t && systemctl reload nginx
```

---

## What is deliberately NOT patched here

Three marketing surfaces mount over functional UI and can obscure the composer
and the rail toggle:

| Surface | Trigger | Upstream position |
|---|---|---|
| WhatsNew update card | `/api/whats-new` id ≠ `od-whats-new-last-seen-id` | `apps/web/src/lib/whats-new.ts` |
| DeepSeek campaign modal | `open-design:campaign-seen:<id>` ≠ `'1'` | `apps/web/src/components/DeepSeekV4FlashCampaign.tsx` |
| Invite banner | logged in + `canInviteMembers` + not dismissed | `apps/web/src/components/HomeInviteSurface.tsx` |

Upstream documents one official way to retire the WhatsNew card: publish an
empty object (`{}`) to the highlights document, or point `OD_WHATS_NEW_URL` at
your own copy (`docs/whats-new.md`). **These are not applied in this bundle.**

- Publishing `{}` requires control of `whatsnew.open-design.ai`, which a
  self-hosted deployment does not have.
- `OD_WHATS_NEW_URL` is documented but **also missing from
  `PACKAGED_CHILD_ENV_ALLOWLIST`** — the same defect as Fix 1. Making it work
  requires the same one-line allowlist patch, so it is not a zero-patch path
  either.

The reference deployment therefore ships **unmodified upstream behaviour** for
all three surfaces. They appear once per browser and are dismissed with one
click each; both the update card and the campaign modal remember the dismissal
in `localStorage`, and the invite banner remembers it per account.

A source-level suppression was prototyped and reverted (`commit 2ef28b9`). It
worked, but changing the shipped behaviour of a marketing surface is a product
decision, not a packaging one, and it diverges from the official tree on every
upgrade.

---

## Reporting these upstream

Both defects are the same shape: **a documented `OD_*` override that
`PACKAGED_CHILD_ENV_ALLOWLIST` does not forward.**

- `OD_ALLOWED_ORIGINS` — documented, forwarded: no → every proxied deployment
  hits 403 on writes
- `OD_WHATS_NEW_URL` — documented, forwarded: no → the sanctioned way to
  retire the update card does not work in packaged builds

A single upstream change fixes both: forward every `OD_*` variable the daemon
documents reading, or at minimum add these two entries to the allowlist.
