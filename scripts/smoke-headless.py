#!/usr/bin/env python3
"""Extract a packaged bundle, start the launcher, and prove the web UI serves.

The launcher is a *bootstrap*: `headless.mjs` spawns a detached supervisor and
exits 0. The supervisor's stdio is `ignore, ignore, ignore`, so the URL is never
printed to the launcher's stdout. Readiness is therefore detected from the
process tree: find the bundle's node processes, enumerate their listening TCP
ports, and require an HTTP 200 on one of them.

That check must pass before an artifact is uploaded.

Exit codes: 0 success, 1 failure (log tails are printed for CI).
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid
import zipfile
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

FAIL_PATTERNS = [
    r"Cannot find module",
    r"ERR_MODULE_NOT_FOUND",
    r"failed to resolve",
    r"failed to resolve @open-design/web package root",
    r"ENOENT.*layout\.tsx",
    r"exited before a generation became ready",
    r"exec: .*: not found",
    r"daemon did not report a URL",
    r"web sidecar did not become ready",
]
BOOT_TIMEOUT_SECONDS = 300
PROCESS_GRACE_SECONDS = 90


def run(argv: list[str], timeout: int = 20) -> str:
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return (proc.stdout or "") + (proc.stderr or "")


def extract(archive: pathlib.Path, destination: pathlib.Path) -> pathlib.Path:
    # Normalize before extracting: on macOS tempfile returns /var/..., a
    # symlink to /private/var. The launcher resolves symlinks (pwd -P) and
    # starts node with the physical path, so pgrep below must use the same
    # physical prefix or it never matches the running bundle.
    if os.name != "nt":
        destination = destination.resolve()
    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as zf:
            for info in zf.infolist():
                path = zf.extract(info, destination)
                mode = (info.external_attr >> 16) & 0xFFFF
                if mode:
                    os.chmod(path, mode)
    else:
        with tarfile.open(archive) as tar:
            try:
                tar.extractall(destination, filter="tar")
            except TypeError:
                # Python < 3.12 has no extraction filters.
                tar.extractall(destination)
    # The archive may or may not carry a top-level bundle directory.
    if (destination / "launcher").is_dir():
        return destination
    children = [item for item in destination.iterdir() if (item / "launcher").is_dir()]
    if len(children) == 1:
        return children[0]
    raise SystemExit(f"cannot locate bundle root under {destination}")


def launcher_path(root: pathlib.Path, platform: str, namespace: str) -> pathlib.Path:
    name = f"opendesign-headless-{namespace}"
    if platform == "windows":
        name += ".cmd"
    return root / "launcher" / name


def read_logs(root: pathlib.Path) -> str:
    parts: list[str] = []
    for path in sorted(root.glob("runtime/*/namespaces/*/logs/*/latest.log")):
        try:
            parts.append(f"--- {path.relative_to(root)} ---\n{path.read_text(encoding='utf-8', errors='ignore')}")
        except OSError:
            continue
    return "\n".join(parts)


def fatal_signature(log: str) -> str | None:
    for pattern in FAIL_PATTERNS:
        match = re.search(pattern, log)
        if match:
            return match.group(0)
    return None


def bundle_pids(root: pathlib.Path) -> list[int]:
    if os.name == "nt":
        quoted = str(root).replace("'", "''")
        script = (
            "Get-CimInstance Win32_Process | "
            f"Where-Object {{ $_.CommandLine -like '*{quoted}*' }} | "
            "Select-Object -ExpandProperty ProcessId"
        )
        out = run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], timeout=30)
        return sorted({int(item) for item in out.split() if item.strip().isdigit()})

    out = run(["pgrep", "-f", str(root)])
    pids = {int(item) for item in out.split() if item.isdigit()}
    pids.discard(os.getpid())
    return sorted(pids)


def listening_ports(pids: list[int]) -> list[int]:
    if not pids:
        return []

    if os.name == "nt":
        id_list = ",".join(str(pid) for pid in pids)
        script = (
            f"$p = @({id_list}); "
            "Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | "
            "Where-Object { $p -contains $_.OwningProcess } | "
            "Select-Object -ExpandProperty LocalPort"
        )
        out = run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], timeout=30)
        return sorted({int(item) for item in out.split() if item.strip().isdigit()})

    lsof = shutil.which("lsof")
    if lsof:
        out = run([lsof, "-nP", "-a", "-p", ",".join(str(pid) for pid in pids),
                   "-iTCP", "-sTCP:LISTEN", "-Fn"])
        return sorted({int(match.group(1)) for match in re.finditer(r"^n.*:(\d+)$", out, re.M)})

    # Fallback for minimal Linux images without lsof.
    out = run(["ss", "-ltnp"])
    ports: set[int] = set()
    wanted = set(pids)
    for line in out.splitlines():
        match = re.search(r"pid=(\d+)", line)
        if match is None or int(match.group(1)) not in wanted:
            continue
        local = line.split()[3] if len(line.split()) > 3 else ""
        port_match = re.search(r":(\d+)$", local)
        if port_match:
            ports.add(int(port_match.group(1)))
    return sorted(ports)


def probe(port: int) -> bool:
    try:
        with urlopen(f"http://127.0.0.1:{port}/", timeout=4) as response:
            return response.status == 200
    except (URLError, OSError, ValueError):
        return False


def cleanup(process: subprocess.Popen[bytes], root: pathlib.Path) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)],
                       check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        quoted = str(root).replace("'", "''")
        script = (
            "Get-CimInstance Win32_Process | "
            f"Where-Object {{ $_.CommandLine -like '*{quoted}*' }} | "
            "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
        )
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                       check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return

    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(os.getpgid(process.pid), sig)
        except (ProcessLookupError, PermissionError):
            pass
        time.sleep(1.0)
    for pid in bundle_pids(root):
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass



def http_request(url: str, method: str = "GET", payload: dict | None = None,
                 accept: str = "application/json", timeout: int = 20) -> tuple[int, str]:
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
    request = Request(url, data=data, method=method)
    request.add_header("Accept", accept)
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urlopen(request, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8", errors="replace")
    except HTTPError as error:
        return error.code, error.read().decode("utf-8", errors="replace")
    except (URLError, OSError, ValueError) as error:
        return 0, str(error)


def assert_web_overlay(url: str) -> None:
    status, html = http_request(f"{url}/", accept="text/html")
    if status != 200:
        raise SystemExit(f"smoke failed: web root returned HTTP {status}: {html[:1000]}")
    missing = [
        marker
        for marker in (
            "od-rail-overlay-fix",
            "od-rail-overlay-opener",
            "--workspace-tabs-chrome-height",
            "entry.insertBefore(backdrop, rail)",
            "od-rail-footer-safe",
            "od-rail-overlay-opener[hidden]",
            "entry-nav-rail__recent-more{position:absolute;z-index:3",
        )
        if marker not in html
    ]
    if missing:
        raise SystemExit(
            "smoke failed: narrow-screen rail overlay shim is missing from HTML: "
            + ", ".join(missing)
        )
    print("smoke OK: narrow-screen rail overlay shim is present (stacking + footer checks)")


def assert_headless_terminal(url: str) -> None:
    project_id = str(uuid.uuid4())
    status, body = http_request(
        f"{url}/api/projects",
        method="POST",
        payload={"id": project_id, "name": "headless-smoke-terminal"},
    )
    if status != 200:
        raise SystemExit(f"smoke failed: project create returned HTTP {status}: {body[:1000]}")
    try:
        status, body = http_request(
            f"{url}/api/projects/{project_id}/terminals",
            method="POST",
            payload={"cols": 80, "rows": 24},
        )
        if status != 200:
            raise SystemExit(
                f"smoke failed: terminal create returned HTTP {status}: {body[:2000]}"
            )
        try:
            terminal_id = json.loads(body)["terminal"]["id"]
        except (KeyError, TypeError, json.JSONDecodeError) as error:
            raise SystemExit(f"smoke failed: terminal response has no id: {body[:2000]}") from error

        # A 200 only means the PTY record was created. If the project cwd did
        # not exist, bash's chdir fails and the session exits with code 1 a few
        # milliseconds later. Require it to still be running after a short
        # observation window; this is the regression gate for the build-layer
        # ensureProject patch.
        deadline = time.time() + 3.0
        last_terminal = None
        while time.time() < deadline:
            status, body = http_request(f"{url}/api/projects/{project_id}/terminals")
            if status != 200:
                raise SystemExit(
                    f"smoke failed: terminal list returned HTTP {status}: {body[:2000]}"
                )
            try:
                terminals = json.loads(body).get("terminals", [])
            except json.JSONDecodeError as error:
                raise SystemExit(f"smoke failed: terminal list is not JSON: {body[:2000]}") from error
            last_terminal = next((item for item in terminals if item.get("id") == terminal_id), None)
            if last_terminal is None:
                raise SystemExit(f"smoke failed: terminal {terminal_id} disappeared from the list")
            if last_terminal.get("status") != "running" or last_terminal.get("exitCode") is not None:
                raise SystemExit(
                    "smoke failed: terminal exited immediately "
                    f"(status={last_terminal.get('status')!r}, "
                    f"exitCode={last_terminal.get('exitCode')!r}, "
                    f"cwd={last_terminal.get('cwd')!r})"
                )
            time.sleep(0.25)

        print(f"smoke OK: terminal stayed running ({terminal_id})")
        status, body = http_request(
            f"{url}/api/projects/{project_id}/terminals/{terminal_id}",
            method="DELETE",
        )
        if status != 200:
            raise SystemExit(
                f"smoke failed: terminal delete returned HTTP {status}: {body[:2000]}"
            )

        # The route kills the PTY. An interactive bash ignores SIGTERM, so the
        # observable proof is the list transitioning out of running to an
        # exited record. This is the regression gate for the SIGKILL patch.
        deadline = time.time() + 5.0
        while time.time() < deadline:
            status, body = http_request(f"{url}/api/projects/{project_id}/terminals")
            if status != 200:
                raise SystemExit(
                    f"smoke failed: terminal list after delete returned HTTP {status}"
                )
            try:
                terminals = json.loads(body).get("terminals", [])
            except json.JSONDecodeError as error:
                raise SystemExit(
                    f"smoke failed: terminal list after delete is not JSON: {body[:2000]}"
                ) from error
            deleted = next((item for item in terminals if item.get("id") == terminal_id), None)
            if (
                deleted
                and deleted.get("status") != "running"
                and (deleted.get("exitCode") is not None or deleted.get("signal"))
            ):
                break
            time.sleep(0.25)
        else:
            raise SystemExit(
                "smoke failed: terminal remained running after delete "
                f"(last={deleted!r})"
            )
        print(f"smoke OK: terminal stopped after delete ({deleted.get('signal') or deleted.get('exitCode')})")
    finally:
        http_request(f"{url}/api/projects/{project_id}", method="DELETE")


def assert_health_version(url: str, expected: str) -> None:
    if not expected or expected in {"unknown", "0.0.0"}:
        return
    status, body = http_request(f"{url}/api/health")
    if status != 200:
        raise SystemExit(f"smoke failed: health returned HTTP {status}: {body[:1000]}")
    try:
        actual = json.loads(body).get("version")
    except json.JSONDecodeError as error:
        raise SystemExit(f"smoke failed: health is not JSON: {body[:1000]}") from error
    if actual != expected:
        raise SystemExit(
            f"smoke failed: health version {actual!r} does not match bundle version {expected!r}"
        )
    print(f"smoke OK: health version matches bundle ({actual})")


def main() -> None:
    if len(sys.argv) != 5:
        raise SystemExit("usage: smoke-headless.py <archive> <platform> <pack> <namespace>")
    archive = pathlib.Path(sys.argv[1]).resolve()
    platform, pack, namespace = sys.argv[2:5]

    with tempfile.TemporaryDirectory(prefix="od-headless-smoke-") as tmp:
        tmp_path = pathlib.Path(tmp)
        root = extract(archive, tmp_path)
        launcher = launcher_path(root, platform, namespace)
        if not launcher.is_file():
            raise SystemExit(f"launcher missing after extraction: {launcher}")
        try:
            manifest_version = json.loads((root / "manifest.json").read_text(encoding="utf-8")).get("version", "")
        except (OSError, json.JSONDecodeError) as error:
            raise SystemExit(f"smoke failed: cannot read manifest version: {error}") from error

        log_path = tmp_path / "run.log"
        env = os.environ.copy()
        env.pop("OD_ROOT", None)

        if platform == "windows":
            argv = ["cmd.exe", "/d", "/s", "/c", str(launcher)]
            popen_extra = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}  # type: ignore[attr-defined]
        else:
            os.chmod(launcher, 0o755)
            argv = [str(launcher)]
            popen_extra = {"start_new_session": True}

        print(f"+ {argv}", flush=True)
        started = time.time()
        with log_path.open("wb") as log_file:
            process = subprocess.Popen(
                argv,
                cwd=root,
                env=env,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                **popen_extra,
            )

            try:
                url_port: int | None = None
                last_pids: list[int] = []
                while time.time() - started < BOOT_TIMEOUT_SECONDS:
                    logs = read_logs(root)
                    fatal = fatal_signature(logs)
                    if fatal:
                        raise SystemExit(
                            f"smoke failed: fatal signature {fatal!r}\n--- logs ---\n{logs[-6000:]}"
                        )

                    last_pids = bundle_pids(root)
                    if last_pids:
                        for port in listening_ports(last_pids):
                            if probe(port):
                                url_port = port
                                break
                    if url_port is not None:
                        break

                    if not last_pids and time.time() - started > PROCESS_GRACE_SECONDS:
                        raise SystemExit(
                            "smoke failed: no bundle process appeared within "
                            f"{PROCESS_GRACE_SECONDS}s\n--- launcher log ---\n"
                            f"{log_path.read_text(encoding='utf-8', errors='ignore')[-4000:]}"
                            "\n--- sidecar logs ---\n"
                            f"{read_logs(root)[-8000:]}"
                        )
                    time.sleep(2.0)

                if url_port is None:
                    logs = read_logs(root) + log_path.read_text(encoding="utf-8", errors="ignore")
                    raise SystemExit(
                        f"smoke failed: no listening web port returned 200 within {BOOT_TIMEOUT_SECONDS}s\n"
                        f"--- pids --- {last_pids}\n--- logs ---\n{logs[-6000:]}"
                    )

                smoke_url = f"http://127.0.0.1:{url_port}"
                assert_web_overlay(smoke_url)
                assert_health_version(smoke_url, manifest_version)
                assert_headless_terminal(smoke_url)
            finally:
                cleanup(process, root)

        elapsed = round(time.time() - started, 1)
        url = f"http://127.0.0.1:{url_port}"
        print(f"smoke OK: {url} served HTTP 200 in {elapsed}s")
        print(json.dumps({
            "url": url,
            "seconds": elapsed,
            "platform": platform,
            "pack": pack,
            "pids": last_pids,
        }))


if __name__ == "__main__":
    main()
