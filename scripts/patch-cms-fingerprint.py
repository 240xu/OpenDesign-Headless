#!/usr/bin/env python3
"""Guard / backport for the CMS release fingerprint fix (PR #8538, issue #8536).

On 0.27.3 and 0.27.4 the fix is still absent from the tag, so this script
applies the backport on both. Only a future tag that ships
`hasCmsHostReleaseInputs` makes it a no-op. On older tags it is required too:
the fingerprint probes the real workspace inputs instead of
existsSync(WEB_ROOT/src/components/touchpoint-component.ts).

Without the fix, the packaged web payload judges "workspace source present" from
its own src and then reads WORKSPACE_ROOT/apps/web/app/layout.tsx — absent in the
packaged layout → ENOENT → next.config fails to load → web sidecar exits 1.

Status note: PR #8538 is still open (merged=false); issue #8536 is closed
without the fix landing in the 0.27.3/0.27.4 tags. Do not describe this as an
upstream-merged PR.
"""
import pathlib
import sys

f = pathlib.Path('apps/web/next.config.ts')
if not f.exists():
    sys.exit('apps/web/next.config.ts not found')

s = f.read_text(encoding="utf-8")
if 'hasCmsHostReleaseInputs' in s:
    print('already carries the CMS fingerprint fix (no-op guard)')
    sys.exit(0)

anchor = 'export function cmsHostReleaseFingerprint('
helper = '''/**
 * Whether this checkout still carries the workspace sources the CMS host release
 * fingerprint reads. Packaged web payloads ship `apps/web` inside
 * `node_modules/@open-design/web`, so probing the package's own `src` reports
 * "present" for a tree with no workspace root (upstream PR #8538, fix #8536).
 */
export function hasCmsHostReleaseInputs(
  workspaceRoot: string,
  exists: (file: string) => boolean = existsSync,
): boolean {
  return CMS_HOST_RELEASE_INPUTS.every((file) => exists(resolve(workspaceRoot, file)));
}

'''
if s.count(anchor) != 1:
    sys.exit('anchor count = %d' % s.count(anchor))
s = s.replace(anchor, helper + anchor)

old = "NEXT_PUBLIC_CMS_HOST_RELEASE: existsSync(resolve(WEB_ROOT, 'src/components/touchpoint-component.ts'))"
new = 'NEXT_PUBLIC_CMS_HOST_RELEASE: hasCmsHostReleaseInputs(WORKSPACE_ROOT)'
if s.count(old) != 1:
    sys.exit('probe line count = %d' % s.count(old))
s = s.replace(old, new)

f.write_text(s, encoding="utf-8", newline="\n")
print('patched apps/web/next.config.ts')
