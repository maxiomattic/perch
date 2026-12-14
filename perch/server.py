"""perch: follow X accounts without an account. HTTP server + API + RSS."""
import argparse
import base64
import hmac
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


def opml(base, accounts):
    outlines = "".join(
        f'<outline type="rss" text="@{a["handle"]}" title="@{a["handle"]}" '
        f'xmlUrl="{html.escape(base)}/rss/{a["handle"]}.xml" htmlUrl="https://x.com/{a["handle"]}"/>'
        for a in accounts)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<opml version="2.0"><head><title>perch</title></head>'
            f"<body>{outlines}</body></opml>\n")


# HTTP -------------------------------------------------------------------------

class App:
    def __init__(self, store, poller, password=None, user="perch"):
        self.store, self.poller = store, poller
        self.auth = None
        if password:
            self.auth = base64.b64encode(f"{user}:{password}".encode()).decode()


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

        def _authorized(self):
            if not app.auth:
                return True
            got = self.headers.get("Authorization", "")
            if got.startswith("Basic ") and hmac.compare_digest(got[6:].strip(), app.auth):
                return True
            self._send(401, {"error": "password required"},
                       extra={"WWW-Authenticate": 'Basic realm="perch", charset="UTF-8"'})
            return False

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
            if not self._authorized():
                return
            url = urlsplit(self.path)
            path, qs = url.path, parse_qs(url.query)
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
                return self._send(200, opml(self._base(), app.store.accounts()), "text/x-opml",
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
            return self._authorized()

        def do_POST(self):
            if not self._mutation_ok():
                return
            path = urlsplit(self.path).path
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
    app = App(store, poller, password=os.environ.get("PERCH_PASSWORD"), user=env("USER", "perch"))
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
