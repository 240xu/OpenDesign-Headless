#!/usr/bin/env python3
"""Fix the two terminal lifecycle defects at the daemon route.

1. A project row can exist before its managed directory has been materialised.
   Opening a terminal in that state makes node-pty spawn a shell whose
   `chdir(cwd)` fails, so the terminal reports "running" once and then exits
   with code 1 almost immediately.
2. DELETE/kill sends SIGTERM; an interactive bash ignores it, leaving the shell
   alive after the terminal record is gone. Use SIGKILL for this explicit
   HTTP lifecycle operation (shutdownActive keeps its grace period).

Both changes are build-layer patches to the packaged daemon, not the web
bundle. They are idempotent and applied to the upstream checkout before
`tools-pack` compiles the daemon.
"""
from __future__ import annotations

import pathlib
import sys


def main() -> None:
    target = pathlib.Path("apps/daemon/src/routes/terminal.ts")
    if not target.is_file():
        raise SystemExit(f"{target} not found; run from the upstream checkout")

    text = target.read_text(encoding="utf-8")
    if "OD_HEADLESS_ENSURE_PROJECT_CWD" in text and "OD_HEADLESS_TERMINAL_KILL" in text:
        print("terminal route patches already present (no-op)")
        return

    if "OD_HEADLESS_ENSURE_PROJECT_CWD" not in text:
        old_destructure = "  const { resolveProjectDir } = ctx.projectFiles;"
        new_destructure = "  const { ensureProject, resolveProjectDir } = ctx.projectFiles;"
        if text.count(old_destructure) != 1:
            raise SystemExit(
                f"unexpected destructure count: {text.count(old_destructure)} "
                f"in {target}"
            )

        old_create = """    const cwd = resolveProjectDir(PROJECTS_DIR, project.id, project.metadata);
    try {
      const session = await terminals.create({
"""
        new_create = """    const cwd = resolveProjectDir(PROJECTS_DIR, project.id, project.metadata);
    // OD_HEADLESS_ENSURE_PROJECT_CWD: a newly-created project may not have its
    // directory yet; ensure it exists before spawning a shell in it.
    await ensureProject(PROJECTS_DIR, project.id, project.metadata);
    try {
      const session = await terminals.create({
"""
        if text.count(old_create) != 1:
            raise SystemExit(
                f"unexpected terminal-create anchor count: {text.count(old_create)} "
                f"in {target}"
            )
        text = text.replace(old_destructure, new_destructure, 1)
        text = text.replace(old_create, new_create, 1)

    if "OD_HEADLESS_TERMINAL_KILL" not in text:
        old_kill = "    terminals.kill(session, 'SIGTERM');"
        new_kill = """    // OD_HEADLESS_TERMINAL_KILL: interactive bash ignores SIGTERM; an explicit
    // DELETE/kill must not leave the shell alive after the record is gone.
    terminals.kill(session, 'SIGKILL');"""
        if text.count(old_kill) != 1:
            raise SystemExit(
                f"unexpected terminal-kill anchor count: {text.count(old_kill)} "
                f"in {target}"
            )
        text = text.replace(old_kill, new_kill, 1)

    target.write_text(text, encoding="utf-8", newline="\n")
    print(f"patched terminal route: {target}")


if __name__ == "__main__":
    main()
