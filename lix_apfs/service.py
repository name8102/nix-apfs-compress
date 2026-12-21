"""New-only service policy shared by the system job and disposable launchd trials."""

from __future__ import annotations

import json
import os
import plistlib
import sqlite3
import sys
import time
import uuid
from contextlib import closing
from dataclasses import asdict
from pathlib import Path

from .engine import Policy, worker
from .permissions import check_nix, check_work, trusted_node
from .store import Invalid, Store, identity

LABEL = "local.lix-apfs"
BASE = Path("/Library/PrivilegedHelperTools") / LABEL
APP = BASE / "lix-apfs.pyz"
STATUS = BASE / "status.json"
PLIST = Path("/Library/LaunchDaemons") / (LABEL + ".plist")
PYTHON = Path("/Library/Developer/CommandLineTools/usr/bin/python3")
INTERVAL = 60
POLICY = Policy(min_file=16384, min_percent=10)


def definition(*, label=LABEL, app=APP, command=None, interval=INTERVAL):
    return plistlib.dumps(
        {
            "Label": label,
            "ProgramArguments": [
                str(PYTHON),
                "-I",
                "-S",
                "-B",
                str(app),
                *(command or ["system-tick"]),
            ],
            "WorkingDirectory": "/",
            "ProcessType": "Background",
            "Nice": 10,
            "LowPriorityIO": True,
            "RunAtLoad": True,
            "StartInterval": interval,
            "ExitTimeOut": 90,
            "Umask": 0o077,
            "EnvironmentVariables": {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"},
        }
    )


def atomic_json(target, data, mode=0o600):
    tmp = target.with_name("." + target.name + "-" + uuid.uuid4().hex)
    with tmp.open("x") as f:
        json.dump(data, f, sort_keys=True)
        f.write("\n")
        f.flush()
        os.fchmod(f.fileno(), mode)
        os.fsync(f.fileno())
    os.replace(tmp, target)


class ManagedStore(Store):
    """An installation has one frozen enrollment. Never auto-reset it."""

    def bind(self, state, *, initialize=False):
        self.state = state
        marker = self.work / "enrollment.json"
        key = identity(self.db)
        if initialize:
            if (
                marker.exists()
                or state.get("baseline")
                or state.get("txn")
                or state.get("cursor") is not None
            ):
                raise Invalid("Already enrolled or non-empty state")
            with closing(sqlite3.connect(self.db.as_uri() + "?mode=ro", uri=True)) as db:
                db.execute("BEGIN")
                high = db.execute("SELECT coalesce(max(id),0) FROM ValidPaths").fetchone()[0]
                seq = db.execute(
                    "SELECT seq FROM sqlite_sequence WHERE name='ValidPaths'"
                ).fetchone()
                high = max(high, seq[0] if seq else 0)
                with state.db:
                    state.db.execute(
                        "CREATE TABLE excluded(path TEXT PRIMARY KEY) WITHOUT ROWID"
                    )
                    state.db.executemany(
                        "INSERT INTO excluded VALUES(?)",
                        db.execute("SELECT path FROM ValidPaths"),
                    )
            n = state.db.execute("SELECT count(*) FROM excluded").fetchone()[0]
            record = {
                "database": key,
                "after": high,
                "excluded": n,
                "created": int(time.time()),
                "instance": uuid.uuid4().hex,
            }
            state.put("baseline", record)
            atomic_json(marker, record)
        record = json.loads(marker.read_text())
        if (
            record != state.get("baseline")
            or record["database"] != key
            or type(record["after"]) is not int
        ):
            raise Invalid("Enrollment mismatch. Stop and review state")
        if (
            state.db.execute("SELECT count(*) FROM excluded").fetchone()[0]
            != record["excluded"]
        ):
            raise Invalid("Incomplete enrollment snapshot")
        self.baseline = record
        state.configure(self, True, asdict(POLICY))
        return record

    def excluded(self, item):
        return (
            item.id <= self.baseline["after"]
            or self.state.db.execute(
                "SELECT 1 FROM excluded WHERE path=?", ("/nix/store/" + item.name,)
            ).fetchone()
            is not None
        )

    def authorize(self, item):
        if self.excluded(item) or identity(self.db) != self.baseline["database"]:
            raise Invalid("This registration is outside the enrolled set")


class SystemStore(ManagedStore):
    system = True

    def __init__(self):
        if os.geteuid() != 0 or sys.platform != "darwin":
            raise Invalid("Requires a macOS system daemon")
        super().__init__(Path("/"))

    def prepare(self):
        check_nix(self)
        check_work(self)


def service_pass(store, *, initialize=False, limit=16):
    with worker(store, POLICY) as w:
        start = time.monotonic()
        record = store.bind(w.state, initialize=initialize)
        report = {
            "baseline_id": record["after"],
            "protected": record["excluded"],
            "enrolled_at": record["created"],
            "interval": INTERVAL,
        }
        events = []
        if not initialize:
            full = time.time() - (w.state.get("last_full") or 0) >= 900
            for event in w.cycle(full=full, watch=True, limit=limit):
                events.append(event)
                if time.monotonic() - start > 40:
                    break
            if full:
                w.state.put("last_full", time.time())
        if events:
            w.state.put("last_events", events)
        summary = w.state.summary()
        report.update(
            {
                "time": int(time.time()),
                "jobs": summary,
                "processed": len(events),
                "elapsed_ms": round((time.monotonic() - start) * 1000, 1),
                "status": "ready" if initialize else "ok",
            }
        )
        if any(e.get("status") == "error" for e in events):
            report["status"] = "error"
        return report


def require_installation():
    if (
        os.geteuid() != 0
        or sys.platform != "darwin"
        or Path(sys.argv[0]) != APP
        or not sys.flags.isolated
        or not sys.flags.no_site
    ):
        raise Invalid("System commands require the installed isolated runtime")
    for p in (BASE.parent, BASE, PLIST.parent):
        trusted_node(p)
    trusted_node(APP, regular=True)
    os.umask(0o077)


def system_tick():
    require_installation()
    try:
        result = service_pass(SystemStore())
    except Exception as exc:
        atomic_json(
            STATUS,
            {"time": int(time.time()), "status": "blocked", "error": type(exc).__name__},
            0o644,
        )
        raise
    atomic_json(STATUS, result, 0o644)
    return 0 if result["status"] == "ok" else 1
