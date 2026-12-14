"""perch: follow X accounts without an account. HTTP server + API + RSS."""
import argparse
import hashlib
import hmac
import threading
import time
import html
import json
import logging
import mimetypes
import os
import re
import sys
from datetime import datetime, timezone
from email.utils import format_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

from . import __version__, x
from .poller import Poller
from .store import Store

WEB = Path(__file__).parent / "web"
log = logging.getLogger("perch")


# RSS / OPML -------------------------------------------------------------------

def _post_html(p):
    def media(items):
        out = ""
        for m in items or []:
            if m["type"] == "photo":
                out += f'<br/><img src="{html.escape(m["url"])}"/>'
            elif m.get("url"):
                out += f'<br/><a href="{html.escape(m["url"])}">[{m["type"]}]</a>'
        return out
    body = ""
    if p.get("reply_to"):
        body += f'<p>Replying to @{html.escape(p["reply_to"])}</p>'
    body += html.escape(p.get("text", "")).replace("\n", "<br/>") + media(p.get("media"))
    q = p.get("quote")
    if q:
        body += (f'<blockquote><b>{html.escape(q.get("name") or "")} @{html.escape(q["user"])}</b><br/>'
                 + html.escape(q.get("text", "")).replace("\n", "<br/>") + media(q.get("media")) + "</blockquote>")
    return body


def rss(title, link, posts):
    items = []
    for p in posts:
        url = f'https://x.com/{p["user"]}/status/{p["id"]}' if p.get("id") else f'https://x.com/{p["user"]}'
        when = format_datetime(datetime.fromtimestamp(p["ts"], timezone.utc))
        text = p.get("text") or "(media)"
        items.append(
            "<item>"
            f"<title>{html.escape(text[:100])}</title>"
            f"<author>@{html.escape(p['user'])}</author>"
            f"<link>{html.escape(url)}</link>"
            f'<guid isPermaLink="false">{html.escape(p.get("id") or str(p["ts"]))}</guid>'
            f"<pubDate>{when}</pubDate>"
            f"<description><![CDATA[{_post_html(p)}]]></description>"
            "</item>")
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0"><channel>'
            f"<title>{html.escape(title)}</title><link>{html.escape(link)}</link>"
            "<description>Posts read from the logged-out x.com profile page by perch</description>"
            + "".join(items) + "</channel></rss>\n")


def opml(base, accounts, key=None):
    # Feed readers can't sign in, so with a password the links carry the feed key.
    q = f"?key={key}" if key else ""
    outlines = "".join(
        f'<outline type="rss" text="@{a["handle"]}" title="@{a["handle"]}" '
        f'xmlUrl="{html.escape(base)}/rss/{a["handle"]}.xml{q}" htmlUrl="https://x.com/{a["handle"]}"/>'
        for a in accounts)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<opml version="2.0"><head><title>perch</title></head>'
            f"<body>{outlines}</body></opml>\n")


# HTTP -------------------------------------------------------------------------

LOGIN_PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="dark light"><meta name="robots" content="noindex">
<title>Sign in \u00b7 perch</title><link rel="icon" href="/favicon.svg">
<style>
:root{--bg:#0f0f0f;--panel:#161616;--line:#2c2c2c;--fg:#e9e9e9;--acc:#ff6c60;--bad:#e0574f}
@media (prefers-color-scheme:light){:root{--bg:#fafafa;--panel:#fff;--line:#dedede;--fg:#161616;--acc:#d9483e}}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:grid;place-items:center;background:var(--bg);color:var(--fg);
  font:15px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;padding:16px}
main{width:100%;max-width:340px}
.logo{display:flex;align-items:center;justify-content:center;gap:10px;font-weight:700;font-size:22px;margin-bottom:24px}
.logo img{width:34px;height:34px}
form{background:var(--panel);border:1px solid var(--line);border-radius:16px;padding:22px}
label{display:block;font-weight:600;margin-bottom:8px}
input[type=password]{width:100%;font:inherit;color:inherit;background:var(--bg);border:1px solid var(--line);
  border-radius:10px;padding:11px 12px;outline:none}
input[type=password]:focus{border-color:var(--acc)}
button{width:100%;margin-top:14px;font:inherit;font-weight:600;color:#fff;background:var(--acc);border:0;
  border-radius:999px;padding:11px;cursor:pointer}
button:hover{filter:brightness(1.08)}
.err{color:var(--bad);font-size:14px;margin-top:10px}
.hidden{position:absolute;left:-9999px}
</style></head>
<body><main>
<div class="logo"><img src="/favicon.svg" alt="">perch</div>
<form method="post" action="/login">
<input class="hidden" type="text" name="username" value="perch" autocomplete="username" tabindex="-1" aria-hidden="true">
<input type="hidden" name="next" value="{next}">
<label for="pw">Password</label>
<input id="pw" type="password" name="password" autocomplete="current-password" required autofocus>
<button>Sign in</button>
{error}
</form></main></body></html>
"""

SESSION_DAYS = 365
COOKIE = "perch_session"


def safe_next(n):
    """Only same-site paths, so the sign-in page can't bounce people elsewhere."""
    return n if isinstance(n, str) and re.fullmatch(r"/(?!/)[^\\\s]*", n) else "/"


class App:
    """Holds the store and poller. With a password, browsers sign in on a page
    and get a signed cookie; feed readers use a key in the feed URL instead."""

    def __init__(self, store, poller, password=None):
        self.store, self.poller = store, poller
        self.password = password or None
        self._attempts = {}
        self._lock = threading.Lock()

    def _sign(self, msg):
        return hmac.new(self.password.encode(), msg.encode(), hashlib.sha256).hexdigest()

    @property
    def feed_key(self):
        return self._sign("feed-key")[:32] if self.password else None

    def new_session(self):
        exp = str(int(time.time()) + SESSION_DAYS * 86400)
        return f"{exp}.{self._sign('session:' + exp)}"

    def valid_session(self, value):
        exp, _, sig = (value or "").partition(".")
        if not exp.isdigit() or int(exp) < time.time():
            return False
        return hmac.compare_digest(sig, self._sign("session:" + exp))

    def check_password(self, given):
        return hmac.compare_digest(given.encode(), self.password.encode())

    def allow_attempt(self, ip, limit=5, window=60):
        now = time.time()
        with self._lock:
            recent = [t for t in self._attempts.get(ip, []) if now - t < window]
            if len(self._attempts) > 10000:
                self._attempts.clear()
            self._attempts[ip] = recent + [now]
            return len(recent) < limit


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"perch/{__version__}"

        def log_message(self, fmt, *args):
            log.debug("%s " + fmt, self.address_string(), *args)

        # helpers
        def _send(self, code, body, ctype="application/json", extra=None):
            if isinstance(body, (dict, list)):
                body = json.dumps(body)
            data = body.encode() if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith(("text", "application/json", "application/rss", "text/x-opml")) else ""))
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def _cookie(self, name):
            for part in (self.headers.get("Cookie") or "").split(";"):
                k, _, v = part.strip().partition("=")
                if k == name:
                    return v
            return None

        def _authorized(self, path="", qs=None):
            """Sends the right refusal and returns False if not signed in.
            Never sends WWW-Authenticate: no browser password prompt, ever."""
            if not app.password or app.valid_session(self._cookie(COOKIE)):
                return True
            is_feed = path.endswith((".xml", ".opml")) or path in ("/opml", "/perch.opml")
            if is_feed and hmac.compare_digest((qs or {}).get("key", [""])[0], app.feed_key):
                return True
            if is_feed or path.startswith("/api/") or self.command not in ("GET", "HEAD"):
                self._send(401, {"error": "sign in required"})
            else:
                self._redirect("/login?next=" + quote(self.path, safe=""))
            return False

        def _redirect(self, to, extra=None):
            self._send(303, "", "text/plain", {"Location": to, "Cache-Control": "no-store", **(extra or {})})

        def _login_page(self, code=200, error="", nxt="/"):
            err = f'<div class="err">{html.escape(error)}</div>' if error else ""
            page = LOGIN_PAGE.replace("{next}", html.escape(nxt)).replace("{error}", err)
            self._send(code, page, "text/html", {
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; "
                                           "form-action 'self'; frame-ancestors 'none'; base-uri 'none'"})

        def _cookie_attrs(self):
            secure = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
            return f"Path=/; HttpOnly; SameSite=Lax{secure}"

        def _login(self):
            if not app.password:
                return self._redirect("/")
            n = int(self.headers.get("Content-Length") or 0)
            form = parse_qs(self.rfile.read(min(n, 10000)).decode(errors="replace"))
            nxt = safe_next(form.get("next", ["/"])[0])
            ip = self.headers.get("X-Forwarded-For", "").split(",")[0].strip() or self.client_address[0]
            if not app.allow_attempt(ip):
                return self._login_page(429, "Too many attempts. Wait a minute and try again.", nxt)
            if not app.check_password(form.get("password", [""])[0]):
                return self._login_page(401, "That password isn't right.", nxt)
            self._redirect(nxt, {"Set-Cookie": f"{COOKIE}={app.new_session()}; Max-Age={SESSION_DAYS * 86400}; "
                                               + self._cookie_attrs()})

        def _json_body(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n > 1_000_000:
                raise ValueError("body too large")
            return json.loads(self.rfile.read(n) or b"{}")

        def _base(self):
            proto = self.headers.get("X-Forwarded-Proto", "http")
            host = self.headers.get("X-Forwarded-Host") or self.headers.get("Host", "localhost")
            return f"{proto}://{host}"

        # verbs
        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            url = urlsplit(self.path)
            path, qs = url.path, parse_qs(url.query)
            if path == "/login":
                if not app.password:
                    return self._redirect("/")
                return self._login_page(nxt=safe_next(qs.get("next", ["/"])[0]))
            if path == "/logout":
                return self._redirect("/login" if app.password else "/",
                                      {"Set-Cookie": f"{COOKIE}=; Max-Age=0; " + self._cookie_attrs()})
            if path in ("/favicon.svg", "/healthz"):
                return self._static(path) if path != "/healthz" else self._send(200, {"ok": True})
            if not self._authorized(path, qs):
                return
            arg = lambda k, d=None: qs.get(k, [d])[0]  # noqa: E731

            if path == "/api/status":
                return self._send(200, app.poller.status())
            if path == "/api/accounts":
                return self._send(200, app.store.accounts())
            m = re.fullmatch(r"/api/accounts/(\w{1,15})", path)
            if m:
                a = app.store.account(m.group(1))
                return self._send(200, a) if a else self._send(404, {"error": "not followed"})
            if path == "/api/posts":
                try:
                    limit = max(1, min(200, int(arg("limit", 50))))
                    before = int(arg("before")) if arg("before") else None
                except ValueError:
                    return self._send(400, {"error": "bad number"})
                return self._send(200, app.store.posts(handle=arg("handle"), before=before, limit=limit,
                                                      replies=arg("replies", "1") != "0"))
            if path == "/rss/all.xml":
                return self._send(200, rss("perch: everyone", self._base(), app.store.posts(limit=200)),
                                  "application/rss+xml")
            m = re.fullmatch(r"/(?:rss/)?(\w{1,15})\.xml", path)
            if m and app.store.account(m.group(1)):
                h = app.store.account(m.group(1))["handle"]
                return self._send(200, rss(f"@{h}", f"https://x.com/{h}", app.store.posts(handle=h, limit=100)),
                                  "application/rss+xml")
            if path in ("/opml", "/perch.opml"):
                return self._send(200, opml(self._base(), app.store.accounts(), app.feed_key), "text/x-opml",
                                  {"Content-Disposition": 'attachment; filename="perch.opml"'})
            if path == "/healthz":
                return self._send(200, {"ok": True})
            return self._static(path)

        def _static(self, path):
            name = "index.html" if path in ("/", "") else path.lstrip("/")
            f = (WEB / name).resolve()
            if WEB.resolve() not in f.parents or not f.is_file():
                return self._send(404, {"error": "not found"})
            ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
            if f.suffix == ".js":
                ctype = "text/javascript"
            self._send(200, f.read_bytes(), ctype, {"Cache-Control": "no-cache"})

        def _mutation_ok(self):
            # A custom header can't be sent cross-site without a CORS preflight,
            # which we never answer, so this blocks CSRF from other sites.
            if self.headers.get("X-Perch") != "1":
                self._send(403, {"error": "missing X-Perch header"})
                return False
            return self._authorized(urlsplit(self.path).path)

        def do_POST(self):
            path = urlsplit(self.path).path
            if path == "/login":
                return self._login()
            if not self._mutation_ok():
                return
            if path == "/api/accounts":
                try:
                    body = self._json_body()
                except ValueError:
                    return self._send(400, {"error": "bad JSON"})
                raw = body.get("handles", "")
                parts = raw if isinstance(raw, list) else re.split(r"[\s,]+", str(raw))
                added, existing, invalid = [], [], []
                for part in parts:
                    if not part.strip():
                        continue
                    h = x.clean_handle(part)
                    if not h:
                        invalid.append(part)
                    elif app.store.add_account(h):
                        added.append(h)
                    else:
                        existing.append(h)
                if added:
                    app.poller.wake.set()
                return self._send(200, {"added": added, "existing": existing, "invalid": invalid})
            if path == "/api/refresh":
                app.poller.refresh()
                return self._send(200, {"ok": True})
            m = re.fullmatch(r"/api/accounts/(\w{1,15})/refresh", path)
            if m and app.store.account(m.group(1)):
                app.poller.refresh(app.store.account(m.group(1))["handle"])
                return self._send(200, {"ok": True})
            return self._send(404, {"error": "not found"})

        def do_DELETE(self):
            if not self._mutation_ok():
                return
            m = re.fullmatch(r"/api/accounts/(\w{1,15})", urlsplit(self.path).path)
            if m and app.store.remove_account(m.group(1)):
                return self._send(200, {"ok": True})
            return self._send(404, {"error": "not followed"})

    return Handler


# CLI --------------------------------------------------------------------------

def env(name, default):
    return os.environ.get("PERCH_" + name, default)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="perch", description="Follow X accounts without an account.")
    ap.add_argument("--bind", default=env("BIND", "127.0.0.1"), help="address to listen on (default 127.0.0.1)")
    ap.add_argument("--port", type=int, default=int(env("PORT", 8080)))
    ap.add_argument("--data", default=env("DATA", "./data"), help="folder for the database")
    ap.add_argument("--interval", type=float, default=float(env("INTERVAL_MINUTES", 15)),
                    help="minutes between checks of each account (default 15)")
    ap.add_argument("--max-rpm", type=float, default=float(env("MAX_RPM", 30)),
                    help="most requests per minute to x.com (default 30)")
    ap.add_argument("--workers", type=int, default=int(env("WORKERS", 4)), help="parallel requests (default 4)")
    ap.add_argument("--keep", type=int, default=int(env("KEEP", 200)), help="posts kept per account (default 200)")
    ap.add_argument("--alert-cmd", default=env("ALERT_CMD", ""),
                    help="command run (message on stdin) if nothing has been read for 6 hours")
    ap.add_argument("--log-level", default=env("LOG_LEVEL", "INFO"))
    sub = ap.add_subparsers(dest="cmd")
    add = sub.add_parser("add", help="follow accounts and exit")
    add.add_argument("handles", nargs="+")
    sub.add_parser("list", help="list followed accounts and exit")
    a = ap.parse_args(argv)

    logging.basicConfig(level=a.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    os.makedirs(a.data, exist_ok=True)
    store = Store(os.path.join(a.data, "perch.db"))

    if a.cmd == "add":
        for raw in a.handles:
            h = x.clean_handle(raw)
            print(f"{raw}: " + ("not a valid handle" if not h else "added" if store.add_account(h) else "already followed"))
        return 0
    if a.cmd == "list":
        for acc in store.accounts():
            print(f"@{acc['handle']:<16} {acc['status']}")
        return 0

    poller = Poller(store, interval=a.interval * 60, max_rpm=a.max_rpm, workers=a.workers,
                    keep=a.keep, alert_cmd=a.alert_cmd or None)
    app = App(store, poller, password=os.environ.get("PERCH_PASSWORD"))
    srv = ThreadingHTTPServer((a.bind, a.port), make_handler(app))
    srv.daemon_threads = True
    poller.start()
    log.info("perch %s on http://%s:%d (%d accounts, every %g min, max %g req/min)",
             __version__, a.bind, a.port, store.count_accounts(), a.interval, a.max_rpm)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        poller.stop()
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
