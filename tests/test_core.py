import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from nix_apfs_compress.apfs import Skip, remove_private, scan
from nix_apfs_compress.engine import Policy, worth
from nix_apfs_compress.state import State
from nix_apfs_compress.store import Busy, Invalid, Item, Store, lock


class Core(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)

    def test_bad_paths(self):
        for s in (
            "../bad",
            "/etc/passwd",
            "/nix/store/../../bad",
            "/nix/store/" + "a" * 32 + "-../foo",
            "/tmp/" + "a" * 32 + "-foo",
        ):
            with self.assertRaises(Invalid):
                Item.row(1, s, "sha256:" + "a" * 64, 0)

    def test_tampered_hash(self):
        with self.assertRaises(Invalid):
            Item.row(1, "/nix/store/" + "0" * 32 + "-hello", "bogus", 123)

    def test_read_only_guard(self):
        fake = SimpleNamespace(root=Path("/"))
        with self.assertRaises(Invalid):
            Store.prepare(fake)

    def test_lock_contention(self):
        path = self.d / "lock"
        with lock(path):
            with self.assertRaises(Busy), lock(path):
                self.fail("contending lock was accepted")
        path.write_bytes(b"x")
        with self.assertRaises(Busy), lock(path, path_lock=True):
            self.fail("stale lock was accepted")

    def test_policy(self):
        self.assertTrue(worth(100, 90, 10))
        self.assertFalse(worth(100, 91, 10))
        self.assertFalse(worth(100, 100, 0))
        with self.assertRaises(ValueError):
            Policy(min_percent=101)

    def test_no_symlink_traversal(self):
        outside = self.d / "outside"
        outside.mkdir()
        (outside / "file").write_bytes(b"keep")
        tree = self.d / "tree"
        tree.mkdir()
        (tree / "link").symlink_to(outside)
        self.assertEqual(scan(tree).files, 0)
        remove_private(tree)
        self.assertEqual((outside / "file").read_bytes(), b"keep")

    def test_hardlinks(self):
        p = self.d / "a"
        p.write_bytes(b"123")
        os.link(p, self.d / "b")
        with self.assertRaises(Skip):
            scan(p)

    def test_new_and_replaced(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        state = State(db)
        name = "0" * 32 + "-sample"
        item = Item(1, name, "sha256:" + "a" * 64, 100)
        marker = self.d / "db"
        marker.touch()
        path = self.d / name
        path.touch()
        active = [item]
        store = SimpleNamespace(dir=self.d, db=marker, query=lambda *a: active if not a else [])
        state.discover(store)
        self.assertEqual(state.pending(), [item])
        from nix_apfs_compress.store import fingerprint

        state.record(item, fingerprint(path), "compressed")
        self.assertEqual(state.discover(store), 0)
        path.rename(self.d / "old")
        path.touch()
        self.assertEqual(state.discover(store, full=True), 1)
        self.assertEqual(state.pending(), [item])
        active.clear()
        state.discover(store, full=True)
        self.assertEqual(state.pending(), [])
