import ctypes
import os
import stat
import unittest
import zlib

from nix_apfs_compress.backfill import parallel_pass
from nix_apfs_compress.engine import Policy, worker
from nix_apfs_compress.store import Invalid
from tests.support import lab


class NativeBackfill(unittest.TestCase):
    def test_per_file_decision_and_policy_upgrade(self):
        with lab() as t:
            root = t.tmp / "mixed"
            root.mkdir()
            files = {
                "large": b"X" * 65536,
                "inline": b"a" * 8100,
                "tiny": b"Hello",
                "single-block": b"X" * 4096,
                "random": os.urandom(1024 * 1024),
                "inline-overflow": os.urandom(16383),
                "spill": os.urandom(5000) + bytes(9000),
            }
            for name, data in files.items():
                (root / name).write_bytes(data)
            (root / "inline").chmod(0o755)
            a = t.add(root)
            with worker(t.store, Policy(min_file=16384)) as w:
                w.state.configure(t.store, False, vars(w.policy))
                (first,) = w.cycle()
                self.assertEqual(first["compressed_files"], 1)
                self.assertLess(first["saved"] * 10, first["before"])
            with worker(t.store) as w:
                w.state.configure(t.store, False, vars(w.policy))
                (second,) = w.cycle(full=True)
                self.assertEqual((second["inline_files"], second["fork_files"]), (2, 1))
                self.assertFalse(list(w.cycle(full=True)))
                self.assertEqual(w.process(a)["status"], "skipped")
            for name, data in files.items():
                p = t.path(a) / name
                self.assertEqual(p.read_bytes(), data)
                self.assertEqual(
                    bool(p.stat().st_flags & stat.UF_COMPRESSED),
                    name in {"large", "inline", "tiny", "spill"},
                    name,
                )
            self.assertTrue(os.access(t.path(a) / "inline", os.X_OK))
            self.assertEqual((t.path(a) / "tiny").stat().st_blocks, 0)
            t.verify()

    def test_target_never_expands_to_other_jobs(self):
        with lab() as t, worker(t.store) as w:
            a, b = t.sample("a"), t.sample("b")
            for bad in [t.path(a) / "file", t.tmp / a.name, t.store.dir / "absent"]:
                with self.assertRaises(Invalid):
                    list(parallel_pass(w, path=bad))
            (result,) = parallel_pass(w, path=t.path(a))
            self.assertEqual(result["status"], "compressed")
            self.assertFalse((t.path(b) / "file").stat().st_flags & stat.UF_COMPRESSED)
            t.verify()

    def test_small_only_and_no_savings(self):
        with lab() as t, worker(t.store) as w:
            for n, result in [
                (1, True),
                (511, True),
                (512, False),
                (4096, False),
                (4097, True),
                (16383, True),
                (16384, True),
            ]:
                src = t.tmp / f"len{n}"
                src.write_bytes(b"a" * n)
                item = t.add(src)
                outcome = w.process(item)
                self.assertEqual(
                    outcome["status"], "compressed" if result else "skipped", outcome
                )
                path = t.path(item)
                self.assertEqual(path.read_bytes(), src.read_bytes())
                if result:
                    buf = ctypes.create_string_buffer(3802)
                    count = ctypes.CDLL(None).getxattr(
                        os.fsencode(path), b"com.apple.decmpfs", buf, len(buf), 0, 0x20
                    )  # XATTR_SHOWCOMPRESSION
                    self.assertGreaterEqual(count, 16)
                    kind = int.from_bytes(buf.raw[4:8], "little")
                    self.assertEqual(kind, 3 if n < 512 else 11 if n < 16384 else 12)
                    if kind == 3:
                        self.assertLessEqual(count, 128)
                        self.assertEqual(path.stat().st_blocks, 0)
                        self.assertEqual(zlib.decompress(buf.raw[16:count]), src.read_bytes())
            t.verify()
