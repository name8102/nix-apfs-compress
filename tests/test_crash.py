"""Kill an actual worker at each transition. No crash controls in the production CLI."""

import os
import signal
import subprocess as sp
import sys
import unittest

from nix_apfs_compress.engine import worker
from nix_apfs_compress.store import Store, identity
from tests.support import lab


def crash(t, point):
    proc = sp.run(
        [sys.executable, "-B", "-m", "tests.test_crash", str(t.root), point],
        env=t.env,
        timeout=30,
    )
    if proc.returncode != -signal.SIGKILL:
        raise AssertionError(f"worker did not reach checkpoint {point}: {proc.returncode}")


def kill_at(root, point):
    from pathlib import Path

    def kill(name):
        if name == point:
            os.kill(os.getpid(), signal.SIGKILL)

    with worker(Store(Path(root)), hook=kill) as w:
        list(w.cycle(full=True))


@unittest.skipUnless(sys.platform == "darwin", "macOS APFS and Nix required")
class Recovery(unittest.TestCase):
    def check(self, t, action):
        with worker(t.store) as w:
            self.assertEqual(w.recover(), action)
            self.assertEqual(w.recover(), "idle")
            self.assertFalse(any(t.store.dir.glob(".lix-apfs-*")))
            self.assertFalse(any(p.exists() for p in (w.snapshot, w.candidate, w.retired)))
        t.verify()

    def test_transitions(self):
        for point in (
            "writing",
            "cloned",
            "ready",
            "staged",
            "swapped",
            "committed",
            "retired",
        ):
            with self.subTest(point=point), lab() as t:
                item = t.sample()
                orig = identity(t.path(item))
                crash(t, point)
                keep = point in ("swapped", "committed", "retired")
                self.check(t, "keep" if keep else "discard")
                self.assertEqual(orig != identity(t.path(item)), keep)
                self.assertEqual(bool((t.path(item) / "file").stat().st_flags & 32), keep)

    def test_rollback(self):
        with lab() as t:
            item = t.sample()
            orig = identity(t.path(item))
            crash(t, "swapped")
            f = t.path(item) / "file"
            f.chmod(0o644)
            f.write_bytes(b"bad")
            f.chmod(0o444)
            self.check(t, "rollback")
            self.assertEqual(identity(t.path(item)), orig)

    def test_gc_and_repair_precede_recovery(self):
        for case in ("gc", "reinstalled", "repaired"):
            with self.subTest(case=case), lab() as t:
                item = t.sample()
                repair = t.cache(item)
                crash(t, "swapped")
                if case == "repaired":
                    t.nix(*repair)
                else:
                    t.nix("--gc")
                    if case == "reinstalled":
                        t.add(t.tmp / "sample")
                expected = identity(t.path(item)) if case != "gc" else None
                self.check(t, "superseded")
                if expected:
                    self.assertEqual(identity(t.path(item)), expected)
                else:
                    self.assertFalse(t.path(item).exists())


if __name__ == "__main__":
    kill_at(*sys.argv[1:])
