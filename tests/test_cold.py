import fcntl
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from nix_apfs_compress import apfs


@unittest.skipUnless(sys.platform == "darwin" and os.geteuid() != 0, "unprivileged APFS")
class Compact(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir="/private/tmp")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.tree = self.root / "cache"
        self.tree.mkdir(mode=0o700)

    def run_tool(self, *args, root=None, check=True):
        p = subprocess.run(
            [sys.executable, "-m", "nix_apfs_compress", "compact", root or self.tree, *args],
            capture_output=True,
            timeout=20,
        )
        if not check:
            self.assertNotEqual(p.returncode, 0)
            return
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def put(self, name, data, mode=0o444):
        path = self.tree / name
        path.write_bytes(data)
        path.chmod(mode)
        ns = time.time_ns() - 40 * 86400 * 10**9
        os.utime(path, ns=(ns, ns))
        return path

    def test_estimate_apply_metadata_idempotence(self):
        payload = os.urandom(5000) + bytes(9000)
        f = self.put("executable", payload, 0o555)
        st = f.stat()
        expected = self.run_tool()
        self.assertEqual(expected["mode"], "estimate")
        self.assertEqual(expected["saved_bytes"], 8192)
        self.assertEqual(f.stat().st_ino, st.st_ino)
        self.assertEqual(f.stat().st_ctime_ns, st.st_ctime_ns)
        self.assertEqual([f], list(self.tree.iterdir()))
        with f.open("rb") as old:
            applied = self.run_tool("--apply")
            self.assertEqual(applied["saved_bytes"], expected["saved_bytes"])
            self.assertEqual(old.read(), payload)
            self.assertEqual(f.read_bytes(), payload)
        out = f.stat()
        self.assertNotEqual(out.st_ino, st.st_ino)
        self.assertTrue(out.st_flags & stat.UF_COMPRESSED)
        for field in ("st_mode", "st_gid", "st_uid", "st_mtime_ns", "st_birthtime"):
            self.assertEqual(getattr(st, field), getattr(out, field))
        self.assertEqual(self.run_tool("--apply")["tested"], 0)

    def test_no_links_metadata_or_active_files_replaced(self):
        data = b"Z" * 65536
        src = self.put("hard", data)
        os.link(src, self.tree / "hard2")
        tag = self.put("tag", data, 0o644)
        subprocess.run(
            ["/usr/bin/xattr", "-w", "com.example.apfs-test", "retained", tag], check=True
        )
        tag.chmod(0o444)
        indirect = self.root / "outside"
        indirect.mkdir()
        self.put("moved", data).rename(indirect / "untouched")
        (self.tree / "symlink").symlink_to(indirect)
        app = self.tree / "demo.app"
        app.mkdir()
        self.put("app", data).rename(app / "protected")
        self.put("fresh", data).touch()
        self.put("small", b"x" * 4096)
        self.put("noise", os.urandom(65536))
        clone = self.put("clone", data)
        apfs.clone(clone, self.tree / "twin")
        busy = self.put("busy", data)
        initial = {f: f.stat().st_ino for f in self.root.rglob("*") if f.is_file()}
        with busy.open("rb") as fd:
            fcntl.flock(fd, fcntl.LOCK_EX)
            result = self.run_tool("--apply")
        self.assertEqual(result["profitable"], 0, result)
        self.assertEqual(result["busy"], 1)
        self.assertGreaterEqual(result["protected"], 1)
        self.assertGreaterEqual(result["shared"], 4)
        for f, ino in initial.items():
            self.assertEqual(f.stat().st_ino, ino)
        self.run_tool("--apply", root=self.tree / "symlink", check=False)
        self.assertEqual(
            subprocess.check_output(
                ["/usr/bin/xattr", "-p", "com.example.apfs-test", tag]
            ).strip(),
            b"retained",
        )

    def test_cache_opt_in_limit_and_protected_parents(self):
        a = self.put("a", b"x" * 16384, 0o644)
        b = self.put("b", b"x" * 16384, 0o644)
        self.assertEqual(self.run_tool("--apply")["tested"], 0)
        self.assertEqual(self.run_tool("--cache", "--apply", "--limit", "1")["profitable"], 1)
        self.assertEqual(sum(bool(p.stat().st_flags & stat.UF_COMPRESSED) for p in (a, b)), 1)
        self.assertTrue(all(stat.S_IMODE(p.stat().st_mode) == 0o644 for p in (a, b)))
        self.tree.chmod(0o555)
        try:
            self.assertEqual(self.run_tool("--cache", "--apply")["readonly_parent"], 1)
            self.assertEqual(self.tree.stat().st_mode & 0o777, 0o555)
        finally:
            self.tree.chmod(0o700)
        self.run_tool("--min-days", "-1", check=False)
        self.run_tool("--min-percent", "101", check=False)

    def test_readonly_subdirectory_requires_opt_in(self):
        sub = self.tree / "modules"
        sub.mkdir()
        f = self.put("old", b"immutable" * 5120)
        f = f.rename(sub / "module")
        sub.chmod(0o555)
        try:
            self.assertEqual(self.run_tool("--apply")["tested"], 0)
            self.assertEqual(self.run_tool("--apply", "--unlock-parents")["profitable"], 1)
            self.assertEqual(f.read_bytes(), b"immutable" * 5120)
            self.assertEqual(sub.stat().st_mode & 0o777, 0o555)
            self.assertEqual(f.stat().st_mode & 0o777, 0o444)
        finally:
            sub.chmod(0o700)
