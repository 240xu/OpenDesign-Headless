#!/usr/bin/env python3
"""Build one platform's OpenDesign headless bundle.

Runs `tools-pack <platform> build`, stages the daemon + web payload with a
standalone node runtime, writes the launcher/README, verifies prerequisites,
archives the bundle, and smoke-runs it.

Every platform must be built on its own runner: tools-pack copies the build
machine's Node binary into `resources/open-design/bin/` and compiles native
modules (better-sqlite3, node-pty, @ffmpeg-installer) for the build host.
A bundle built on one OS cannot run on another.
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import time
import zipfile
from pathlib import Path

PACK_BY_PLATFORM = {"linux": "linux", "macos": "mac", "windows": "win"}
TARGET_BY_PLATFORM = {"linux": "dir", "macos": "app", "windows": "zip"}


def shell_command(argv: list[str]) -> str:
    if os.name == "nt":
        return subprocess.list2cmdline(argv)
    return shlex.join(argv)


def needs_shell(argv: list[str]) -> bool:
    # On Windows, batch shims (pnpm.CMD, npm.CMD) can only be started through
    # cmd.exe. Real executables must be started directly: routing them through
    # `shell=True` makes list2cmdline escape inner quotes and cmd.exe then sees
    # a literal `\"C:\...\npm.cmd\"`.
    return os.name == "nt" and argv[0].lower().endswith((".cmd", ".bat"))


def run(
    argv: list[str],
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    shell: bool | None = None,
) -> None:
    use_shell = needs_shell(argv) if shell is None else shell
    command = shell_command(argv) if use_shell else argv
    print(f"+ {command if isinstance(command, str) else shell_command(argv)}", flush=True)
    proc = subprocess.run(command, cwd=cwd, env=env, shell=use_shell)
    if proc.returncode != 0:
        raise SystemExit(f"command failed with exit code {proc.returncode}: {shell_command(argv)}")


def run_tee(argv: list[str], cwd: Path, env: dict[str, str], log_path: Path) -> str:
    """Run a command, stream stdout+stderr to the console, and keep a copy."""
    print(f"+ {shell_command(argv)}", flush=True)
    chunks: list[str] = []
    with log_path.open("w", encoding="utf-8") as log_file:
        proc = subprocess.Popen(
            shell_command(argv),
            cwd=cwd,
            env=env,
            shell=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        assert proc.stdout is not None
        for line in proc.stdout:
            chunks.append(line)
            sys.stdout.write(line)
            log_file.write(line)
        code = proc.wait()
    output = "".join(chunks)
    if code != 0:
        tail = "\n".join(output.splitlines()[-40:])
        raise SystemExit(f"command failed with exit code {code}: {shell_command(argv)}\n--- output tail ---\n{tail}")
    return output


def require(path: Path, kind: str = "file", hint: str = "") -> None:
    ok = path.is_dir() if kind == "dir" else path.is_file()
    if ok:
        print(f"OK    {path}")
        return
    message = f"MISSING {kind}: {path}"
    if hint:
        message += f"\n        {hint}"
    raise SystemExit(message)


def require_absent(path: Path, hint: str = "") -> None:
    if not path.exists():
        print(f"OK    absent: {path}")
        return
    message = f"UNEXPECTED: {path}"
    if hint:
        message += f"\n        {hint}"
    raise SystemExit(message)


def remove_tree(path: Path) -> None:
    """rmtree that also clears read-only bits (Windows npm caches set them)."""
    if not path.exists():
        return

    def onerror(func, target, _excinfo):  # type: ignore[no-untyped-def]
        os.chmod(target, 0o700)
        func(target)

    shutil.rmtree(path, onerror=onerror)


def copy_tree(source: Path, target: Path) -> None:
    """copytree that tolerates pre-existing empty parents and keeps symlinks."""
    remove_tree(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, target, symlinks=True)


def node_major(node_path: Path) -> int:
    output = subprocess.check_output([str(node_path), "--version"], text=True).strip()
    if not output.startswith("v"):
        raise SystemExit(f"unexpected node version output: {output!r}")
    return int(output[1:].split(".")[0])


def rebuild_native_for_node(platform: str, app_root: Path, env: dict[str, str], workspace: Path) -> None:
    """Restore Node-ABI better-sqlite3 after tools-pack's Electron rebuild.

    tools-pack runs @electron/rebuild for `better-sqlite3` on macOS and Windows
    (win/app.ts, mac/app.ts) so the Electron desktop app can load it. This
    bundle has no Electron and runs the daemon under the bundled Node 24, so the
    Electron-ABI binding would fail with NODE_MODULE_VERSION mismatch. Rebuild
    it for the current Node before archiving.
    """
    if platform == "linux":
        return
    npm = shutil.which("npm.cmd") if platform == "windows" else shutil.which("npm")
    if npm is None:
        raise SystemExit("npm is not on PATH; setup-node must run before this script")
    print(f"REBUILD better-sqlite3 for the bundled Node ABI: {app_root}")
    if platform == "windows":
        # Do not route npm.CMD through cmd.exe with shell=True: the nested
        # quoting turns into a literal \"C:\...\npm.cmd\". Run npm's JS CLI
        # with the host node instead, which needs no batch shim at all.
        npm_cli = Path(npm).with_name("node_modules") / "npm" / "bin" / "npm-cli.js"
        node = shutil.which("node") or str(Path(npm).with_name("node.exe"))
        gyp_js = npm_cli.parent.parent / "node_modules" / "node-gyp" / "bin" / "node-gyp.js"
        if gyp_js.is_file():
            # `npm rebuild` was a no-op here, and the packaged app has no
            # binding.gyp: electron-builder strips the native source. Compile
            # from the pnpm workspace copy (which still has binding.gyp)
            # against the bundled Node's ABI, then copy just the .node file.
            source = None
            for pattern in (
                "node_modules/.pnpm/better-sqlite3@*/node_modules/better-sqlite3",
                "node_modules/better-sqlite3",
            ):
                found = sorted(workspace.glob(pattern))
                if found and (found[0] / "binding.gyp").is_file():
                    source = found[0]
                    break
            if source is None:
                raise SystemExit("cannot find better-sqlite3 source with binding.gyp in the workspace")
            version = subprocess.check_output([node, "--version"], text=True).strip().lstrip("v")
            print(f"REBUILD better-sqlite3 from source: {source}")
            print(f"REBUILD node-gyp target Node {version} (ABI for the bundled runtime)")
            clean_env = {k: v for k, v in env.items() if not k.lower().startswith("npm_config_")}
            remove_tree(source / "build")
            run(
                [node, str(gyp_js), "rebuild", "--release",
                 f"--target={version}",
                 "--dist-url=https://nodejs.org/download/release",
                 "--arch=x64"],
                cwd=source,
                env=clean_env,
            )
            built = source / "build" / "Release" / "better_sqlite3.node"
            require(built)
            target = app_root / "node_modules" / "better-sqlite3" / "build" / "Release"
            target.mkdir(parents=True, exist_ok=True)
            shutil.copy2(built, target / "better_sqlite3.node")
            print(f"COPIED {built} -> {target / 'better_sqlite3.node'}")
        elif npm_cli.is_file():
            run([node, str(npm_cli), "rebuild", "better-sqlite3", "--no-audit", "--no-fund"],
                cwd=app_root, env=env)
        else:
            run([os.environ.get("COMSPEC", "cmd.exe"), "/d", "/s", "/c",
                 f'"{npm}" rebuild better-sqlite3 --no-audit --no-fund'],
                cwd=app_root, env=env, shell=True)
    else:
        run([npm, "rebuild", "better-sqlite3", "--no-audit", "--no-fund"], cwd=app_root, env=env)



def verify_linux_glibc_baseline(platform: str, app_root: Path) -> None:
    """Fail if the Linux PTY addon needs a newer glibc than Ubuntu 22.04.

    `node-pty` has no Linux prebuild: its install script compiles `pty.node`
    on the runner. If the runner drifts to Ubuntu 24.04, GCC 15 links it
    against GLIBC_2.42, which even 24.04 (glibc 2.39) cannot load. The build
    host can load it, so only a symbol-version check catches this before
    release.
    """
    if platform != "linux":
        return
    pty = app_root / "node_modules" / "node-pty" / "build" / "Release" / "pty.node"
    require(pty, "file", "node-pty Linux addon was not built")
    try:
        output = subprocess.check_output(["readelf", "--version-info", str(pty)], text=True, stderr=subprocess.STDOUT)
    except (OSError, subprocess.CalledProcessError) as error:
        raise SystemExit(f"cannot inspect {pty}: {error}") from error
    versions = sorted({(int(major), int(minor)) for major, minor in re.findall(r"GLIBC_(\d+)\.(\d+)", output)})
    if not versions:
        raise SystemExit(f"no GLIBC symbol versions found in {pty}")
    highest = versions[-1]
    print(f"OK    node-pty GLIBC baseline: {highest[0]}.{highest[1]} ({pty})")
    if highest > (2, 35):
        raise SystemExit(
            f"node-pty requires GLIBC_{highest[0]}.{highest[1]}, above the "
            "Ubuntu 22.04 baseline GLIBC_2.35. Build Linux on ubuntu-22.04, "
            "not ubuntu-latest."
        )

def verify_native_modules(node_path: Path, app_root: Path, env: dict[str, str]) -> None:
    """Load every native module the daemon needs, under the bundled Node."""
    code = (
        "const Database = require('better-sqlite3');"
        "const db = new Database(':memory:');"
        "db.exec('create table t(x)');"
        "db.close();"
        "require('node-pty');"
        "process.stdout.write('native-ok')"
    )
    run([str(node_path), "-e", code], cwd=app_root, env=env)
    print("OK    native modules load under the bundled Node (better-sqlite3, node-pty)")


def ensure_node_runtime(platform: str, resources: Path) -> Path:
    node_name = "node.exe" if platform == "windows" else "node"
    node_path = resources / "bin" / node_name
    if not node_path.exists():
        source = shutil.which("node")
        if source is None:
            raise SystemExit("node is not on PATH; setup-node must run before this script")
        node_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, node_path)
        print(f"COPIED node runtime: {source} -> {node_path}")
    if platform != "windows":
        os.chmod(node_path, 0o755)
    major = node_major(node_path)
    if major != 24:
        raise SystemExit(f"bundled node must be major 24, got {major} ({node_path})")
    print(f"OK    bundled node major 24: {node_path}")
    return node_path


def apply_source_patches(harness_root: Path, workspace: Path) -> None:
    """Apply the small, auditable upstream patches before tools-pack compiles.

    Keeping this in the build script (rather than as a workflow step that is
    easy to reorder) makes every local and CI build use the same source state.
    The prep script is idempotent and fails loudly if an upstream anchor moves.
    """
    script = harness_root / "scripts" / "prepare-upstream.py"
    require(script)
    run([sys.executable, str(script)], cwd=workspace)


def node_pty_platform_key(platform: str) -> str:
    return {"linux": "linux", "macos": "darwin", "windows": "win32"}[platform]


def node_pty_addon_candidates(package_dir: Path, platform: str, arch: str) -> list[Path]:
    candidates = sorted(package_dir.glob("build/Release/pty.node"))
    candidates += sorted(package_dir.glob(f"prebuilds/{node_pty_platform_key(platform)}-{arch}/pty.node"))
    return candidates


def ensure_node_pty_built(workspace: Path, env: dict[str, str], platform: str, arch: str) -> None:
    """Make sure the workspace's node-pty addon exists before packaging.

    Upstream's pnpm `onlyBuiltDependencies` list omits `node-pty`. A plain
    `pnpm install --frozen-lockfile` therefore leaves no `pty.node`; the daemon
    later reports `TERMINAL_SPAWN_FAILED`. `pnpm rebuild node-pty` is not
    sufficient on pnpm 11 (the old `pnpm` package.json setting is ignored), so
    run the package's own install script in its directory. It checks the
    shipped prebuilds first and falls back to node-gyp; Linux has no prebuild
    and is compiled against the runner's Node ABI.
    """
    package_dirs = sorted(workspace.glob("node_modules/.pnpm/node-pty@*/node_modules/node-pty"))
    if not package_dirs:
        raise SystemExit("node-pty package not installed; run pnpm install first")
    package_dir = package_dirs[0]

    candidates = node_pty_addon_candidates(package_dir, platform, arch)
    if candidates:
        print(f"OK    node-pty addon present: {candidates[0]}")
        return

    print(f"REBUILD node-pty addon in {package_dir}")
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if npm is None:
        raise SystemExit("npm is not on PATH; cannot run node-pty's install script")
    run([npm, "run", "install", "--foreground-scripts"], cwd=package_dir, env=env)

    candidates = node_pty_addon_candidates(package_dir, platform, arch)
    if not candidates:
        raise SystemExit(
            "node-pty install finished but no pty.node was produced "
            f"under {package_dir} for {platform}-{arch}"
        )
    print(f"OK    node-pty addon built: {candidates[0]}")


def stage_docs(harness_root: Path, stage: Path, platform: str) -> None:
    docs = stage / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    for name in ("UPSTREAM-LIMITATIONS.md", "PLATFORMS.md"):
        source = harness_root / "docs" / name
        if source.is_file():
            shutil.copy2(source, docs / name)
    if platform == "linux":
        nginx_source = harness_root / "examples" / "nginx" / "od-headless.conf"
        if nginx_source.is_file():
            (docs / "nginx").mkdir(parents=True, exist_ok=True)
            shutil.copy2(nginx_source, docs / "nginx" / "od-headless.conf")
        systemd_source = harness_root / "examples" / "systemd"
        if systemd_source.is_dir():
            shutil.copytree(systemd_source, docs / "systemd", dirs_exist_ok=True)
            os.chmod(docs / "systemd" / "start.sh", 0o755)


def stage_license(upstream_root: Path, stage: Path) -> None:
    """Carry the upstream Apache-2.0 license (and NOTICE if any) to the bundle root.

    `upstream_root` is the upstream checkout (the process cwd in CI; the harness
    itself lives under `.ci`). LICENSE and NOTICE are read from that tree, never
    from the harness repository copy.

    LICENSE is mandatory: Apache-2.0 redistribution must ship the license text
    with the derivative work, and dropping it would strip provenance. A missing
    LICENSE aborts the build instead of being skipped silently or falling back
    to the harness copy. NOTICE is optional upstream — Apache-2.0 §4(d) requires
    it to be carried only when the upstream tree ships one, so its absence is
    informational, not a failure.
    """
    license_src = upstream_root / "LICENSE"
    if not license_src.is_file():
        raise SystemExit(
            f"MISSING upstream LICENSE: {license_src}\n"
            "        The bundle must carry the upstream Apache-2.0 license text; "
            "refusing to archive without it (no fallback to the harness LICENSE)."
        )
    shutil.copy2(license_src, stage / "LICENSE")
    print(f"OK    LICENSE <- {license_src}")

    notice_src = upstream_root / "NOTICE"
    if notice_src.is_file():
        shutil.copy2(notice_src, stage / "NOTICE")
        print(f"OK    NOTICE <- {notice_src}")
    else:
        print("NOTE  no upstream NOTICE file; nothing extra to stage")


def archive_epoch() -> int:
    """Return a stable timestamp for reproducible archive metadata."""
    raw = os.environ.get("SOURCE_DATE_EPOCH", "").strip()
    if not raw:
        return int(time.time())
    try:
        return int(raw)
    except ValueError:
        raise SystemExit(f"invalid SOURCE_DATE_EPOCH: {raw!r}")


def make_tar_gz(stage: Path, archive_path: Path, bundle_name: str) -> None:
    # Keep one top-level directory inside the archive so extraction does not
    # scatter launcher/out/runtime into the caller's cwd. Normalize ownership
    # and timestamps so a rebuild differs only by payload content.
    epoch = archive_epoch()

    def normalize(info: tarfile.TarInfo) -> tarfile.TarInfo:
        info.uid = 0
        info.gid = 0
        info.uname = "root"
        info.gname = "root"
        info.mtime = epoch
        if info.isdir():
            info.mode = 0o755
        return info

    with archive_path.open("wb") as raw:
        with gzip.GzipFile(fileobj=raw, mode="wb", filename="", mtime=epoch) as gz:
            with tarfile.open(fileobj=gz, mode="w") as tar:
                tar.add(stage, arcname=bundle_name, recursive=False, filter=normalize)
                for entry in sorted(stage.rglob("*"), key=lambda item: str(item.relative_to(stage))):
                    relative = entry.relative_to(stage)
                    tar.add(
                        entry,
                        arcname=f"{bundle_name}/{relative.as_posix()}",
                        recursive=False,
                        filter=normalize,
                    )
    print(f"OK    archive: {archive_path}")


def make_zip(stage: Path, archive_path: Path, bundle_name: str) -> None:
    # ZIP timestamps cannot represent dates before 1980.
    epoch = max(archive_epoch(), 315532800)
    stamp = time.gmtime(epoch)[:6]
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for entry in sorted(stage.rglob("*"), key=lambda item: str(item.relative_to(stage))):
            if entry.is_dir():
                continue
            relative = entry.relative_to(stage)
            arcname = f"{bundle_name}/{str(relative).replace(os.sep, '/')}"
            info = zipfile.ZipInfo(arcname)
            info.date_time = stamp
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = (entry.stat().st_mode & 0xFFFF) << 16
            with entry.open("rb") as source, zf.open(info, "w") as target:
                shutil.copyfileobj(source, target)
    print(f"OK    archive: {archive_path}")


def align_package_versions(stage: Path, pack: str, namespace: str, version: str) -> None:
    """Make every OpenDesign runtime package report the official release version.

    Upstream ships mixed workspace versions (daemon/web/contracts at 0.27.2,
    packaged at 0.27.3). The daemon health endpoint reads the nearest
    package.json, so without this alignment a 0.27.3 bundle reports 0.27.2.
    Only packages already on the release line are touched; unrelated packages
    keep their own semver.
    """
    if not version:
        return
    app = stage / "out" / pack / "namespaces" / namespace / "assembled" / "app"
    targets = [app / "package.json"]
    package_root = app / "node_modules" / "@open-design"
    if package_root.is_dir():
        targets.extend(sorted(package_root.glob("*/package.json")))
    for target in targets:
        if not target.is_file():
            continue
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise SystemExit(f"cannot read package metadata {target}: {error}") from error
        current = data.get("version")
        if not isinstance(current, str) or not current.startswith("0.27."):
            continue
        if current == version:
            continue
        data["version"] = version
        target.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")
        print(f"ALIGN version {target} -> {version}")


def write_manifest(
    stage: Path,
    platform: str,
    arch: str,
    namespace: str,
    version: str,
    upstream_ref: str,
    node_path: Path,
) -> None:
    """Write a small machine-readable descriptor next to launcher/out."""
    try:
        node_version = subprocess.check_output([str(node_path), "--version"], text=True).strip()
    except (OSError, subprocess.CalledProcessError) as error:
        raise SystemExit(f"cannot read bundled node version from {node_path}: {error}") from error
    manifest = {
        "schema": 1,
        "product": "OpenDesign Headless",
        "platform": platform,
        "arch": arch,
        "namespace": namespace,
        "version": version or "unknown",
        "upstream_ref": upstream_ref or "unknown",
        "node": node_version,
        "built_at_epoch": archive_epoch(),
    }
    target = stage / "manifest.json"
    target.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"OK    manifest: {target}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Build one OpenDesign headless bundle")
    parser.add_argument("--platform", required=True, choices=sorted(PACK_BY_PLATFORM))
    parser.add_argument("--arch", required=True, help="artifact arch label, e.g. x64 / arm64")
    parser.add_argument("--archive", default=None, choices=["tar.gz", "zip"])
    parser.add_argument("--namespace", default="stable")
    parser.add_argument("--version", default="", help="upstream version label for the bundle README")
    parser.add_argument("--upstream-ref", default="", help="upstream tag/ref recorded in manifest.json")
    parser.add_argument("--out", required=True, help="tools-pack output root")
    parser.add_argument("--dist", default="dist", help="release artifact directory")
    parser.add_argument("--reuse", action="store_true",
                        help="reuse an existing tools-pack namespace instead of rebuilding (debug)")
    parser.add_argument("--skip-smoke", action="store_true")
    args = parser.parse_args()

    platform = args.platform
    pack = PACK_BY_PLATFORM[platform]
    target = TARGET_BY_PLATFORM[platform]
    archive_format = args.archive or ("zip" if platform == "windows" else "tar.gz")
    namespace = args.namespace

    workspace = Path.cwd()
    # In CI the harness is checked out at <workspace>/.ci, so sibling scripts
    # must be resolved from __file__, never from cwd.
    harness = Path(__file__).resolve().parent.parent
    out_root = Path(args.out).resolve()
    dist = Path(args.dist).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    dist.mkdir(parents=True, exist_ok=True)

    env = os.environ.copy()
    # headless.ts hardcodes webOutputMode="server"; forcing it here keeps the
    # packed web payload aligned on macOS/Windows too. Without it tools-pack
    # defaults mac/win to "standalone", which installs a prebundled web sidecar
    # that the headless entry never uses.
    env["OD_WEB_OUTPUT_MODE"] = "server"
    env["ONNXRUNTIME_NODE_INSTALL_CUDA"] = "skip"
    env["CI"] = "true"

    apply_source_patches(harness, workspace)
    ensure_node_pty_built(workspace, env, platform, args.arch)

    build_log = out_root / f"tools-pack-{platform}.json"
    ns_root = out_root / "out" / pack / "namespaces" / namespace
    reusable = (
        args.reuse
        and (ns_root / "assembled" / "app" / "node_modules" / "@open-design" / "packaged" / "dist" / "headless.mjs").is_file()
    )
    if reusable:
        print(f"REUSE existing namespace: {ns_root}")
    else:
        run_tee(
            [
                "pnpm", "exec", "tools-pack", pack, "build",
                "--dir", str(out_root),
                "--namespace", namespace,
                "--portable",
                "--to", target,
                "--json",
            ],
            cwd=workspace,
            env=env,
            log_path=build_log,
        )

    assembled_root = ns_root / "assembled"
    assembled = assembled_root / "app"
    resources = ns_root / "resources" / "open-design"

    if platform == "windows":
        # tools-pack's win packer never leaves a namespace-root `assembled/`
        # tree: `prepareWinPackagedApp` builds it in the cache and then
        # electron-builder materialises the app under builder/win-unpacked.
        # `--to zip` keeps that unpacked tree around, so stage the real
        # packaged app (resources/app) and its resource root from there.
        win_unpacked = ns_root / "builder" / "win-unpacked"
        assembled_root = win_unpacked / "resources" / "app"
        assembled = assembled_root
        resources = win_unpacked / "resources" / "open-design"

    require(ns_root, "dir", "tools-pack did not produce the expected namespace root")
    require(assembled_root, "dir")
    require(assembled, "dir")

    # The web static export (apps/web/out) is not part of the @open-design/web
    # tarball (`files` only lists .next). The server-mode sidecar serves it from
    # the package root, so it must be copied into the assembled package.
    web_package = assembled / "node_modules" / "@open-design" / "web"
    web_out = web_package / "out"
    static_export = workspace / "apps" / "web" / "out"
    if not (web_out / "index.html").is_file():
        if not (static_export / "index.html").is_file():
            raise SystemExit(
                "apps/web/out/index.html is missing. Run "
                "`pnpm --filter @open-design/web build` (static export) before this script."
            )
        copy_tree(static_export, web_out)
        print(f"COPIED web static export: {static_export} -> {web_out}")
    require(web_out / "index.html")
    require(web_package / "dist" / "sidecar" / "index.js")

    require(resources, "dir", "resource tree missing; check the tools-pack --to target")
    require(resources / "skills", "dir")
    node_path = ensure_node_runtime(platform, resources)

    # tools-pack always finishes with electron-builder (dir/app/zip), but a
    # headless bundle ships the pre-electron-builder payload only. Dropping the
    # Electron tree here saves ~2 GB before we duplicate assembled+resources
    # into the staging directory, which matters on small runners. Windows is
    # the exception: its unpacked tree is the only place holding the packaged
    # app, so it is removed after the staged copies are made.
    if platform != "windows":
        remove_tree(ns_root / "builder")

    # ---- staged bundle -----------------------------------------------------
    stage = out_root / f"stage-{platform}"
    remove_tree(stage)
    staged_ns = stage / "out" / pack / "namespaces" / namespace
    staged_ns.mkdir(parents=True, exist_ok=True)
    if platform == "windows":
        # `assembled_root` is already the packaged app dir, not a namespace
        # `assembled/` container; keep the same assembled/app layout as the
        # Linux/macOS bundles so launcher paths stay identical.
        copy_tree(assembled_root, staged_ns / "assembled" / "app")
    else:
        copy_tree(assembled_root, staged_ns / "assembled")
    copy_tree(resources, staged_ns / "resources" / "open-design")
    if platform == "windows":
        remove_tree(ns_root / "builder")
        # The builder tree is gone now; verify against the node binary that
        # actually ships in the staged bundle, not the deleted source copy.
        node_path = staged_ns / "resources" / "open-design" / "bin" / "node.exe"
    (stage / "runtime" / pack).mkdir(parents=True, exist_ok=True)
    align_package_versions(stage, pack, namespace, args.version)

    run(
        [sys.executable, str(harness / "scripts" / "make-launcher.py"), platform, pack, namespace,
         str(stage / "launcher"), args.version or ""],
        cwd=workspace,
    )
    run(
        [sys.executable, str(harness / "scripts" / "make-readme.py"), platform, pack, namespace,
         str(stage / "README.md"), args.arch, args.version],
        cwd=workspace,
    )
    stage_docs(harness, stage, platform)
    stage_license(workspace, stage)
    write_manifest(stage, platform, args.arch, namespace, args.version, args.upstream_ref, node_path)

    # macOS/Windows pack runs @electron/rebuild on better-sqlite3; this bundle
    # runs under plain Node, so restore the Node ABI in the staged copy and
    # prove both native modules load with the bundled runtime.
    rebuild_native_for_node(platform, staged_ns / "assembled" / "app", env, workspace)
    verify_native_modules(node_path, staged_ns / "assembled" / "app", env)

    # The upstream web build has no narrow-screen rail overlay. Keep that fix in
    # the packaging harness rather than rebuilding the whole Next app: the
    # sidecar's plain HTTP handler can inject the small CSS/JS shim into HTML.
    run(
        [
            sys.executable,
            str(harness / "scripts" / "patch-web-overlay.py"),
            str(staged_ns / "assembled" / "app" / "node_modules" / "@open-design" / "web" / "dist" / "sidecar" / "server.js"),
        ],
        cwd=workspace,
    )

    verify_linux_glibc_baseline(platform, staged_ns / "assembled" / "app")

    # ---- verification ------------------------------------------------------
    print("--- verify staged bundle ---")
    require(staged_ns / "assembled" / "app" / "node_modules" / "@open-design" / "packaged" / "dist" / "headless.mjs")
    require(staged_ns / "assembled" / "app" / "node_modules" / "@open-design" / "daemon" / "dist" / "sidecar" / "index.js")
    require(staged_ns / "assembled" / "app" / "node_modules" / "@open-design" / "web" / "dist" / "sidecar" / "index.js")
    require(staged_ns / "assembled" / "app" / "node_modules" / "@open-design" / "web" / "out" / "index.html")
    require(staged_ns / "resources" / "open-design" / "bin" / ("node.exe" if platform == "windows" else "node"))
    require(staged_ns / "resources" / "open-design" / "skills", "dir")
    require(stage / "LICENSE", "file", "upstream Apache-2.0 license must be staged at the bundle root")
    require(stage / "manifest.json", "file", "bundle manifest is required for release provenance")
    require_absent(
        staged_ns / "assembled" / "app" / "node_modules" / "electron",
        "headless bundles must not ship Electron",
    )
    patched_config = staged_ns / "assembled" / "app" / "node_modules" / "@open-design" / "web" / "next.config.ts"
    if patched_config.is_file() and "hasCmsHostReleaseInputs" in patched_config.read_text(encoding="utf-8", errors="ignore"):
        print(f"OK    next.config carries the CMS fingerprint fix: {patched_config}")
    else:
        raise SystemExit(
            f"next.config is missing the CMS fingerprint fix "
            f"(0.27.3/0.27.4 tags still ship the unpatched probe): {patched_config}"
        )

    # ---- archive -----------------------------------------------------------
    archive_name = f"OpenDesign-Headless-{platform}-{args.arch}.{archive_format}"
    archive_path = dist / archive_name
    bundle_name = f"OpenDesign-Headless-{platform}-{args.arch}"
    if archive_format == "zip":
        make_zip(stage, archive_path, bundle_name)
    else:
        make_tar_gz(stage, archive_path, bundle_name)

    # ---- smoke -------------------------------------------------------------
    if not args.skip_smoke:
        run(
            [sys.executable, str(harness / "scripts" / "smoke-headless.py"),
             str(archive_path), platform, pack, namespace],
            cwd=workspace,
        )
    else:
        print("SKIP  smoke (--skip-smoke)")

    print(json.dumps({
        "platform": platform,
        "arch": args.arch,
        "archive": str(archive_path),
        "bytes": archive_path.stat().st_size,
        "node": str(node_path),
        "namespace": namespace,
    }, indent=2))


if __name__ == "__main__":
    main()
