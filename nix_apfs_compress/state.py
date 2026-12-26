"""Private job database. Lix's own sqlite database is never written."""

import json
import sqlite3
import time
from contextlib import closing, contextmanager
from threading import Lock

from .store import Invalid, Item, fingerprint


class State:
    def __init__(self, db):
        # Slots share one journal. Serialize complete transactions, not individual
        # statements: a commit must never include another slot's unfinished work.
        self.guard = Lock()
        self.db = db
        db.executescript("""
          PRAGMA journal_mode=WAL;
          PRAGMA synchronous=FULL;
          PRAGMA fullfsync=ON;
          CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS jobs(
              name TEXT PRIMARY KEY, id INTEGER NOT NULL, hash TEXT NOT NULL,
              size INTEGER NOT NULL, stamp TEXT NOT NULL, status TEXT NOT NULL,
              reason TEXT NOT NULL DEFAULT '', saved INTEGER NOT NULL DEFAULT 0);
          CREATE INDEX IF NOT EXISTS pending ON jobs(status,id);
          CREATE TABLE IF NOT EXISTS retries(
            name TEXT PRIMARY KEY, retry_at REAL NOT NULL, attempts INTEGER NOT NULL);
        """)

    def get(self, key):
        with self.guard:
            row = self.db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def put(self, key, value):
        with self.guard, self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO settings VALUES(?,?)", (key, json.dumps(value))
            )

    def configure(self, store, new_only, policy):
        key = fingerprint(store.db)[:3]
        baseline = self.get("baseline")
        if baseline is not None and baseline["database"] != key:
            raise Invalid("Database replaced. Review the new-only baseline before restarting")
        if new_only and baseline is None:
            if self.get("cursor") is not None or self.get("txn") is not None:
                raise Invalid("Set --new-only before this store's first run")
            last = store.query("id=(SELECT max(id) FROM ValidPaths)")
            baseline = {"database": key, "after": last[0].id if last else 0}
            self.put("baseline", baseline)
        # Retry skipped files when the small-file placement policy changes.
        policy = {**policy, "codec": "zlib-6+lzfse-adaptive-v1"}
        if self.get("policy") != policy:
            with self.guard, self.db:
                self.db.execute("UPDATE jobs SET status='pending',saved=0,reason=''")
            self.put("policy", policy)
        return baseline

    def retry(self, item):
        with self.guard, self.db:
            row = self.db.execute(
                "SELECT attempts FROM retries WHERE name=?", (item.name,)
            ).fetchone()
            n = (row[0] if row else 0) + 1
            self.db.execute(
                "INSERT OR REPLACE INTO retries VALUES(?,?,?)",
                (item.name, time.time() + min(300, 2 ** min(n, 9)), n),
            )

    def discover(self, store, *, full=False):
        # The fast path uses the autoincrement ID. Repairs can retain that ID.
        key = fingerprint(store.db)[:3]
        full = full or self.get("database") != key
        cursor = self.get("cursor") or 0
        baseline = self.get("baseline")
        if baseline is not None and baseline["database"] != key:
            raise Invalid("Store database replaced during new-only monitoring")
        floor = baseline["after"] if baseline else 0
        items = (
            store.query()
            if full and not floor
            else store.query("id>?", (floor if full else max(cursor, floor),))
        )
        changed = 0
        with self.guard, self.db:
            if full:
                self.db.execute("CREATE TEMP TABLE IF NOT EXISTS live(name TEXT PRIMARY KEY)")
                self.db.execute("DELETE FROM live")
                self.db.executemany("INSERT INTO live VALUES(?)", ((i.name,) for i in items))
                self.db.execute("DELETE FROM jobs WHERE name NOT IN (SELECT name FROM live)")
                self.db.execute("DELETE FROM retries WHERE name NOT IN (SELECT name FROM live)")
            for item in items:
                try:
                    stamp = json.dumps(fingerprint(store.dir / item.name))
                except FileNotFoundError:
                    # The full pass will pick up any path which reappears.
                    continue
                updated = self.db.execute(
                    """
                  INSERT INTO jobs(name,id,hash,size,stamp,status) VALUES(?,?,?,?,?,'pending')
                  ON CONFLICT(name) DO UPDATE SET id=excluded.id,hash=excluded.hash,
                    size=excluded.size,stamp=excluded.stamp,status='pending',reason='',saved=0
                  WHERE jobs.stamp<>excluded.stamp OR jobs.id<>excluded.id OR jobs.hash<>excluded.hash
                  """,
                    (item.name, item.id, item.hash, item.size, stamp),
                ).rowcount
                if updated:
                    changed += 1
                    self.db.execute("DELETE FROM retries WHERE name=?", (item.name,))
            for k, v in (
                ("database", key),
                ("cursor", items[-1].id if items else (0 if full else cursor)),
            ):
                self.db.execute(
                    "INSERT OR REPLACE INTO settings VALUES(?,?)", (k, json.dumps(v))
                )
        return changed

    def pending(self, *, watch=False, limit=None):
        return [
            Item(*r)
            for r in self.db.execute(
                """SELECT j.id,j.name,j.hash,j.size FROM jobs j LEFT JOIN retries r USING(name)
                   WHERE j.status='pending' AND (NOT ? OR coalesce(r.retry_at,0)<=?)
                   ORDER BY coalesce(r.retry_at,0),j.id LIMIT ?""",
                (watch, time.time(), limit or -1),
            )
        ]

    def record(self, item, stamp, status, reason="", saved=0):
        with self.guard, self.db:
            self.db.execute("DELETE FROM retries WHERE name=?", (item.name,))
            self.db.execute(
                """UPDATE jobs SET stamp=?,status=?,reason=?,saved=?
                WHERE name=? AND id=?""",
                (json.dumps(stamp), status, reason, saved, item.name, item.id),
            )

    def summary(self):
        return {
            k: {"paths": n, "saved_bytes": v}
            for k, n, v in self.db.execute(
                "SELECT status,count(*),sum(saved) FROM jobs GROUP BY status"
            )
        }


@contextmanager
def state_file(work):
    with closing(sqlite3.connect(work / "state.sqlite", check_same_thread=False)) as db:
        yield State(db)
