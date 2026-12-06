#!/usr/bin/env python3
"""Focused regression test for the HTML overlay wrapper.

This does not need a full OpenDesign bundle: it feeds the exact wrapper that
`patch-web-overlay.py` injects into the sidecar through a tiny Node HTTP server
and checks the response contract that matters for proxies and range requests.
"""
from __future__ import annotations

import http.client
import importlib.util
import json
import pathlib
import signal
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("patch_web_overlay", HERE / "patch-web-overlay.py")
if SPEC is None or SPEC.loader is None:
    raise SystemExit("cannot load patch-web-overlay.py")
overlay = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(overlay)


def wrapper_source() -> str:
    return overlay.WRAPPER.replace("%r", repr(overlay.STYLE), 1).replace("%r", repr(overlay.SCRIPT), 1)


def node_program() -> str:
    return f"""
import http from "node:http";
import {{ brotliCompressSync, brotliDecompressSync, deflateSync, gunzipSync, gzipSync, inflateSync }} from "node:zlib";
{wrapper_source()}
const page = "<!doctype html><html><head></head><body>ok</body></html>";
const gz = gzipSync(Buffer.from(page));
const br = brotliCompressSync(Buffer.from(page));
const server = http.createServer(withRailOverlay((req, res) => {{
  if (req.url === "/html") {{
    res.setHeader("ETag", "\\\"stale\\\"");
    res.setHeader("Last-Modified", "Wed, 01 Jan 2020 00:00:00 GMT");
    res.writeHead(200, {{ "Content-Type": "text/html; charset=utf-8", "Content-Length": Buffer.byteLength(page), "ETag": "\\\"stale\\\"", "Last-Modified": "Wed, 01 Jan 2020 00:00:00 GMT" }});
    res.end(page);
    return;
  }}
  if (req.url === "/html-stream") {{
    res.writeHead(200, {{ "Content-Type": "text/html" }});
    res.write(page.slice(0, 20));
    res.end(page.slice(20));
    return;
  }}
  if (req.url === "/html-gzip") {{
    res.writeHead(200, {{ "Content-Type": "text/html", "Content-Encoding": "gzip", "Content-Length": gz.length, "ETag": "\\\"stale\\\"" }});
    res.end(gz);
    return;
  }}
  if (req.url === "/html-br") {{
    res.writeHead(200, {{ "Content-Type": "text/html", "Content-Encoding": "br", "Content-Length": br.length }});
    res.end(br);
    return;
  }}
  if (req.url === "/not-found") {{
    res.writeHead(404, {{ "Content-Type": "text/html", "Content-Length": Buffer.byteLength(page) }});
    res.end(page);
    return;
  }}
  if (req.url === "/error") {{
    res.writeHead(500, {{ "Content-Type": "text/html", "Content-Length": Buffer.byteLength(page) }});
    res.end(page);
    return;
  }}
  if (req.url === "/partial") {{
    res.writeHead(206, {{ "Content-Type": "text/html", "Content-Length": 7, "Content-Range": "bytes 0-6/100" }});
    res.end("partial");
    return;
  }}
  if (req.url === "/style.css") {{
    const css = "body {{ color: red; }}";
    res.writeHead(200, {{ "Content-Type": "text/css", "Content-Length": Buffer.byteLength(css) }});
    res.end(css);
    return;
  }}
  res.writeHead(404, {{ "Content-Type": "text/plain" }});
  res.end("no");
}}));
server.listen(0, "127.0.0.1", () => {{
  console.log("PORT=" + server.address().port);
}});
process.on("SIGTERM", () => server.close(() => process.exit(0)));
"""


def request(port: int, path: str, method: str = "GET", headers: dict[str, str] | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request(method, path, headers=headers or {"Accept": "text/html"})
    response = conn.getresponse()
    body = response.read()
    result = (response.status, {key.lower(): value for key, value in response.getheaders()}, body)
    conn.close()
    return result


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="od-overlay-test-") as tmp:
        server_path = pathlib.Path(tmp) / "server.mjs"
        server_path.write_text(node_program(), encoding="utf-8")
        proc = subprocess.Popen(
            ["node", str(server_path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        try:
            assert proc.stdout is not None
            line = proc.stdout.readline().strip()
            if not line.startswith("PORT="):
                raise SystemExit(f"server did not start: {line!r} {proc.stderr.read() if proc.stderr else ''}")
            port = int(line.split("=", 1)[1])

            status, headers, body = request(port, "/html")
            assert status == 200
            assert b'id="od-rail-overlay-fix"' in body
            assert headers.get("content-length") == str(len(body))
            assert "transfer-encoding" not in headers
            assert "etag" not in headers
            assert "last-modified" not in headers

            status, headers, body = request(port, "/html-stream")
            assert status == 200
            assert b'id="od-rail-overlay-fix"' in body
            assert headers.get("content-length") == str(len(body))

            for path, decode in (("/html-gzip", gunzip_safe), ("/html-br", brotli_safe)):
                status, headers, body = request(port, path)
                assert status == 200
                assert headers.get("content-encoding") in ("gzip", "br")
                decoded = decode(body)
                assert b'id="od-rail-overlay-fix"' in decoded
                assert headers.get("content-length") == str(len(body))
                assert "etag" not in headers

            status, headers, body = request(port, "/not-found")
            assert status == 404
            assert b'id="od-rail-overlay-fix"' not in body
            assert headers.get("content-length") == str(len(body))

            status, headers, body = request(port, "/error")
            assert status == 500
            assert b'id="od-rail-overlay-fix"' not in body
            assert headers.get("content-length") == str(len(body))

            status, headers, body = request(port, "/partial")
            assert status == 206
            assert b'id="od-rail-overlay-fix"' not in body
            assert headers.get("content-length") == "7"
            assert headers.get("content-range") == "bytes 0-6/100"

            status, headers, body = request(port, "/style.css", headers={"Accept": "text/css"})
            assert status == 200
            assert b'id="od-rail-overlay-fix"' not in body
            assert headers.get("content-length") == str(len(b"body { color: red; }"))
            assert body == b"body { color: red; }"

            status, headers, body = request(port, "/html", method="HEAD")
            assert status == 200
            assert body == b""
            assert b'id="od-rail-overlay-fix"' not in body

            print("overlay test OK: 200 HTML injects; 404/500/206/CSS/HEAD pass through")
        finally:
            try:
                proc.send_signal(signal.SIGTERM)
                proc.wait(timeout=5)
            except Exception:
                proc.kill()


def gunzip_safe(data: bytes) -> bytes:
    import gzip
    return gzip.decompress(data)


def brotli_safe(data: bytes) -> bytes:
    import subprocess
    # Python 3.12 has no brotli in stdlib; use node's decoder through a tiny call.
    out = subprocess.run(
        ["node", "-e", "const z=require('zlib');const fs=require('fs');process.stdout.write(z.brotliDecompressSync(fs.readFileSync(0)))"],
        input=data,
        capture_output=True,
        check=True,
    )
    return out.stdout


if __name__ == "__main__":
    main()
