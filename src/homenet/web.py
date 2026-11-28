"""The homenet web page on http://127.0.0.1:<port>: who's home, plus the live Wi-Fi / Bluetooth / network monitor.

By default it only listens on this PC. Reading is GET; anything that changes something (snapshot, recording,
survey, capture) is a POST that must carry this run's random token and come from the page itself (Origin check), so
other websites open in the same browser can't trigger it.

With LAN access on ('web --lan'), phones on the home network can open it too, but only with the access key (see
remote.py): a cookie set by the /k/<KEY> link, or the key in a header for the Termux phone script.
"""

from __future__ import annotations

import hmac
import json
import re
import secrets
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Callable

from homenet import remote

LOCAL_HOSTS = {"127.0.0.1", "localhost"}
TOKEN_HEADER = "X-Homenet-Token"
MAX_BODY = 4096
DRAIN_MAX = 256 * 1024  # an unread POST body up to this size is read before answering
MAX_PHONE_BODY = 64 * 1024
MAX_PLAN_BODY = 12 * 1024 * 1024  # a floor plan picture (8 MB) as base64
MAX_BACKFILL_BODY = 4 * 1024 * 1024  # a batch of readings the phone saved while the PC was out of reach
LOOPBACK = {"127.0.0.1", "::1", "::ffff:127.0.0.1"}
STATIC = {"/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/app.css": ("app.css", "text/css; charset=utf-8")}
# Served without the access key: no secrets, and Chrome fetches the manifest without cookies.
PUBLIC_IMAGES = ("icon-192.png", "icon-512.png", "icon-survey.png", "icon-stop.png", "icon-room.png")
MANIFEST = {
    "name": "homenet", "short_name": "homenet", "description": "Who's home, Wi-Fi, Bluetooth and network health",
    "start_url": "/", "scope": "/", "display": "standalone", "background_color": "#f6f7f9", "theme_color": "#2b6cb0",
    "icons": [{"src": "/icon-192.png", "sizes": "192x192", "type": "image/png"},
              {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png"}],
}
REPORT_NAME = re.compile(r"^survey_[\w-]{1,80}\.html$")

PAGE_CSP = "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
REPORT_CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; frame-ancestors 'none'"


def static_text(name: str) -> str:
    return resources.files("homenet").joinpath("static", name).read_text(encoding="utf-8")


def static_bytes(name: str) -> bytes:
    return resources.files("homenet").joinpath("static", name).read_bytes()


LOCKED_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>homenet</title>
<style>body{font:16px/1.5 system-ui,sans-serif;max-width:32em;margin:40px auto;padding:0 16px}</style></head>
<body><h1>homenet</h1><p>{message}</p><p>On the PC, the link is on the homenet page's Tools tab, or run
<code>python -m homenet phone key</code>. It looks like <code>http://192.168.1.50:8765/k/ABCDE-FGHJK</code>.</p>
</body></html>"""


def make_handler(get_board: Callable[[], dict], monitor=None, token: str = "", surveys: Path | None = None,
                 lan=None):
    """lan: a remote.LanAccess when phones may connect (web --lan), else None (this PC only)."""
    pages = {"/": static_text("index.html").replace("{{TOKEN}}", token)}
    for path, (name, _) in STATIC.items():
        pages[path] = static_text(name)
    images = {f"/{name}": static_bytes(name) for name in PUBLIC_IMAGES}
    manifest = json.dumps(MANIFEST).encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        def _drain(self) -> None:
            """Read a POST body we're refusing unread: answering first makes Windows reset the connection, so the
            sender sees an error instead of our answer. Too big to read: close the connection after answering."""
            if self.command != "POST" or getattr(self, "_body_done", False):
                return
            self._body_done = True
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if 0 < length <= DRAIN_MAX:
                self.rfile.read(length)
            elif length:
                self.close_connection = True

        def _send(self, code: int, body: bytes, ctype: str, csp: str = PAGE_CSP):
            self._drain()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", csp)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, data) -> None:
            self._send(code, json.dumps(data).encode("utf-8"), "application/json")

        def _port(self) -> int:
            return self.server.server_address[1]

        def _names(self) -> set[str]:
            return LOCAL_HOSTS | (lan.hosts if lan is not None else set())

        def _local_host(self) -> bool:
            # Only answer requests addressed to this PC by name or address, so other web pages can't read it (DNS
            # rebinding).
            names = self._names()
            allowed = {f"{h}:{self._port()}" for h in names} | names
            return (self.headers.get("Host") or "").lower() in allowed

        def _loopback(self) -> bool:
            return self.client_address[0] in LOOPBACK

        def _client(self) -> str:
            return self.client_address[0]

        def _locked(self, code: int, message: str):
            self._send(code, LOCKED_PAGE.replace("{message}", message).encode("utf-8"), "text/html; charset=utf-8",
                       REPORT_CSP)

        def _signed_in(self) -> bool:
            """This PC, or a phone with the cookie or the key header."""
            if self._loopback():
                return True
            if lan is None:
                return False
            if lan.cookie_ok(self.headers.get("Cookie")):
                return True
            given = self.headers.get(remote.KEY_HEADER)
            return bool(given) and not lan.blocked(self._client()) and lan.key_ok(self._client(), given)

        def _key_link(self, given: str):
            if lan is None:
                return self._send(404, b"Not found", "text/plain")
            if lan.blocked(self._client()):
                return self._locked(429, "Too many wrong keys. Wait a minute, then try the link again.")
            if not lan.key_ok(self._client(), given):
                return self._locked(403, "That key isn't right (or it was changed on the PC).")
            self.send_response(303)
            self.send_header("Location", "/")
            self.send_header("Set-Cookie", f"{remote.COOKIE}={lan.cookie}; Max-Age={remote.COOKIE_MAX_AGE}; "
                                           "Path=/; HttpOnly; SameSite=Lax")  # Lax: links opened from other apps still work
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):  # noqa: N802
            if not self._local_host():
                return self._send(403, b"Forbidden", "text/plain")
            path = self.path.split("?")[0]
            if path.startswith("/k/"):
                return self._key_link(path[3:])
            if path == "/phone.py":  # the Termux script: no secrets in it, so no key needed to fetch it
                # read each time, so a newer phone.py reaches the phone (its survey button updates) without a restart
                return self._send(200, static_text("phone.py").encode("utf-8"), "text/x-python; charset=utf-8")
            if path in images:
                return self._send(200, images[path], "image/png")
            if path == "/manifest.webmanifest":
                return self._send(200, manifest, "application/manifest+json")
            if not self._signed_in():
                return self._locked(403, "To open homenet from this device, open the link with the access key "
                                         "that the PC shows.")
            if path in pages:
                ctype = STATIC[path][1] if path in STATIC else "text/html; charset=utf-8"
                return self._send(200, pages[path].encode("utf-8"), ctype)
            if path == "/api/board":
                return self._json(200, get_board())
            if path.startswith("/plan/") and monitor is not None:
                got = monitor.plans.image(path[len("/plan/"):])
                if got:
                    return self._send(200, got[0], got[1])
                return self._send(404, b"Not found", "text/plain")
            if path == "/api/live":
                if monitor is None:
                    return self._json(200, {"monitor": False})
                live = monitor.live()
                live.pop("new_events", None)
                viewer = {"local": self._loopback(), "lan": lan is not None}
                if lan is not None and self._loopback():  # the key is only ever shown on the PC itself
                    viewer["link"] = lan.link(self._port())
                return self._json(200, dict(live, monitor=True, viewer=viewer))
            if path.startswith("/survey/") and surveys is not None:
                name = path[len("/survey/"):]
                file = surveys / name
                if REPORT_NAME.match(name) and file.is_file():
                    return self._send(200, file.read_bytes(), "text/html; charset=utf-8", REPORT_CSP)
            return self._send(404, b"Not found", "text/plain")

        def _body(self, limit: int):
            """The JSON body, or an (code, message) error."""
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if not 0 <= length <= limit:
                return None, (413, "Request too large.")
            self._body_done = True
            try:
                data = json.loads(self.rfile.read(length) or b"{}") if length else {}
            except ValueError:
                data = None
            if not isinstance(data, dict):
                return None, (400, "Bad request.")
            return data, None

        def _phone_refused(self):
            """The Termux phone script isn't a browser, so its key header replaces token and Origin.
            True (after answering) if refused."""
            if lan is None:
                self._json(403, {"ok": False, "message": "LAN access is off on the PC: start homenet with "
                                                         "'python -m homenet web --lan'."})
                return True
            if lan.blocked(self._client()):
                self._json(429, {"ok": False, "message": "Too many wrong keys; wait a minute."})
                return True
            if not lan.key_ok(self._client(), self.headers.get(remote.KEY_HEADER)):
                self._json(403, {"ok": False, "message": "Wrong access key: run 'python phone.py --reset'."})
                return True
            if monitor is None:
                self._json(404, {"ok": False, "message": "The live monitor isn't running on the PC."})
                return True
            return False

        def _phone_backfill(self):
            """{'readings': [...]}: what the phone saved while it couldn't reach the PC, for the phone log."""
            if self._phone_refused():
                return
            data, err = self._body(MAX_BACKFILL_BODY)
            if err:
                return self._json(err[0], {"ok": False, "message": err[1]})
            try:
                saved, skipped = monitor.phone.backfill(data.get("readings"))
            except ValueError as e:
                return self._json(400, {"ok": False, "message": str(e)})
            except OSError as e:
                return self._json(500, {"ok": False, "message": f"Couldn't write the phone log: {e}"})
            return self._json(200, {"ok": True, "saved": saved, "skipped": skipped})

        def _phone(self):
            """A live reading from the Termux phone script."""
            if self._phone_refused():
                return
            data, err = self._body(MAX_PHONE_BODY)
            if err:
                return self._json(err[0], {"ok": False, "message": err[1]})
            try:
                reading = monitor.phone.update(data)
            except ValueError as e:
                return self._json(400, {"ok": False, "message": str(e)})
            survey = monitor.survey
            status = (f"surveying {survey.current}" if survey and survey.recording and survey.source == "phone"
                      else "connected")
            return self._json(200, {"ok": True, "message": status, "rssi": reading["rssi"]})

        def _phone_room(self):
            """{'room': name} starts recording that room with the phone; {} just asks how the survey is going."""
            if self._phone_refused():
                return
            data, err = self._body(MAX_BODY)
            if err:
                return self._json(err[0], {"ok": False, "message": err[1]})
            room = data.get("room")
            if room is not None and not isinstance(room, str):
                return self._json(400, {"ok": False, "message": "The room name must be text."})
            from homenet.monitor.engine import ActionError
            try:
                state = monitor.phone_room((room or "").strip()[:60] or None)
            except ActionError as e:
                return self._json(400, {"ok": False, "message": str(e)})
            return self._json(200, dict(state, ok=True))

        def do_POST(self):  # noqa: N802
            self._body_done = False  # per request, in case the connection is kept open
            if not self._local_host():
                return self._send(403, b"Forbidden", "text/plain")
            if self.path.split("?")[0] == "/api/phone":
                return self._phone()
            if self.path.split("?")[0] == "/api/phone/backfill":
                return self._phone_backfill()
            if self.path.split("?")[0] == "/api/phone/room":
                return self._phone_room()
            if not self._signed_in():
                return self._json(403, {"ok": False, "message": "Open the access key link first."})
            origin = self.headers.get("Origin") or ""
            if origin not in {f"http://{h}:{self._port()}" for h in self._names()}:
                return self._json(403, {"ok": False, "message": "Requests must come from the homenet page."})
            if not token or not hmac.compare_digest(self.headers.get(TOKEN_HEADER) or "", token):
                return self._json(403, {"ok": False, "message": "Missing or wrong token: reload the page."})
            path = self.path.split("?")[0]
            if not path.startswith("/api/action/") or monitor is None:
                return self._json(404, {"ok": False, "message": "No such action."})
            name = path[len("/api/action/"):]
            params, err = self._body(MAX_PLAN_BODY if name == "plan_upload" else MAX_BODY)
            if err:
                return self._json(err[0], {"ok": False, "message": err[1]})
            from homenet.monitor.engine import ActionError
            try:
                message = monitor.action(path[len("/api/action/"):], params)
            except ActionError as e:
                return self._json(400, {"ok": False, "message": str(e)})
            return self._json(200, {"ok": True, "message": message})

        def do_OPTIONS(self):  # noqa: N802 - no CORS: other origins get nothing
            self._send(403, b"Forbidden", "text/plain")

        def log_message(self, *args):
            pass

    return Handler


class ExclusiveServer(ThreadingHTTPServer):
    """Refuses a port another program already has, and stops others taking it over while the page runs.

    The standard server sets SO_REUSEADDR, which on Windows lets two programs bind the same port; the browser then
    gets whichever answers, so the page could silently be another program's (or another program could shadow it).
    SO_EXCLUSIVEADDRUSE makes the bind fail cleanly instead.
    """
    allow_reuse_address = False
    daemon_threads = True

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):  # Windows
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def make_server(get_board: Callable[[], dict], port: int, monitor=None, token: str | None = None,
                surveys: Path | None = None, lan=None, host: str | None = None) -> ThreadingHTTPServer:
    """Raises OSError when the port is already in use. A random token is made when none is given.

    lan: a remote.LanAccess to let phones on the network in (listens on every address); None = this PC only."""
    token = token or secrets.token_urlsafe(24)
    host = host or ("0.0.0.0" if lan is not None else "127.0.0.1")
    server = ExclusiveServer((host, port), make_handler(get_board, monitor, token, surveys, lan))
    server.lan = lan
    server.token = token
    return server
