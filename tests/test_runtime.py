import os
import sys
import unittest

from nix_apfs_compress.engine import worker
from nix_apfs_compress.store import identity, lock
from tests.support import lab


@unittest.skipUnless(sys.platform == "darwin", "macOS APFS and Nix required")
class Runtime(unittest.TestCase):
    def test_budget_fairness(self):
        with lab() as t, worker(t.store) as w:
            a = t.sample()
            b = t.sample("second")
            with lock(t.store.dir / (a.name + ".lock")):
                self.assertEqual(list(w.cycle(limit=1, watch=True))[0]["status"], "deferred")
                event = list(w.cycle(limit=1, watch=True))[0]
                self.assertEqual(event["path"], b.name)
                self.assertEqual(event["status"], "compressed")
            self.assertEqual(list(w.cycle())[0]["status"], "compressed")
            t.verify()

    def test_already_compressed_or_small(self):
        with lab() as t, worker(t.store) as w:
            tiny = t.sample("tiny", 1024)
            big = t.sample("big")
            original = identity(t.path(tiny))
            out = list(w.cycle())
            self.assertEqual([o["status"] for o in out], ["skipped", "compressed"])
            self.assertEqual(identity(t.path(tiny)), original)
            after = identity(t.path(big))
            self.assertEqual(w.process(big)["status"], "skipped")
            self.assertEqual(identity(t.path(big)), after)
            t.verify()

    def test_random_data_not_replaced(self):
        with lab() as t, worker(t.store) as w:
            p = t.tmp / "random"
            p.write_bytes(os.urandom(262144))
            item = t.add(p)
            old = identity(t.path(item))
            out = list(w.cycle())[0]
            self.assertEqual(out["status"], "skipped", out)
            self.assertEqual(identity(t.path(item)), old)
            t.verify()

    def test_no_touch_external_symlink(self):
        with lab() as t, worker(t.store) as w:
            external = t.tmp / "outside"
            external.write_bytes(b"keep")
            before = external.stat()
            p = t.tmp / "links"
            p.mkdir()
            (p / "link").symlink_to(external)
            (p / "dangling").symlink_to("../nowhere")
            (p / "file").write_bytes(b"compress" * 120000)
            t.add(p)
            result = list(w.cycle())[0]
            self.assertEqual(result["status"], "compressed", result)
            self.assertEqual(external.stat().st_mtime_ns, before.st_mtime_ns)
            self.assertEqual(external.read_bytes(), b"keep")
            t.verify()

    def test_open_directory_is_deferred(self):
        with lab() as t, worker(t.store) as w:
            a = t.sample()
            d = t.path(a) / "sub"
            fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
            try:
                event = list(w.cycle())[0]
                self.assertEqual(event["status"], "deferred", event)
                self.assertEqual(os.readlink("link", dir_fd=fd), "../file")
            finally:
                os.close(fd)
            self.assertEqual(list(w.cycle())[0]["status"], "compressed")
            t.verify()

    def test_open_mid_transaction(self):
        with lab() as t, worker(t.store) as w:
            a = t.sample()
            src = t.path(a)
            fds = []

            def hold(point):
                if point == "ready":
                    fds.append(os.open(src, os.O_RDONLY | os.O_DIRECTORY))

            w.hook = hold
            try:
                event = list(w.cycle())[0]
                self.assertEqual(event["status"], "compressed", event)
                self.assertEqual(len(list(w.work.glob("held-*"))), 1)
                read_fd = os.open("file", os.O_RDONLY, dir_fd=fds[0])
                with os.fdopen(read_fd, "rb") as f:
                    self.assertEqual(f.read(), (src / "file").read_bytes())
            finally:
                for fd in fds:
                    os.close(fd)
            self.assertFalse(list(w.cycle()))
            self.assertFalse(list(w.work.glob("held-*")))
            t.verify()
