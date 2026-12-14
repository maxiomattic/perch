"""SQLite storage for followed accounts and their posts."""
import json
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    handle      TEXT PRIMARY KEY COLLATE NOCASE,
    added       REAL NOT NULL,
    profile     TEXT,              -- JSON
    status      TEXT NOT NULL DEFAULT 'pending',   -- pending | ok | protected | not_found | error
    error       TEXT,
    checked     REAL NOT NULL DEFAULT 0,
    next_check  REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS posts (
    id      TEXT PRIMARY KEY,
    handle  TEXT NOT NULL COLLATE NOCASE,
    ts      INTEGER NOT NULL,
    data    TEXT NOT NULL,         -- JSON
    seen    REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS posts_ts ON posts (ts DESC);
CREATE INDEX IF NOT EXISTS posts_handle_ts ON posts (handle, ts DESC);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
"""


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        with self.lock:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.executescript(SCHEMA)

    def _q(self, sql, args=()):
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    # accounts -------------------------------------------------------------

    def add_account(self, handle):
        """True if newly added."""
        with self.lock:
            cur = self.db.execute(
                "INSERT OR IGNORE INTO accounts (handle, added, next_check) VALUES (?, ?, 0)",
                (handle, time.time()))
            return cur.rowcount == 1

    def remove_account(self, handle):
        with self.lock:
            self.db.execute("DELETE FROM posts WHERE handle = ?", (handle,))
            return self.db.execute("DELETE FROM accounts WHERE handle = ?", (handle,)).rowcount == 1

    def accounts(self):
        return [self._account(r) for r in self._q("SELECT * FROM accounts ORDER BY handle COLLATE NOCASE")]

    def account(self, handle):
        rows = self._q("SELECT * FROM accounts WHERE handle = ?", (handle,))
        return self._account(rows[0]) if rows else None

    @staticmethod
    def _account(r):
        d = dict(r)
        d["profile"] = json.loads(d["profile"]) if d["profile"] else None
        return d

    def due(self, now, limit=1):
        return [r["handle"] for r in self._q(
            "SELECT handle FROM accounts WHERE next_check <= ? ORDER BY next_check LIMIT ?", (now, limit))]

    def next_due_time(self):
        rows = self._q("SELECT MIN(next_check) AS t FROM accounts")
        return rows[0]["t"] if rows and rows[0]["t"] is not None else None

    def schedule(self, handle, next_check):
        with self.lock:
            self.db.execute("UPDATE accounts SET next_check = ? WHERE handle = ?", (next_check, handle))

    def mark(self, handle, status, error=None, profile=None):
        with self.lock:
            if profile:
                self.db.execute("UPDATE accounts SET status=?, error=?, checked=?, profile=? WHERE handle=?",
                                (status, error, time.time(), json.dumps(profile), handle))
            else:
                self.db.execute("UPDATE accounts SET status=?, error=?, checked=? WHERE handle=?",
                                (status, error, time.time(), handle))

    def count_accounts(self):
        return self._q("SELECT COUNT(*) AS n FROM accounts")[0]["n"]

    # posts ----------------------------------------------------------------

    def save_posts(self, handle, posts, keep):
        """Insert or refresh posts; returns how many were new. Keeps the newest `keep` per account."""
        now, new = time.time(), 0
        with self.lock:
            self.db.execute("BEGIN")
            try:
                for p in posts:
                    pid = p.get("id") or f"{handle}:{p['ts']}"
                    data = json.dumps(p)
                    cur = self.db.execute(
                        "UPDATE posts SET data = ? WHERE id = ?", (data, pid))
                    if cur.rowcount == 0 and p.get("id"):
                        # Replace a copy saved before its id was known.
                        self.db.execute("DELETE FROM posts WHERE id = ?", (f"{handle}:{p['ts']}",))
                    if cur.rowcount == 0:
                        self.db.execute("INSERT INTO posts (id, handle, ts, data, seen) VALUES (?, ?, ?, ?, ?)",
                                        (pid, handle, p["ts"], data, now))
                        new += 1
                self.db.execute(
                    "DELETE FROM posts WHERE handle = ? AND id NOT IN "
                    "(SELECT id FROM posts WHERE handle = ? ORDER BY ts DESC LIMIT ?)", (handle, handle, keep))
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise
        return new

    def posts(self, handle=None, before=None, limit=50, replies=True):
        sql, args = "SELECT data FROM posts WHERE 1=1", []
        if handle:
            sql += " AND handle = ?"
            args.append(handle)
        if before:
            sql += " AND ts < ?"
            args.append(int(before))
        if not replies:
            # Keep self-replies (threads); drop replies to other people.
            sql += (" AND (COALESCE(json_extract(data, '$.reply_to'), '') = ''"
                    " OR lower(json_extract(data, '$.reply_to')) = lower(handle))")
        sql += " ORDER BY ts DESC LIMIT ?"
        args.append(limit)
        return [json.loads(r["data"]) for r in self._q(sql, args)]

    def newest_ts(self):
        rows = self._q("SELECT MAX(ts) AS t FROM posts")
        return rows[0]["t"] or 0

    def count_posts(self):
        return self._q("SELECT COUNT(*) AS n FROM posts")[0]["n"]

    # meta -----------------------------------------------------------------

    def get_meta(self, k, default=None):
        rows = self._q("SELECT v FROM meta WHERE k = ?", (k,))
        return json.loads(rows[0]["v"]) if rows else default

    def set_meta(self, k, v):
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO meta (k, v) VALUES (?, ?)", (k, json.dumps(v)))
