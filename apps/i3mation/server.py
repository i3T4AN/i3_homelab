"""i3mation browser and private LAPI endpoints, behind the media proxy."""
import base64
import hashlib
import hmac
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import threading
import time

import launcher_auth
import telegram_bot
from store import Store

ROOT = Path(__file__).parent
FILES = {"workbench.js": ("workbench.js","text/javascript"), "": ("index.html", "text/html"), "app.js": ("app.js", "text/javascript"),
         "style.css": ("style.css", "text/css"), "mark.svg": ("mark.svg", "image/svg+xml")}
ORIGIN = "https://@@address.media@@"


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, payload, mime="application/json", cookie=None):
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime+"; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'self'; base-uri 'none'; object-src 'none'; form-action 'self'")
        if cookie:
            self.send_header("Set-Cookie", "i3mation="+cookie+"; Path=/i3mation/; HttpOnly; Secure; SameSite=Strict")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        key = self.path.split("?")[0][1:]
        if key not in FILES:
            return self.reply(404, {})
        name, mime = FILES[key]
        self.reply(200, (ROOT/"static"/name).read_bytes(), mime)

    def login(self, data):
        with self.server.guard:
            now = time.monotonic()
            attempts = self.server.attempts
            attempts[:] = [t for t in attempts if now-t < 60]
            if len(attempts) >= 10:
                return self.reply(429, {"error": "Try again in one minute"})
            cfg = self.server.cfg
            pin = str(data.get("code", ""))[:64].encode()
            digest = hashlib.pbkdf2_hmac("sha256", pin, base64.b64decode(cfg["pin_salt"]), 210000)
            if not hmac.compare_digest(digest.hex(), cfg["pin_hash"]):
                attempts.append(now)
                return self.reply(401, {"error": "Incorrect code"})
            session = secrets.token_urlsafe(32)
            self.server.sessions = {s: t for s, t in self.server.sessions.items() if t > now}
            self.server.sessions[session] = now + 43200
        self.reply(200, True, cookie=session)

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= 32768 or self.headers.get_content_type() != "application/json":
                return self.reply(400, {"error": "Send JSON under 32 KiB"})
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict) or not isinstance(data.get("op"), str):
                raise ValueError("Missing operation")
            if self.path == "/internal":
                if not hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer "+self.server.cfg["relay"]):
                    return self.reply(403, {})
                source = "LAPI"
            elif self.path == "/api":
                if self.headers.get("Origin") != ORIGIN or self.headers.get("Host") != ORIGIN.removeprefix("https://"):
                    return self.reply(403, {"error": "Use the lab address"})
                if data["op"] == "login":
                    return self.login(data)
                cookie = SimpleCookie(self.headers.get("Cookie", "")).get("i3mation")
                session = cookie.value if cookie else ""
                if data["op"] == "logout":
                    with self.server.guard:
                        self.server.sessions.pop(session, None)
                    return self.reply(200, True, cookie="; Max-Age=0")
                if not launcher_auth.verify(self.headers, "i3mation") and self.server.sessions.get(session, 0) <= time.monotonic():
                    return self.reply(401, {"error": "Unlock i3mation"})
                source = "browser"
            else:
                return self.reply(404, {})
            self.reply(200, self.server.store.request(data, source))
        except (ValueError, TypeError, RecursionError) as exc:
            self.reply(400, {"error": str(exc)[:180]})
        except Exception:
            self.reply(503, {"error": "i3mation unavailable"})


def make_server(address, cfg, store):
    server = ThreadingHTTPServer(address, Handler)
    server.cfg, server.store = cfg, store
    server.sessions, server.attempts, server.guard = {}, [], threading.Lock()
    return server


if __name__ == "__main__":
    app = make_server(("127.0.0.1", @@port.automation@@), json.loads(Path("/etc/i3mation/config.json").read_text()),
                      Store("/var/lib/i3mation/state.sqlite3"))
    threading.Thread(target=app.store.schedule, daemon=True).start()
    if telegram_bot.CONFIG.is_file() and telegram_bot.KEY.is_file():
        threading.Thread(target=telegram_bot.poll, args=(app.store,), daemon=True).start()
    app.serve_forever()
