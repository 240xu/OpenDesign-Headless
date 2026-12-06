#!/usr/bin/env python3
"""Inject the narrow-screen rail overlay into the packaged web sidecar.

The upstream entry layout zeroes the nav-rail track at <=1080px instead of
turning the rail into an overlay.  Rebuilding the whole web app just for that
CSS/JS fix is unnecessary: the sidecar owns a plain Node HTTP handler, so this
patch wraps the Next request handler and injects a tiny, idempotent style +
script block into HTML responses.  It only affects the entry shell; project
pages and API responses pass through untouched.
"""
from __future__ import annotations

import sys
from pathlib import Path

MARKER = "withRailOverlay"
ZLIB_IMPORT = 'import { brotliCompressSync, brotliDecompressSync, deflateSync, gunzipSync, gzipSync, inflateSync } from "node:zlib";'

# Keep the backdrop inside .entry: a body-level fixed backdrop paints above
# the entry's fixed rail in this shell, dimming and blocking every rail button.
STYLE = """<style id="od-rail-overlay-fix">
@media (max-width:1080px){
  .entry-shell--no-header .entry.entry--rail-open{grid-template-columns:0 minmax(0,1fr)!important}
  .entry.entry--rail-open>.entry-main{grid-column:2/-1!important}
  .entry--rail-open .entry-nav-rail{position:fixed!important;inset:var(--workspace-tabs-chrome-height,44px) auto 0 0!important;width:var(--entry-rail-width,236px)!important;max-width:min(86vw,320px)!important;height:auto!important;z-index:1000!important;pointer-events:auto!important;overflow-y:auto!important;overflow-x:hidden!important;background:var(--bg-elevated,var(--bg-panel,#fff))!important;box-shadow:0 24px 80px #0000003d!important;border-right:1px solid var(--border,#e5e5e5)!important;transform:none!important}
  .entry--rail-open .entry-nav-rail__panel{margin:0 12px 8px!important}
  .od-rail-overlay-backdrop{position:fixed;inset:var(--workspace-tabs-chrome-height,44px) 0 0 0;background:#00000047;z-index:999}
  html.od-rail-overlay-open{overflow:hidden}
  .od-rail-overlay-opener{position:fixed;top:calc(var(--workspace-tabs-chrome-height,44px) + 8px);left:12px;z-index:1001;width:38px;height:38px;border-radius:12px;border:1px solid var(--border,#ddd);background:var(--bg-elevated,#fff);box-shadow:0 6px 20px #0000001f;display:flex;align-items:center;justify-content:center;cursor:pointer;color:var(--text,#111)}
}
/* The recent-project ⋮ is absolutely positioned over the row's trailing edge;
   without an explicit stacking order its click target is reported as covered
   by the project-name span in some Chromium layouts. Keep the trigger above
   the row and hit-testable at every rail width. */
.entry-nav-rail__recent-row{position:relative;z-index:2}
.entry-nav-rail__recent-more{position:absolute;z-index:3;pointer-events:auto}
/* Keep the hidden attribute authoritative outside the overlay media query too:
   the app's button reset can otherwise turn the static opener into a visible
   top-left control at 1081px and on project pages. */
.od-rail-overlay-opener[hidden]{display:none!important}
/* The compact CloudSignInTip is portaled to body and fixed at bottom-left at
   <=1100px, where it sits on top of the first social link.  Keep it above the
   footer's social row so Feishu/X/mail remain clickable. */
@media (max-width:1100px){
  .od-rail-footer-safe .entry-local-mode-tip{bottom:calc(56px + env(safe-area-inset-bottom,0px))!important}
}
</style>"""

SCRIPT = """<script id="od-rail-overlay-fix-script">
(function(){
  if (window.__odRailOverlayFixInstalled) return;
  window.__odRailOverlayFixInstalled = true;
  var mq = window.matchMedia('(max-width:1080px)');
  var backdrop = null;
  var opener = null;
  function toggle(){ return document.querySelector('.entry-nav-rail__collapse'); }
  function isOpen(){ return !!document.querySelector('.entry--rail-open'); }
  function close(){ var t = toggle(); if (t && t.getAttribute('aria-expanded') === 'true') t.click(); }
  function openRail(){
    var rail = document.querySelector('.entry-nav-rail');
    if (rail) rail.removeAttribute('inert');
    window.setTimeout(function(){
      var t = toggle();
      if (t) t.click();
    }, 0);
  }
  function ensureOpener(){
    if (opener) return;
    opener = document.createElement('button');
    opener.type = 'button';
    opener.className = 'od-rail-overlay-opener';
    opener.setAttribute('aria-label', '展开侧栏');
    opener.innerHTML = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 6h16M4 12h16M4 18h16"/></svg>';
    opener.addEventListener('click', openRail);
    document.body.appendChild(opener);
  }
  function sync(){
    var hasRail = !!document.querySelector('.entry-nav-rail');
    var active = mq.matches && isOpen();
    document.documentElement.classList.toggle('od-rail-footer-safe', hasRail && isOpen());
    document.documentElement.classList.toggle('od-rail-overlay-open', active);
    if (active && (!backdrop || !backdrop.isConnected)) {
      backdrop = document.createElement('div');
      backdrop.className = 'od-rail-overlay-backdrop';
      backdrop.setAttribute('aria-hidden', 'true');
      backdrop.addEventListener('click', close);
    }
    if (active && backdrop) {
      var entry = document.querySelector('.entry');
      var rail = document.querySelector('.entry-nav-rail');
      if (entry && backdrop.parentElement !== entry) entry.insertBefore(backdrop, rail);
    } else if (!active && backdrop) {
      backdrop.remove();
      backdrop = null;
    }
    ensureOpener();
    opener.hidden = !(mq.matches && hasRail && !active);
  }
  document.addEventListener('click', function(event){
    if (!mq.matches || !isOpen()) return;
    var target = event.target;
    if (target && target.closest && target.closest('.entry-nav-rail__btn, .entry-nav-rail__recent-item')) {
      window.setTimeout(close, 0);
    }
  }, true);
  document.addEventListener('keydown', function(event){
    if (event.key === 'Escape' && mq.matches && isOpen()) close();
  });
  if (mq.addEventListener) mq.addEventListener('change', sync); else mq.addListener(sync);
  window.addEventListener('resize', sync);
  new MutationObserver(sync).observe(document.body, {subtree:true, childList:true, attributes:true, attributeFilter:['class','aria-expanded']});
  sync();
})();
</script>"""

WRAPPER = r"""
const OD_RAIL_OVERLAY_STYLE = %r;
const OD_RAIL_OVERLAY_SCRIPT = %r;

function odHeaderMap(headers) {
    const out = {};
    if (!headers) return out;
    if (Array.isArray(headers)) {
        for (let i = 0; i + 1 < headers.length; i += 2) {
            out[String(headers[i]).toLowerCase()] = headers[i + 1];
        }
        return out;
    }
    for (const [key, value] of Object.entries(headers)) {
        out[String(key).toLowerCase()] = value;
    }
    return out;
}

function withRailOverlay(handler) {
    return (request, response) => {
        const accept = String(request.headers.accept || "");
        if (request.method === "HEAD" || !accept.includes("text/html")) {
            return handler(request, response);
        }

        const originalWriteHead = response.writeHead;
        const originalWrite = response.write;
        const originalEnd = response.end;
        const originalFlushHeaders = response.flushHeaders;
        const chunks = [];
        let mode = "unknown"; // unknown | transform | passthrough
        let statusCode = 200;
        let statusMessage;
        let headHeaders = {};
        let headCalled = false;
        let headSent = false;
        let ended = false;

        function currentHeaders() {
            const headers = {};
            try {
                for (const [key, value] of Object.entries(this.getHeaders())) {
                    headers[String(key).toLowerCase()] = value;
                }
            } catch {}
            return { ...headers, ...headHeaders };
        }

        function isHtml(status, headers) {
            return Number(status) === 200
                && String(headers["content-type"] || "").toLowerCase().includes("text/html");
        }

        function sendHead(authoritativeHeaders) {
            if (headSent) return;
            const headers = authoritativeHeaders || currentHeaders.call(this);
            if (statusMessage === undefined) {
                originalWriteHead.call(this, statusCode, headers);
            } else {
                originalWriteHead.call(this, statusCode, statusMessage, headers);
            }
            headSent = true;
        }

        function sendPassthrough() {
            sendHead.call(this);
            const pending = chunks.splice(0);
            for (const chunk of pending) originalWrite.call(this, chunk);
            return originalEnd.call(this);
        }

        response.writeHead = function (nextStatus, nextMessage, nextHeaders) {
            let headers = nextHeaders;
            let message = nextMessage;
            if (typeof message !== "string") {
                headers = message;
                message = undefined;
            }
            statusCode = Number(nextStatus);
            statusMessage = message;
            headHeaders = odHeaderMap(headers);
            headCalled = true;
            const merged = currentHeaders.call(this);
            mode = isHtml(statusCode, merged) ? "transform" : "passthrough";
            if (mode === "passthrough") {
                sendHead.call(this);
            }
            return this;
        };

        response.write = function (chunk, encoding, callback) {
            if (typeof encoding === "function") {
                callback = encoding;
                encoding = undefined;
            }
            if (mode === "unknown") {
                mode = isHtml(this.statusCode, currentHeaders.call(this)) ? "transform" : "passthrough";
            }
            if (mode === "transform") {
                if (chunk != null) chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk, encoding));
                if (typeof callback === "function") process.nextTick(callback);
                return true;
            }
            return originalWrite.call(this, chunk, encoding, callback);
        };

        response.flushHeaders = function () {
            if (mode === "unknown") {
                mode = isHtml(this.statusCode, currentHeaders.call(this)) ? "transform" : "passthrough";
            }
            if (mode === "transform") return;
            return originalFlushHeaders.call(this);
        };

        response.end = function (chunk, encoding, callback) {
            if (typeof chunk === "function") {
                callback = chunk;
                chunk = undefined;
                encoding = undefined;
            } else if (typeof encoding === "function") {
                callback = encoding;
                encoding = undefined;
            }
            if (ended) return originalEnd.call(this, chunk, encoding, callback);
            ended = true;
            if (chunk != null) chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk, encoding));

            if (mode === "unknown") {
                mode = isHtml(this.statusCode, currentHeaders.call(this)) ? "transform" : "passthrough";
            }
            if (mode === "passthrough") {
                if (!headSent) return sendPassthrough.call(this);
                const pending = chunks.splice(0);
                for (const item of pending) originalWrite.call(this, item);
                return originalEnd.call(this, undefined, undefined, callback);
            }

            const headers = currentHeaders.call(this);
            let body = Buffer.concat(chunks);
            chunks.length = 0;
            const contentEncoding = String(headers["content-encoding"] || "").toLowerCase();
            let decoded = body;
            let supported = true;
            try {
                if (contentEncoding.includes("br")) decoded = brotliDecompressSync(body);
                else if (contentEncoding.includes("gzip")) decoded = gunzipSync(body);
                else if (contentEncoding.includes("deflate")) decoded = inflateSync(body);
                else if (contentEncoding) supported = false;
            } catch {
                supported = false;
            }

            let changed = false;
            if (supported) {
                let html = decoded.toString("utf8");
                if (!html.includes('id="od-rail-overlay-fix"')) {
                    html = html.includes("</head>")
                        ? html.replace("</head>", OD_RAIL_OVERLAY_STYLE + "</head>")
                        : OD_RAIL_OVERLAY_STYLE + html;
                    html = html.includes("</body>")
                        ? html.replace("</body>", OD_RAIL_OVERLAY_SCRIPT + "</body>")
                        : html + OD_RAIL_OVERLAY_SCRIPT;
                    const raw = Buffer.from(html, "utf8");
                    if (contentEncoding.includes("br")) body = brotliCompressSync(raw);
                    else if (contentEncoding.includes("gzip")) body = gzipSync(raw);
                    else if (contentEncoding.includes("deflate")) body = deflateSync(raw);
                    else body = raw;
                    changed = true;
                }
            }

            if (changed) {
                delete headers["content-length"];
                delete headers["transfer-encoding"];
                delete headers["etag"];
                delete headers["last-modified"];
                delete headers["content-md5"];
                headers["content-length"] = String(body.length);

                // Node's writeHead() merges headers previously set with
                // setHeader(); Next.js uses setHeader for ETag/Last-Modified.
                // Passing an authoritative map alone cannot remove them, so
                // drop those validation headers from the response object too.
                for (const name of ["etag", "last-modified", "content-md5"]) {
                    try { this.removeHeader(name); } catch {}
                }
            }

            // Pass the normalized map explicitly: currentHeaders() would merge
            // back the sidecar's stale ETag/Last-Modified/Content-Length from
            // getHeaders(), undoing the deletions above.
            headHeaders = headers;
            sendHead.call(this, headers);
            writeBody.call(this, body);
            return originalEnd.call(this, undefined, undefined, callback);
        };

        function writeBody(body) {
            if (body && body.length > 0) originalWrite.call(this, body);
        }

        return handler(request, response);
    };
}
"""


def patch(server_js: Path) -> None:
    text = server_js.read_text(encoding="utf-8")
    if MARKER in text:
        print(f"SKIP  rail overlay already present: {server_js}")
        return
    if ZLIB_IMPORT not in text:
        first_nl = text.find("\n")
        if first_nl < 0 or not text.startswith("import "):
            raise SystemExit(f"cannot place zlib import in {server_js}")
        text = text[: first_nl + 1] + ZLIB_IMPORT + "\n" + text[first_nl + 1 :]
    anchor = "async function startRegularNextSidecar(runtime, webRoot, port) {"
    if anchor not in text:
        raise SystemExit(f"anchor not found in {server_js}")
    text = text.replace(anchor, WRAPPER.replace("%r", repr(STYLE), 1).replace("%r", repr(SCRIPT), 1) + anchor, 1)
    old = "    const handleRequest = app.getRequestHandler();\n"
    new = "    const handleRequest = withRailOverlay(app.getRequestHandler());\n"
    if old not in text:
        raise SystemExit(f"handleRequest anchor not found in {server_js}")
    text = text.replace(old, new, 1)
    server_js.write_text(text, encoding="utf-8")
    print(f"PATCHED rail overlay: {server_js}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(f"usage: {sys.argv[0]} <path/to/server.js>")
    patch(Path(sys.argv[1]))
