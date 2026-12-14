import re
import http.client
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from urllib.parse import urlencode

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures  # noqa: E402
from perch import x  # noqa: E402
from perch.poller import Poller  # noqa: E402
from perch.server import App, make_handler  # noqa: E402
from perch.store import Store  # noqa: E402


class ParseTest(unittest.TestCase):
    def setUp(self):
        self.profile, self.posts = x.parse(fixtures.sample("alice"), "alice")
        self.by_id = {p["id"]: p for p in self.posts}

    def test_only_own_posts_newest_first(self):
        self.assertEqual([p["id"] for p in self.posts], ["101", "102", "103", "104", "105"])

    def test_long_post_uses_full_text_and_expands_links(self):
        self.assertEqual(self.by_id["102"]["text"], "the whole long post, see https://example.com/x")

    def test_media_link_removed_and_media_kept(self):
        p = self.by_id["103"]
        self.assertEqual(p["text"], "look")
        self.assertEqual(p["media"], [{"type": "photo", "url": "https://pbs.twimg.com/media/P1.jpg"}])

    def test_quote(self):
        p = self.by_id["104"]
        self.assertEqual(p["text"], "so true")
        self.assertEqual(p["quote"]["user"], "bob")
        self.assertEqual(p["quote"]["id"], "200")
        self.assertEqual(p["quote"]["text"], "quoted words")
        self.assertEqual(len(p["quote"]["media"]), 1)

    def test_reply_and_stats(self):
        p = self.by_id["105"]
        self.assertEqual(p["reply_to"], "carol")
        self.assertEqual(p["stats"], {"replies": 2, "reposts": 3, "quotes": 1, "likes": 10, "views": 4567})
        self.assertEqual(p["ts"], 1_700_000_040)

    def test_profile(self):
        self.assertEqual(self.profile["name"], "Alice")
        self.assertEqual(self.profile["followers"], 1234)
        self.assertTrue(self.profile["avatar"].endswith("alice_400x400.jpg"))

    def test_clean_handle(self):
        for raw in ["alice", "@alice", "x.com/alice", "https://twitter.com/alice/status/1", "https://x.com/alice?s=20"]:
            self.assertEqual(x.clean_handle(raw), "alice", raw)
        for raw in ["", "a b", "toolongforahandle_xx", "https://example.com/alice", "<script>"]:
            self.assertIsNone(x.clean_handle(raw), raw)

    def test_protected(self):
        self.assertTrue(x.is_protected(fixtures.page(protected_note=True)))
        self.assertFalse(x.is_protected(fixtures.sample()))


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.s = Store(os.path.join(self.dir.name, "t.db"))

    def tearDown(self):
        self.dir.cleanup()

    def test_accounts_case_insensitive(self):
        self.assertTrue(self.s.add_account("Alice"))
        self.assertFalse(self.s.add_account("alice"))
        self.assertEqual(self.s.account("ALICE")["handle"], "Alice")
        self.assertTrue(self.s.remove_account("alice"))
        self.assertEqual(self.s.accounts(), [])

    def test_save_dedupes_and_caps(self):
        self.s.add_account("alice")
        _, posts = x.parse(fixtures.sample(), "alice")
        self.assertEqual(self.s.save_posts("alice", posts, keep=3), 5)
        self.assertEqual(self.s.count_posts(), 3)
        self.assertEqual(self.s.save_posts("alice", posts[:3], keep=3), 0)
        self.assertEqual([p["id"] for p in self.s.posts()], ["101", "102", "103"])

    def test_id_replaces_idless_copy(self):
        self.s.add_account("alice")
        self.s.save_posts("alice", [{"id": "", "ts": 5, "text": "hi", "user": "alice"}], keep=10)
        self.s.save_posts("alice", [{"id": "77", "ts": 5, "text": "hi", "user": "alice"}], keep=10)
        self.assertEqual([p["id"] for p in self.s.posts()], ["77"])

    def test_paging_and_reply_filter(self):
        self.s.add_account("alice")
        _, posts = x.parse(fixtures.sample(), "alice")
        self.s.save_posts("alice", posts, keep=50)
        first = self.s.posts(limit=2)
        rest = self.s.posts(before=first[-1]["ts"], limit=10)
        self.assertEqual([p["id"] for p in first + rest], ["101", "102", "103", "104", "105"])
        self.assertNotIn("105", [p["id"] for p in self.s.posts(replies=False)])


class PollerTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.s = Store(os.path.join(self.dir.name, "t.db"))
        self.s.add_account("alice")

    def tearDown(self):
        self.dir.cleanup()

    def poller(self, fetch):
        return Poller(self.s, interval=60, max_rpm=600, workers=2, fetch=fetch)

    def test_ok(self):
        self.poller(lambda h: fixtures.sample(h)).check("alice")
        a = self.s.account("alice")
        self.assertEqual(a["status"], "ok")
        self.assertEqual(a["profile"]["name"], "Alice")
        self.assertEqual(self.s.count_posts(), 5)
        self.assertGreater(self.s.get_meta("last_ok"), 0)

    def test_blocked_backs_off_and_doubles(self):
        def blocked(h):
            raise x.Blocked(429)
        p = self.poller(blocked)
        p.check("alice")
        first = self.s.get_meta("backoff_until") - time.time()
        self.assertAlmostEqual(first, 3600, delta=5)
        self.s.set_meta("backoff_until", 0)
        p.check("alice")
        self.assertAlmostEqual(self.s.get_meta("backoff_until") - time.time(), 7200, delta=5)

    def test_not_found_and_protected(self):
        def missing(h):
            raise x.NotFound(h)
        self.poller(missing).check("alice")
        self.assertEqual(self.s.account("alice")["status"], "not_found")
        self.poller(lambda h: fixtures.page(protected_note=True)).check("alice")
        self.assertEqual(self.s.account("alice")["status"], "protected")

    def test_loop_respects_rate(self):
        for h in ["b1", "b2", "b3", "b4", "b5"]:
            self.s.add_account(h)
        calls = []

        def fetch(h):
            calls.append(time.time())
            return fixtures.sample(h)
        p = Poller(self.s, interval=3600, max_rpm=120, workers=2, fetch=fetch)   # 0.5 s apart
        p.start()
        time.sleep(2.6)
        p.stop()
        self.assertTrue(4 <= len(calls) <= 6, calls)
        gaps = [b - a for a, b in zip(calls, calls[1:])]
        self.assertTrue(all(g >= 0.45 for g in gaps), gaps)


class PlainTextTest(unittest.TestCase):
    def test_entities_decoded(self):
        self.assertEqual(x._plain("a &gt; b &lt; c &amp;amp; d"), "a > b < c &amp; d")


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        cls.store = Store(os.path.join(cls.dir.name, "t.db"))
        cls.poller = Poller(cls.store, fetch=lambda h: fixtures.sample(h))
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(App(cls.store, cls.poller, auth=True)))
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.dir.cleanup()

    @classmethod
    def session(cls):
        if not hasattr(cls, "_cookie"):
            token, _ = cls.store.create_link(60)
            c = http.client.HTTPConnection("127.0.0.1", cls.port, timeout=5)
            c.request("POST", f"/pair/{token}", body="name=Test", headers={"Content-Type": "application/x-www-form-urlencoded"})
            r = c.getresponse()
            r.read()
            cls._cookie = r.getheader("Set-Cookie").split(";")[0]
        return cls._cookie

    def req(self, method, path, body=None, auth=True, perch=True, form=None, raw=False):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        h = {}
        if auth:
            h["Cookie"] = self.session()
        if perch:
            h["X-Perch"] = "1"
        if body is not None:
            body = json.dumps(body)
            h["Content-Type"] = "application/json"
        if form is not None:
            body = urlencode(form)
            h["Content-Type"] = "application/x-www-form-urlencoded"
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        if raw:
            return r, r.read().decode()
        return r.status, r.read().decode(), r.getheader("Content-Type")

    def test_not_connected(self):
        # Unpaired browsers get a page explaining how to connect; API and feeds refuse.
        # No browser password prompt, ever.
        code, body, ctype = self.req("GET", "/", auth=False)
        self.assertEqual((code, ctype), (401, "text/html; charset=utf-8"))
        self.assertIn("isn't connected", body)
        self.assertNotIn("password", body.lower().replace("doesn't use passwords", ""))
        for path in ("/api/status", "/rss/all.xml", "/perch.opml", "/app.js"):
            r, _ = self.req("GET", path, auth=False, raw=True)
            self.assertIn(r.status, (401,), path)
            self.assertIsNone(r.getheader("WWW-Authenticate"), path)
        self.assertEqual(self.req("POST", "/api/refresh", auth=False)[0], 401)
        self.assertEqual(self.req("GET", "/favicon.svg", auth=False)[0], 200)

    def test_pairing(self):
        token, _ = self.store.create_link(60)
        # Opening the link (or a chat app previewing it) doesn't use it up.
        for _ in range(2):
            code, body, _ = self.req("GET", f"/pair/{token}", auth=False)
            self.assertEqual(code, 200)
            self.assertIn("Connect this device?", body)
        r, _ = self.req("POST", f"/pair/{token}", auth=False, raw=True, form={"name": "My phone"})
        self.assertEqual((r.status, r.getheader("Location")), (303, "/"))
        cookie = r.getheader("Set-Cookie")
        self.assertIn("HttpOnly", cookie)
        # Works once.
        self.assertEqual(self.req("POST", f"/pair/{token}", auth=False, form={"name": "x"})[0], 410)
        self.assertEqual(self.req("GET", f"/pair/{token}", auth=False)[0], 410)
        self.assertEqual(self.req("GET", "/pair/made-up", auth=False)[0], 410)
        # The new device is in and listed.
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request("GET", "/api/devices", headers={"Cookie": cookie.split(";")[0]})
        r = c.getresponse()
        devs = json.loads(r.read())["devices"]
        mine = [d for d in devs if d["current"]]
        self.assertEqual(mine[0]["name"], "My phone")
        self.assertNotIn("token_hash", mine[0])
        # Removing it locks it out.
        c.request("DELETE", f"/api/devices/{mine[0]['id']}", headers={"Cookie": cookie.split(";")[0], "X-Perch": "1"})
        self.assertEqual(c.getresponse().read() and 200, 200)
        c.request("GET", "/api/status", headers={"Cookie": cookie.split(";")[0]})
        self.assertEqual(c.getresponse().status, 401)

    def test_expired_link(self):
        token, _ = self.store.create_link(-1)
        self.assertEqual(self.req("POST", f"/pair/{token}", auth=False, form={"name": "x"})[0], 410)

    def test_make_link(self):
        code, body, _ = self.req("POST", "/api/devices/link")
        url = json.loads(body)["url"]
        self.assertRegex(url, r"^http://127\.0\.0\.1:\d+/pair/[\w-]+$")
        self.assertEqual(self.req("POST", "/api/devices/link", auth=False)[0], 401)

    def test_feed_key(self):
        self.store.add_account("keyfeed")
        _, body, _ = self.req("GET", "/perch.opml")
        key = re.search(r"key=([\w-]+)", body).group(1)
        self.assertEqual(self.req("GET", f"/rss/all.xml?key={key}", auth=False)[0], 200)
        self.assertEqual(self.req("GET", "/rss/all.xml?key=wrong", auth=False)[0], 401)
        self.assertEqual(self.req("GET", f"/?key={key}", auth=False)[0], 401)  # the key only opens feeds
        self.req("POST", "/api/feeds/reset")
        self.assertEqual(self.req("GET", f"/rss/all.xml?key={key}", auth=False)[0], 401)

    def test_bad_cookie(self):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request("GET", "/api/status", headers={"Cookie": "perch_device=forged"})
        self.assertEqual(c.getresponse().status, 401)

    def test_device_name(self):
        from perch.server import device_name
        self.assertEqual(device_name("Mozilla/5.0 (Linux; Android 14; Pixel 6) AppleWebKit/537.36 Chrome/131.0 Mobile Safari/537.36"), "Chrome on Android")
        self.assertEqual(device_name("Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0"), "Firefox on Linux")

    def test_mutations_need_header(self):
        self.assertEqual(self.req("POST", "/api/accounts", {"handles": "zed"}, perch=False)[0], 403)

    def test_follow_flow(self):
        code, body, _ = self.req("POST", "/api/accounts", {"handles": "@alice x.com/bob, bad-name!"})
        r = json.loads(body)
        self.assertEqual((code, r["added"], r["invalid"]), (200, ["alice", "bob"], ["bad-name!"]))
        self.poller.check("alice")
        posts = json.loads(self.req("GET", "/api/posts?handle=alice&limit=2")[1])
        self.assertEqual([p["id"] for p in posts], ["101", "102"])
        code, xml, ctype = self.req("GET", "/rss/alice.xml")
        self.assertEqual(code, 200)
        self.assertIn("application/rss+xml", ctype)
        self.assertIn("https://x.com/alice/status/101", xml)
        self.assertIn("rss/bob.xml", self.req("GET", "/perch.opml")[1])
        self.assertEqual(self.req("DELETE", "/api/accounts/bob")[0], 200)
        self.assertEqual(self.req("GET", "/rss/bob.xml")[0], 404)

    def test_static_and_traversal(self):
        code, body, ctype = self.req("GET", "/")
        self.assertEqual(code, 200)
        self.assertIn("<title>perch</title>", body)
        self.assertEqual(self.req("GET", "/app.js")[2].split(";")[0], "text/javascript")
        self.assertEqual(self.req("GET", "/../server.py")[0], 404)
        self.assertEqual(self.req("GET", "/%2e%2e/server.py")[0], 404)


if __name__ == "__main__":
    unittest.main()
