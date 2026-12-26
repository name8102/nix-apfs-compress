import os
import stat
import subprocess
import unittest
from pathlib import Path
from unittest.mock import Mock

from nix_apfs_compress.engine import worker
from nix_apfs_compress.links import repack
from nix_apfs_compress.store import Invalid
from tests.support import lab


class Repack(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("NIX_APFS_TEST_PACKAGE"), "needs the patched optimiser")
    def test_relink_and_recover(self):
        with lab() as t:
            data = os.urandom(5000) + bytes(9000)
            paths = []
            for name in ("first", "second"):
                p = t.tmp / name
                p.mkdir()
                (p / "test").write_bytes(data)
                (p / "exec").write_bytes(data)
                (p / "exec").chmod(0o755)
                (p / "unc").write_bytes(os.urandom(12572))
                paths.append(t.path(t.add(p)))
            t.nix("--optimise")
            first, second = paths
            self.assertTrue((first / "test").samefile(second / "test"))
            with worker(t.store) as w, (first / "test").open("rb") as old:
                w.store.optimise = Mock(side_effect=RuntimeError("interruption"))
                with self.assertRaisesRegex(RuntimeError, "interruption"):
                    list(repack(w))
                self.assertTrue(w.state.get("relink"))
                self.assertFalse((first / "test").stat().st_flags & stat.UF_COMPRESSED)
                t.verify()
                cli = Path(os.environ["NIX_APFS_TEST_PACKAGE"]) / "bin/nix-store"
                w.store.optimise = lambda _: subprocess.run(
                    [cli, "--store", t.uri, "--optimise"],
                    env=t.env,
                    check=True,
                    capture_output=True,
                )
                result = list(repack(w))[-1]
                self.assertEqual(result["anchors"], 0)
                self.assertFalse(w.state.get("relink"))
                self.assertEqual(old.read(), data)
                self.assertNotEqual(
                    os.fstat(old.fileno()).st_ino, (first / "test").stat().st_ino
                )
            for name in ("test", "exec"):
                self.assertTrue((first / name).samefile(second / name))
                self.assertTrue((first / name).stat().st_flags & stat.UF_COMPRESSED)
                self.assertEqual((first / name).read_bytes(), data)
            self.assertFalse((first / "test").samefile(first / "exec"))
            self.assertTrue(os.access(first / "exec", os.X_OK))
            t.verify()

    def test_mismatched_anchor_never_published(self):
        with lab() as t, worker(t.store) as w:
            p = t.tmp / "input"
            p.write_bytes(b"A" * 12800)
            item = t.add(p)
            t.nix("--optimise")
            anchor = next((t.store.dir / ".links").iterdir())
            other = anchor.with_name("0" * 52)
            anchor.rename(other)
            with self.assertRaisesRegex(Invalid, "does not match"):
                list(repack(w))
            self.assertTrue(other.samefile(t.path(item)))
            self.assertFalse(w.state.get("relink"))
            other.rename(anchor)
            t.verify()
