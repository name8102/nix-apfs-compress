import ctypes
import mmap
import os
import subprocess as sp
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from nix_apfs_compress import apfs
from nix_apfs_compress.engine import worker
from nix_apfs_compress.store import Busy, Store, identity, lock
from tests.support import lab


@unittest.skipUnless(sys.platform == "darwin", "macOS APFS and Lix required")
class Races(unittest.TestCase):
    def test_lock_contention(self):
        with lab() as t, worker(t.store) as w:
            a = t.sample()
            with self.assertRaises(Busy), worker(t.store):
                self.fail("second worker entered")
            with lock(t.store.var / "gc.lock"):
                self.assertEqual(list(w.cycle())[0]["status"], "deferred")
            with lock(t.store.dir / (a.name + ".lock")):
                self.assertEqual(list(w.cycle())[0]["status"], "deferred")
            self.assertEqual(list(w.cycle())[0]["status"], "compressed")
            t.verify()

    def test_install_while_cloned(self):
        with lab() as t:
            item = t.sample()

            def event(name):
                if name == "cloned":
                    t.sample("second")
                    self.assertEqual(t.add(t.tmp / "sample"), item)

            with worker(t.store, hook=event) as w:
                self.assertEqual(list(w.cycle())[0]["status"], "compressed")
                w.hook = None
                self.assertEqual(list(w.cycle())[0]["status"], "compressed")
            t.verify()

    def test_commit_gc_and_repair(self):
        for case in ("gc", "repair"):
            with self.subTest(case=case), lab() as t:
                item = t.sample()
                args = t.cache(item) if case == "repair" else ["--gc"]
                procs = []

                def event(name, args=args, procs=procs, item=item):
                    if name == "staged":
                        proc = sp.Popen(
                            t.command(*args), env=t.env, stdout=sp.DEVNULL, stderr=sp.DEVNULL
                        )
                        procs.append(proc)
                        time.sleep(0.35)
                        self.assertIsNone(proc.poll())
                        self.assertTrue(t.path(item).exists())

                try:
                    with worker(t.store, hook=event) as w:
                        self.assertEqual(list(w.cycle())[0]["status"], "compressed")
                    self.assertEqual(procs[0].wait(timeout=15), 0)
                    if case == "gc":
                        self.assertFalse(t.path(item).exists())
                    else:
                        self.assertEqual(t.store.lookup(item.name).id, item.id)
                        with worker(t.store) as w:
                            self.assertEqual(
                                list(w.cycle(full=True))[0]["status"], "compressed"
                            )
                    t.verify()
                finally:
                    for p in procs:
                        if p.poll() is None:
                            p.kill()
                            p.wait()

    def test_between_locks(self):
        for case in ("repair", "gc", "readd"):
            with self.subTest(case=case), lab() as t:
                item = t.sample()
                repair = t.cache(item)
                observed = []

                def event(name, case=case, repair=repair, observed=observed, item=item):
                    if name == "ready":
                        if case == "repair":
                            t.nix(*repair)
                        else:
                            t.nix("--gc")
                            if case == "readd":
                                t.add(t.tmp / "sample")
                        if case != "gc":
                            observed.append(identity(t.path(item)))

                with worker(t.store, hook=event) as w:
                    result = list(w.cycle())[0]
                    self.assertEqual(result["status"], "deferred", result)
                    self.assertIsNone(w.state.get("txn"))
                if observed:
                    self.assertEqual(identity(t.path(item)), observed[0])
                else:
                    self.assertFalse(t.path(item).exists())
                t.verify()

    def test_failure_before_swap(self):
        for reason in ("enospc", "corrupt"):
            with self.subTest(reason=reason), lab() as t, worker(t.store) as w:
                orig = apfs.ditto

                def fail(src, dst, work, lease, reason=reason, orig=orig):
                    if reason == "enospc":
                        dst.mkdir()
                        raise OSError(28, "synthetic ENOSPC")
                    # Keep the corrupted candidate compressible so it reaches verification.
                    f = src / "file"
                    s = f.stat()
                    f.chmod(0o644)
                    f.write_bytes(b"x" * s.st_size)
                    f.chmod(0o444)
                    orig(src, dst, work, lease)

                a = t.sample()
                old = identity(t.path(a))
                with patch.object(apfs, "ditto", fail):
                    result = list(w.cycle())[0]
                    self.assertEqual(result["status"], "error", result)
                self.assertEqual(identity(t.path(a)), old)
                self.assertIsNone(w.state.get("txn"))
                self.assertEqual(list(w.cycle())[0]["status"], "compressed")
                t.verify()

    def test_open_fd_and_mmap(self):
        with lab() as t, worker(t.store) as w:
            a = t.sample()
            path = t.path(a) / "file"
            expected = path.read_bytes()
            with path.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
                self.assertEqual(list(w.cycle())[0]["status"], "compressed")
                self.assertNotEqual(path.stat().st_ino, os.fstat(f.fileno()).st_ino)
                self.assertEqual(m[:], expected)
                self.assertEqual(f.read(), expected)
                self.assertEqual(path.read_bytes(), expected)
            t.verify()

    def test_running_executable_and_library(self):
        live = Store(Path("/"))
        candidates = live.query()

        def find(prefix, rel):
            for item in reversed(candidates):
                if item.name[33:].startswith(prefix):
                    src = live.dir / item.name / rel
                    if src.is_file():
                        return src.resolve()
            self.skipTest(f"{rel} not installed")

        bash = find("bash-", "bin/bash")
        zstd = find("zstd-", "lib/libzstd.dylib")
        with lab() as t, worker(t.store) as w:
            a, b = t.add(bash), t.add(zstd)
            exe, lib = t.path(a), t.path(b)
            loaded = ctypes.CDLL(str(lib))
            version = loaded.ZSTD_versionNumber()
            with sp.Popen(
                [exe, "--noprofile", "--norc", "-c", "echo ready; read -r x; echo $x"],
                stdin=sp.PIPE,
                stdout=sp.PIPE,
                stderr=sp.PIPE,
                env=t.env,
            ) as proc:
                try:
                    self.assertEqual(proc.stdout.readline(), b"ready\n")
                    results = list(w.cycle())
                    self.assertEqual(
                        [r["status"] for r in results], ["compressed"] * 2, results
                    )
                    self.assertEqual(loaded.ZSTD_versionNumber(), version)
                    out, err = proc.communicate(input=b"alive\n", timeout=10)
                    self.assertEqual(out, b"alive\n", err)
                finally:
                    if proc.poll() is None:
                        proc.kill()
            sp.run(["/usr/bin/codesign", "--verify", exe], check=True)
            sp.run([exe, "--noprofile", "--norc", "-c", "exit 0"], env=t.env, check=True)
            sp.run(
                [
                    sys.executable,
                    "-B",
                    "-c",
                    "import ctypes,sys; assert ctypes.CDLL(sys.argv[1]).ZSTD_versionNumber()==int(sys.argv[2])",
                    lib,
                    str(version),
                ],
                env=t.env,
                check=True,
            )
            t.verify()
