"""Background poller: checks every followed account about once per interval.

Requests start no closer together than 60/max_rpm seconds, and up to
`workers` run at once. When X refuses a request (429/403/503) everything
pauses: 1 hour, doubling on each repeat up to 6 hours, or longer if X asks.
"""
import logging
import random
import shlex
import subprocess
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor

from . import x

log = logging.getLogger("perch.poller")

BACKOFF_START, BACKOFF_MAX = 3600, 6 * 3600
NOT_FOUND_RETRY = 24 * 3600


class Poller:
    def __init__(self, store, interval=900, max_rpm=30, workers=4, keep=200,
                 stale_after=6 * 3600, alert_cmd=None, fetch=x.fetch):
        self.store, self.interval, self.max_rpm = store, interval, max_rpm
        self.keep, self.stale_after, self.alert_cmd = keep, stale_after, alert_cmd
        self.fetch = fetch
        self.pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="fetch")
        self.slots = threading.Semaphore(workers)
        self.wake = threading.Event()
        self.stop_flag = threading.Event()
        self.recent = deque()          # start times of requests in the last hour
        self.lock = threading.Lock()
        self.thread = None

    # control ----------------------------------------------------------------

    def start(self):
        self.thread = threading.Thread(target=self._run, name="poller", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_flag.set()
        self.wake.set()
        self.pool.shutdown(wait=False, cancel_futures=True)

    def refresh(self, handle=None):
        """Check one account (or all) as soon as the rate limit allows."""
        if handle:
            self.store.schedule(handle, 0)
        else:
            for a in self.store.accounts():
                self.store.schedule(a["handle"], 0)
        self.wake.set()

    def status(self):
        n = self.store.count_accounts()
        now = time.time()
        with self.lock:
            while self.recent and now - self.recent[0] > 3600:
                self.recent.popleft()
            last_hour = len(self.recent)
        return {
            "accounts": n,
            "posts": self.store.count_posts(),
            "interval": self.interval,
            "max_rpm": self.max_rpm,
            # With many accounts the rate cap, not the interval, sets the pace.
            "effective_interval": max(self.interval, n * 60 / self.max_rpm) if n else self.interval,
            "requests_last_hour": last_hour,
            "backoff_until": self.store.get_meta("backoff_until", 0),
            "failures": self.store.get_meta("failures", 0),
            "last_ok": self.store.get_meta("last_ok", 0),
        }

    # loop -------------------------------------------------------------------

    def _wait(self, seconds):
        self.wake.wait(max(0.0, seconds))
        self.wake.clear()

    def _run(self):
        last_start, last_stale = 0.0, 0.0
        gap = 60.0 / self.max_rpm
        while not self.stop_flag.is_set():
            now = time.time()
            if now - last_stale > 60:
                last_stale = now
                self._check_stale()
            backoff = self.store.get_meta("backoff_until", 0)
            if now < backoff:
                self._wait(min(backoff - now, 300))
                continue
            due = self.store.due(now, 1)
            if not due:
                nxt = self.store.next_due_time()
                self._wait(min(60, (nxt - now) if nxt else 60))
                continue
            if now - last_start < gap:
                self._wait(gap - (now - last_start))
                continue
            if not self.slots.acquire(timeout=5):
                continue
            handle = due[0]
            # Claim it now so the loop doesn't pick it again while it runs.
            jitter = random.uniform(0.9, 1.1)
            self.store.schedule(handle, now + max(self.interval, self.store.count_accounts() * gap) * jitter)
            last_start = now
            with self.lock:
                self.recent.append(now)
            self.pool.submit(self._check_and_release, handle)

    def _check_and_release(self, handle):
        try:
            self.check(handle)
        except Exception:
            log.exception("checking @%s failed", handle)
        finally:
            self.slots.release()

    def check(self, handle):
        try:
            page = self.fetch(handle)
        except x.Blocked as b:
            current = self.store.get_meta("backoff_until", 0)
            if time.time() < current:          # another request already tripped it
                self.store.schedule(handle, current)
                return
            failures = self.store.get_meta("failures", 0)
            wait = min(BACKOFF_START * 2 ** failures, BACKOFF_MAX)
            if b.retry_after and str(b.retry_after).isdigit():
                wait = max(wait, int(b.retry_after))
            until = time.time() + wait
            self.store.set_meta("failures", failures + 1)
            self.store.set_meta("backoff_until", until)
            self.store.schedule(handle, until)
            log.warning("HTTP %s on @%s; pausing all requests for %ds", b.status, handle, wait)
            return
        except x.NotFound:
            self.store.mark(handle, "not_found", "No account with this name (or it's suspended).")
            self.store.schedule(handle, time.time() + NOT_FOUND_RETRY)
            return
        except Exception as e:
            self.store.mark(handle, "error", str(e)[:300])
            log.warning("@%s: %s", handle, e)
            return

        self.store.set_meta("failures", 0)
        profile, posts = x.parse(page, handle)
        if posts:
            new = self.store.save_posts(handle, posts, self.keep)
            self.store.mark(handle, "ok", None, profile)
            self.store.set_meta("last_ok", time.time())
            log.info("@%s: %d posts, %d new", handle, len(posts), new)
        elif x.is_protected(page):
            self.store.mark(handle, "protected", "Protected account: posts aren't visible logged out.", profile)
        else:
            self.store.mark(handle, "error", "No posts found on the page.", profile)
            log.warning("@%s: no posts parsed", handle)

    # alerts -----------------------------------------------------------------

    def _check_stale(self):
        if not self.alert_cmd:
            return
        last = self.store.get_meta("last_ok", 0)
        if not last or time.time() - last < self.stale_after or self.store.get_meta("alerted_for") == last:
            return
        hours = int((time.time() - last) // 3600)
        msg = f"perch: no account has been read for {hours}h. Failures in a row: {self.store.get_meta('failures', 0)}."
        try:
            subprocess.run(shlex.split(self.alert_cmd), input=msg, text=True, timeout=60)
            self.store.set_meta("alerted_for", last)
        except Exception as e:
            log.warning("alert command failed: %s", e)
