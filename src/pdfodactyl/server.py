"""A small web server on 127.0.0.1 for the review page. Nothing leaves your computer."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .session import Session

STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}


def _static(name: str) -> bytes:
    return resources.files("pdfodactyl").joinpath("web", name).read_bytes()


def _reveal(path: Path, open_file: bool) -> None:
    if sys.platform == "darwin":
        cmd = ["open", str(path)] if open_file else ["open", "-R", str(path)]
    elif sys.platform.startswith("win"):
        cmd = ["explorer", str(path)] if open_file else ["explorer", "/select,", str(path)]
    else:
        cmd = ["xdg-open", str(path if open_file else path.parent)]
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class Lifetime:
    """Decides when the server can stop: the tab was closed, or nobody has looked for a long time.

    The page reports its own closing; a reload sends that report too, so the
    server waits a few seconds for the page to come back before it stops.
    """

    GRACE = 6.0  # seconds to wait for a reload after the tab reported closing
    IDLE = 30 * 60.0  # seconds without any request, once the page was open

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.last_seen = clock()
        self.seen_page = False
        self.closing_since: float | None = None

    def touch(self, page: bool = False) -> None:
        self.last_seen = self.clock()
        self.seen_page = self.seen_page or page
        self.closing_since = None

    def closed(self) -> None:
        self.closing_since = self.clock()

    def should_stop(self) -> bool:
        now = self.clock()
        if self.closing_since is not None and now - self.closing_since >= self.GRACE:
            return True
        return self.seen_page and now - self.last_seen >= self.IDLE


def make_handler(session: Session, server_ref: list[ThreadingHTTPServer], lifetime: Lifetime | None = None):
    life = lifetime or Lifetime()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:  # keep the terminal quiet
            pass

        def _host_ok(self) -> bool:
            # refuse requests that reach us under another name (DNS rebinding)
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
            return host in ("127.0.0.1", "localhost", "[::1]")

        def _send(self, code: int, body: bytes, ctype: str, cache: bool = False) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "max-age=3600" if cache else "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, data, code: int = 200) -> None:
            self._send(code, json.dumps(data).encode(), "application/json")

        def do_GET(self) -> None:
            if not self._host_ok():
                return self._send(403, b"forbidden", "text/plain")
            url = urlparse(self.path)
            life.touch(page=url.path == "/")
            if url.path == "/api/ping":
                return self._json({"ok": True})
            if url.path in STATIC:
                name, ctype = STATIC[url.path]
                return self._send(200, _static(name), ctype)
            if url.path == "/api/state":
                return self._json(session.state())
            if url.path == "/api/page":
                q = parse_qs(url.query)
                try:
                    png = session.page_png(int(q["doc"][0]), int(q["page"][0]))
                except (KeyError, ValueError, IndexError):
                    return self._send(404, b"not found", "text/plain")
                return self._send(200, png, "image/png", cache=True)
            self._send(404, b"not found", "text/plain")

        def do_POST(self) -> None:
            if not self._host_ok():
                return self._send(403, b"forbidden", "text/plain")
            length = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except json.JSONDecodeError:
                return self._json({"error": "bad json"}, 400)
            url = urlparse(self.path)
            if url.path == "/api/closed":
                # sent by the closing tab, which cannot add headers; the token
                # proves it came from our own page
                if isinstance(body, dict) and body.get("token") == session.token:
                    life.closed()
                    return self._json({"ok": True})
                return self._send(403, b"forbidden", "text/plain")
            # a custom header cannot be sent cross-site without a preflight we never answer
            if self.headers.get("X-Pdfodactyl") != "1":
                return self._send(403, b"forbidden", "text/plain")
            life.touch()
            try:
                if url.path == "/api/apply":
                    result = session.apply(
                        int(body["doc"]),
                        {str(k): bool(v) for k, v in body.get("enabled", {}).items()},
                        list(body.get("manual", [])),
                        body.get("remember"),
                        body.get("outName"),
                    )
                    return self._json({"doc": result, "state": session.state()})
                if url.path in ("/api/reveal", "/api/open"):
                    d = session.docs[int(body["doc"])]
                    if d.out.exists():
                        _reveal(d.out, open_file=url.path == "/api/open")
                    return self._json({"ok": True})
                if url.path == "/api/quit":
                    self._json({"ok": True})
                    threading.Thread(target=server_ref[0].shutdown, daemon=True).start()
                    return
            except Exception as exc:
                return self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)
            self._send(404, b"not found", "text/plain")

    return Handler


def serve(session: Session, port: int = 0, open_browser: bool = True) -> None:
    ref: list[ThreadingHTTPServer] = []
    life = Lifetime()
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(session, ref, life))
    ref.append(httpd)
    url = f"http://127.0.0.1:{httpd.server_address[1]}/"
    print(f"Review page: {url}")
    print("When you are done, click Finish on the page or close its tab (or press Ctrl+C here).")
    sys.stdout.flush()

    def watch() -> None:
        while True:
            time.sleep(1)
            if life.should_stop():
                httpd.shutdown()
                return

    threading.Thread(target=watch, daemon=True).start()
    if open_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
