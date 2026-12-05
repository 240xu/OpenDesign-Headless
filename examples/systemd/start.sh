#!/bin/sh
# Keep-alive wrapper for the detached headless process tree.
#
# `headless.mjs` prints the web URL and exits 0; the sidecar supervisor it
# spawned is reparented and keeps serving. That means a plain systemd
# Type=simple unit would go inactive while the daemon still runs. This wrapper
# stays in the foreground and exits 1 when the tree disappears, so systemd
# restarts it.
#
# Install:
#   cp -a examples/systemd/opendesign-headless.service /etc/systemd/system/
#   install -Dm755 examples/systemd/start.sh <bundle>/bin/start.sh
#   systemctl daemon-reload && systemctl enable --now opendesign-headless
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
LAUNCHER="$ROOT/launcher/opendesign-headless-stable"
WATCH="$ROOT/out/"

[ -x "$LAUNCHER" ] || { echo "launcher not found: $LAUNCHER" >&2; exit 1; }

"$LAUNCHER" "$@" &

# The launcher exits after reporting the URL; wait for the supervisor to show up.
i=0
while [ "$i" -lt 30 ]; do
  pgrep -f "$WATCH" >/dev/null 2>&1 && break
  i=$((i + 1))
  sleep 2
done

while :; do
  sleep 30
  # Nothing from this bundle is alive: exit non-zero so systemd restarts.
  pgrep -f "$WATCH" >/dev/null 2>&1 || { echo "headless tree exited" >&2; exit 1; }
done
