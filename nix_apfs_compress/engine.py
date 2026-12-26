"""One transaction at a time. All slow encoding runs on a private APFS clone."""

from __future__ import annotations

import os
import re
import time
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass

from . import apfs
from .state import state_file
from .store import Busy, Invalid, Item, fingerprint, identity, lock


@dataclass(frozen=True)
class Policy:
    min_file: int = 1
    min_percent: int = 10

    def __post_init__(self):
        if self.min_file < 0 or not 0 <= self.min_percent <= 100:
            raise ValueError("Invalid compression thresholds")


DEFAULT_POLICY = Policy()


def matches(path, expected):
    try:
        return identity(path) == expected
    except FileNotFoundError:
        return False


class Worker:
    def __init__(self, store, state, lease, policy=DEFAULT_POLICY, hook=None, *, slot=None):
        self.store = store
        self.state = state
        self.lease = lease
        self.policy = policy
        self.hook = hook
        self.work = store.work
        self.txn_key = "txn"
        if slot is not None:
            self.work = self.work / f"slot-{slot}"
            self.work.mkdir(mode=0o700, exist_ok=True)
            self.txn_key = f"txn-{slot}"
        self.busy = apfs.directory_busy
        self.verify = apfs.verify_hash
        self.snapshot = self.work / "snapshot"
        self.candidate = self.work / "candidate"
        self.retired = self.work / "retired"
        self.lock_ms = []

    @contextmanager
    def locked(self, item):
        self.store.authorize(item)
        with self.store.locks(item):
            start = time.monotonic()
            try:
                yield
            finally:
                self.lock_ms.append(round((time.monotonic() - start) * 1000, 2))

    def mark(self, phase, txn):
        txn["phase"] = phase
        self.state.put(self.txn_key, txn)
        self.checkpoint(phase)

    def checkpoint(self, name):
        if self.hook:
            self.hook(name)

    def reap(self):
        # A directory opened during encoding can outlive the atomic exchange.
        # Once detached, keep it intact until the last observed directory user leaves.
        for p in self.work.glob("held-*"):
            if re.fullmatch("held-[0-9a-f]{32}", p.name) and not apfs.directory_busy(
                p, self.work
            ):
                apfs.remove_private(p)

    def cleanup(self):
        for p in (self.snapshot, self.candidate, self.work / "encoding"):
            apfs.remove_private(p)
        if self.busy(self.retired, self.work):
            apfs.move_new(self.retired, self.work / ("held-" + uuid.uuid4().hex))
        else:
            apfs.remove_private(self.retired)
        self.state.put(self.txn_key, None)

    def recover(self):
        txn = self.state.get(self.txn_key)
        if not txn:
            return "idle"
        item_data = txn["item"]
        item = Item.row(
            item_data["id"],
            "/nix/store/" + item_data["name"],
            item_data["hash"],
            item_data["size"],
        )
        if not re.fullmatch("[a-f0-9]{32}", txn["token"]):
            raise Invalid("Malformed transaction token")
        src = self.store.dir / item.name
        stage = self.store.dir / (".lix-apfs-" + txn["token"])
        phase = txn["phase"]
        if phase == "writing":
            self.cleanup()
            return "discard"
        if phase not in ("ready", "committed"):
            raise Invalid("Unknown journal phase")
        old, new = txn["old"], txn["new"]
        with self.locked(item):
            current = self.store.lookup(item.name)
            # GC and repair take precedence. Never resurrect or replace a different object.
            if current != item or not matches(src, new):
                action = "discard" if current == item and matches(src, old) else "superseded"
            elif apfs.nar(src, self.work, self.lease) == item.hash:
                action = "keep"
            else:
                if not os.path.lexists(stage) and matches(self.retired, old):
                    apfs.move_new(self.retired, stage)
                if not matches(stage, old):
                    raise Invalid("Bad live copy without a matching backup; refusing recovery")
                apfs.verify_hash(stage, item.hash, self.work, self.lease)
                apfs.exchange(src, stage)
                action = "rollback"
            if os.path.lexists(stage):
                if not (matches(stage, old) or matches(stage, new)):
                    raise Invalid("Refusing to remove an unrecognized stage")
                apfs.move_new(stage, self.retired)
        self.cleanup()
        return action

    def ensure_current(self, item, stamp):
        if (
            self.store.lookup(item.name) != item
            or fingerprint(self.store.dir / item.name) != stamp
        ):
            raise Busy("source replaced or collected")

    def compress(self, item, stamp):
        self.store.authorize(item)
        src = self.store.dir / item.name
        source = apfs.scan(
            src, source=True, min_file=self.policy.min_file, system=self.store.system
        )
        if not source.eligible:
            raise apfs.Skip("already compressed or too small")
        if self.busy(src, self.work):
            raise Busy("open directory in package")
        txn = {"item": asdict(item), "old": stamp[:3], "token": uuid.uuid4().hex}
        stage = self.store.dir / (".lix-apfs-" + txn["token"])
        self.mark("writing", txn)
        with self.locked(item):
            self.ensure_current(item, stamp)
            apfs.clone(src, self.candidate)
        self.checkpoint("cloned")
        apfs.require_space(self.work, source)
        inline, forked = apfs.encode(self.work, self.policy, self.lease)
        if not inline + forked:
            raise apfs.Skip("insufficient savings")
        after = apfs.restore_metadata(source, self.candidate, system=self.store.system)
        if after.compressed != source.compressed + inline + forked:
            raise Invalid("compressed file count changed unexpectedly")
        if after.allocated >= source.allocated:
            raise apfs.Skip("no net allocation savings")
        # The registered NAR is authoritative. Only read back a publishable copy.
        self.verify(self.candidate, item.hash, self.work, self.lease)
        txn["new"] = identity(self.candidate)
        self.mark("ready", txn)
        with self.locked(item):
            self.ensure_current(item, stamp)
            apfs.move_new(self.candidate, stage)
            self.checkpoint("staged")
            apfs.exchange(src, stage)
            self.checkpoint("swapped")
            if not (matches(src, txn["new"]) and matches(stage, txn["old"])):
                raise Invalid("Unexpected identity after atomic exchange")
            final = fingerprint(src)
            self.mark("committed", txn)
            apfs.move_new(stage, self.retired)
        self.checkpoint("retired")
        self.cleanup()
        saved = source.allocated - after.allocated
        self.state.record(item, final, "compressed", saved=saved)
        return {
            "status": "compressed",
            "before": source.allocated,
            "after": after.allocated,
            "saved": saved,
            "files": after.files,
            "compressed_files": inline + forked,
            "inline_files": inline,
            "fork_files": forked,
        }

    def process(self, item):
        self.lock_ms = []
        start = time.monotonic()
        try:
            if self.store.lookup(item.name) != item:
                raise Busy("registration changed")
            stamp = fingerprint(self.store.dir / item.name)
            result = self.compress(item, stamp)
        except apfs.Skip as exc:
            self.recover()
            self.state.record(item, stamp, "skipped", str(exc))
            result = {"status": "skipped", "reason": str(exc)}
        except (Busy, FileNotFoundError) as exc:
            self.recover()
            result = {"status": "deferred", "reason": str(exc)}
        except (Invalid, OSError) as exc:
            # A failed recovery must stop this worker. Never start over a live journal.
            self.recover()
            result = {"status": "error", "reason": str(exc)}
        return {
            "path": item.name,
            **result,
            "lock_ms": self.lock_ms,
            "elapsed_ms": round((time.monotonic() - start) * 1000, 2),
        }

    def cycle(self, *, full=False, limit=None, watch=False):
        action = self.recover()
        if action != "idle":
            yield {"recovered": action}
        self.reap()
        self.state.discover(self.store, full=full)
        for item in self.state.pending(watch=watch, limit=limit):
            result = self.process(item)
            if result["status"] in ("error", "deferred"):
                self.state.retry(item)
            yield result


@contextmanager
def worker(store, policy=DEFAULT_POLICY, hook=None):
    store.prepare()
    with lock(store.work / "worker.lock") as lease, state_file(store.work) as state:
        yield Worker(store, state, lease, policy, hook)
