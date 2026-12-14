"""perch: follow X accounts without an account. HTTP server + API + RSS."""
import argparse
import hmac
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
from urllib.parse import parse_qs, urlsplit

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
    # Feed readers can't be connected like a device, so their links carry the feed key.
    q = f"?key={key}" if key else ""
    outlines = "".join(
        f'<outline type="rss" text="@{a["handle"]}" title="@{a["handle"]}" '
        f'xmlUrl="{html.escape(base)}/rss/{a["handle"]}.xml{q}" htmlUrl="https://x.com/{a["handle"]}"/>'
        for a in accounts)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<opml version="2.0"><head><title>perch</title></head>'
            f"<body>{outlines}</body></opml>\n")


# HTTP -------------------------------------------------------------------------

PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="dark light"><meta name="robots" content="noindex">
<title>{title} \u00b7 perch</title><link rel="icon" href="/favicon.svg">
<style>
:root{--bg:#0f0f0f;--panel:#161616;--line:#2c2c2c;--fg:#e9e9e9;--mute:#8a8a8a;--acc:#ff6c60}
@media (prefers-color-scheme:light){:root{--bg:#fafafa;--panel:#fff;--line:#dedede;--fg:#161616;--mute:#6b6b6b;--acc:#d9483e}}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:grid;place-items:center;background:var(--bg);color:var(--fg);
  font:15px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;padding:16px}
main{width:100%;max-width:360px}
.logo{display:flex;align-items:center;justify-content:center;gap:10px;font-weight:700;font-size:22px;margin-bottom:24px}
.logo img{width:34px;height:34px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:16px;padding:22px}
h1{font-size:18px;margin:0 0 8px}
p{margin:0 0 10px;color:var(--mute)}
label{display:block;font-weight:600;margin:14px 0 8px}
input{width:100%;font:inherit;color:inherit;background:var(--bg);border:1px solid var(--line);
  border-radius:10px;padding:11px 12px;outline:none}
input:focus{border-color:var(--acc)}
button,.button{display:block;width:100%;margin-top:14px;font:inherit;font-weight:600;color:#fff;background:var(--acc);border:0;
  border-radius:999px;padding:11px;cursor:pointer;text-align:center;text-decoration:none}
button:hover,.button:hover{filter:brightness(1.08)}
p b{color:var(--fg)}
code{font-size:13px}
</style></head>
<body><main>
<div class="logo"><img src="/favicon.svg" alt="">perch</div>
<div class="card">{body}</div>
</main></body></html>
"""
CSP = ("default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; form-action 'self'; "
       "frame-ancestors 'none'; base-uri 'none'")

NOT_CONNECTED = """<h1>This device isn't connected</h1>
<p>perch doesn't use passwords. To connect this device, open perch on a device that's
already connected, go to <b>Devices</b>, and tap <b>Make a link</b>. Then open that link here,
or scan its code with this device's camera.</p>
<p>Setting perch up for the first time? The first link is in the server's log, or run
<code>perch link</code>.</p>"""
LINK_EXPIRED = """<h1>This link has expired</h1>
<p>Each link works once, for a short time. Make a new one on a device that's already
connected: <b>Devices</b>, then <b>Make a link</b>.</p>"""

DEVICE_COOKIE = "perch_device"
COOKIE_DAYS = 400            # the longest browsers allow; renewed while the device is in use
LINK_MINUTES = 15            # links made from the app
SETUP_LINK_HOURS = 24        # the first link, printed at startup


def device_name(ua):
    """A readable guess like "Firefox on Android" from a User-Agent."""
    ua = ua or ""
    browser = next((n for k, n in (("Edg/", "Edge"), ("OPR/", "Opera"), ("Firefox/", "Firefox"),
                                   ("Chrome/", "Chrome"), ("Safari/", "Safari")) if k in ua), "Browser")
    system = next((n for k, n in (("Android", "Android"), ("iPhone", "iPhone"), ("iPad", "iPad"),
                                  ("Windows", "Windows"), ("Mac OS X", "Mac"), ("CrOS", "ChromeOS"),
                                  ("Linux", "Linux")) if k in ua), "")
    return f"{browser} on {system}" if system else browser


class App:
    """Holds the store and poller. With auth on, only paired devices (and feed
    readers holding the feed key) get in. There are no passwords."""

    def __init__(self, store, poller, auth=True):
        self.store, self.poller, self.auth = store, poller, auth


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
            for k, v in {**getattr(self, "pending_headers", {}), **(extra or {})}.items():
                self.send_header(k, v)
            self.pending_headers = {}
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def _cookie(self, name):
            for part in (self.headers.get("Cookie") or "").split(";"):
                k, _, v = part.strip().partition("=")
                if k == name:
                    return v
            return None

        def _cookie_attrs(self):
            secure = "; Secure" if self._base().startswith("https:") else ""
            return f"Path=/; HttpOnly; SameSite=Lax{secure}"

        def _set_device_cookie(self, secret):
            return {"Set-Cookie": f"{DEVICE_COOKIE}={secret}; Max-Age={COOKIE_DAYS * 86400}; " + self._cookie_attrs()}

        def _authorized(self, path="", qs=None):
            """True if this request may go on; otherwise sends the refusal.
            Never sends WWW-Authenticate, so browsers never show a password prompt."""
            self.device = None
            if not app.auth:
                return True
            secret = self._cookie(DEVICE_COOKIE)
            dev = app.store.device(secret)
            if dev:
                self.device = dev
                if time.time() - dev["last_seen"] > 86400:
                    # Renew once a day so a device in use never expires.
                    app.store.touch_device(dev["id"])
                    self.pending_headers = self._set_device_cookie(secret)
                return True
            is_feed = path.endswith((".xml", ".opml")) or path in ("/opml", "/perch.opml")
            given = (qs or {}).get("key", [""])[0]
            if is_feed and given and hmac.compare_digest(given, app.store.feed_key()):
                return True
            if is_feed or path.startswith("/api/") or self.command not in ("GET", "HEAD"):
                self._send(401, {"error": "this device isn't connected"})
            else:
                self._page(401, "Not connected", NOT_CONNECTED)
            return False

        def _page(self, code, title, body, extra=None):
            page = PAGE.replace("{title}", html.escape(title)).replace("{body}", body)
            self._send(code, page, "text/html",
                       {"Cache-Control": "no-store", "Content-Security-Policy": CSP, **(extra or {})})

        def _redirect(self, to, extra=None):
            self._send(303, "", "text/plain", {"Location": to, "Cache-Control": "no-store", **(extra or {})})

        def _pair_get(self, token):
            if app.store.device(self._cookie(DEVICE_COOKIE)):
                return self._page(200, "Connected", '<h1>This device is already connected</h1>'
                                  '<a class="button" href="/">Open perch</a>')
            if not app.store.link_valid(token):
                return self._page(410, "Link expired", LINK_EXPIRED)
            # Connecting takes a tap (a POST), so link previews in chat apps can't use the link up.
            name = html.escape(device_name(self.headers.get("User-Agent")))
            self._page(200, "Connect", f'''<h1>Connect this device?</h1>
<p>It will stay connected until you remove it from the Devices page.</p>
<form method="post"><label for="name">Device name</label>
<input id="name" name="name" value="{name}" maxlength="80" autocomplete="off">
<button>Connect</button></form>''')

        def _pair_post(self, token):
            n = int(self.headers.get("Content-Length") or 0)
            form = parse_qs(self.rfile.read(min(n, 10000)).decode(errors="replace"))
            name = form.get("name", [""])[0].strip() or device_name(self.headers.get("User-Agent"))
            secret = app.store.pair(token, name)
            if not secret:
                return self._page(410, "Link expired", LINK_EXPIRED)
            log.info("connected a new device: %s", name)
            self._redirect("/", self._set_device_cookie(secret))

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
            m = re.fullmatch(r"/pair/([\w-]{1,64})", path)
            if m:
                return self._pair_get(m.group(1)) if app.auth else self._redirect("/")
            if path in ("/favicon.svg", "/healthz"):
                return self._static(path) if path != "/healthz" else self._send(200, {"ok": True})
            if not self._authorized(path, qs):
                return
            arg = lambda k, d=None: qs.get(k, [d])[0]  # noqa: E731

            if path == "/api/status":
                return self._send(200, {**app.poller.status(), "auth": app.auth})
            if path == "/api/devices" and app.auth:
                cur = self.device["id"] if self.device else None
                return self._send(200, {
                    "devices": [{**d, "current": d["id"] == cur} for d in app.store.devices()],
                    "feed_key": app.store.feed_key()})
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
                return self._send(200, opml(self._base(), app.store.accounts(), app.store.feed_key() if app.auth else None), "text/x-opml",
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
            m = re.fullmatch(r"/pair/([\w-]{1,64})", path)
            if m and app.auth:
                return self._pair_post(m.group(1))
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
            if path == "/api/devices/link" and app.auth:
                token, expires = app.store.create_link(LINK_MINUTES * 60)
                return self._send(200, {"url": f"{self._base()}/pair/{token}", "expires": expires})
            if path == "/api/feeds/reset" and app.auth:
                return self._send(200, {"feed_key": app.store.feed_key(reset=True)})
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
            path = urlsplit(self.path).path
            m = re.fullmatch(r"/api/devices/(\w{1,32})", path)
            if m and app.auth:
                if app.store.remove_device(m.group(1)):
                    return self._send(200, {"ok": True})
                return self._send(404, {"error": "no such device"})
            m = re.fullmatch(r"/api/accounts/(\w{1,15})", path)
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
    ap.add_argument("--auth", choices=["devices", "off"], default=env("AUTH", "devices"),
                    help="devices (default): only paired devices get in; off: anyone who can reach it")
    ap.add_argument("--url", default=env("URL", ""),
                    help="address people open perch at, used in pairing links (default http://BIND:PORT)")
    ap.add_argument("--log-level", default=env("LOG_LEVEL", "INFO"))
    sub = ap.add_subparsers(dest="cmd")
    add = sub.add_parser("add", help="follow accounts and exit")
    add.add_argument("handles", nargs="+")
    sub.add_parser("list", help="list followed accounts and exit")
    link = sub.add_parser("link", help="print a one-time link that connects a device, and exit")
    link.add_argument("--minutes", type=int, default=LINK_MINUTES, help=f"how long it works (default {LINK_MINUTES})")
    a = ap.parse_args(argv)

    logging.basicConfig(level=a.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    os.makedirs(a.data, exist_ok=True)
    store = Store(os.path.join(a.data, "perch.db"))

    if a.cmd == "add":
        for raw in a.handles:
            h = x.clean_handle(raw)
            print(f"{raw}: " + ("not a valid handle" if not h else "added" if store.add_account(h) else "already followed"))
        return 0
    base = (a.url or f"http://{a.bind}:{a.port}").rstrip("/")
    if a.cmd == "link":
        token, _ = store.create_link(a.minutes * 60)
        print(f"Open this on the device you want to connect (works once, for {a.minutes} minutes):")
        print(f"{base}/pair/{token}")
        return 0
    if a.cmd == "list":
        for acc in store.accounts():
            print(f"@{acc['handle']:<16} {acc['status']}")
        return 0

    poller = Poller(store, interval=a.interval * 60, max_rpm=a.max_rpm, workers=a.workers,
                    keep=a.keep, alert_cmd=a.alert_cmd or None)
    if os.environ.get("PERCH_PASSWORD"):
        log.warning("PERCH_PASSWORD is no longer used: perch connects devices with one-time links instead")
    app = App(store, poller, auth=a.auth == "devices")
    srv = ThreadingHTTPServer((a.bind, a.port), make_handler(app))
    srv.daemon_threads = True
    poller.start()
    log.info("perch %s on http://%s:%d (%d accounts, every %g min, max %g req/min)",
             __version__, a.bind, a.port, store.count_accounts(), a.interval, a.max_rpm)
    if app.auth and not store.count_devices():
        token, _ = store.create_link(SETUP_LINK_HOURS * 3600)
        log.info("No devices are connected yet. Open this link to connect your first one "
                 "(works once, for %d hours): %s/pair/%s", SETUP_LINK_HOURS, base, token)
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
