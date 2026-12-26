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
from unittest.mock import patch

from nix_apfs_compress import apfs, cli


@unittest.skipUnless(sys.platform == "darwin" and os.geteuid() != 0, "unprivileged APFS")
class Compact(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir="/private/tmp")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "Library/Caches").mkdir(parents=True)
        self.tree = self.root / "cache"
        self.tree.mkdir(mode=0o700)

    def run_tool(self, *args, root=None, check=True):
        p = subprocess.run(
            [sys.executable, "-m", "nix_apfs_compress", "compact", root or self.tree, *args],
            capture_output=True,
            env=dict(os.environ, HOME=str(self.root)),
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

    def test_cargo_scope_cooling_and_build_lock(self):
        args = ("--profile", "cargo", "--min-days", "0", "--apply")
        self.run_tool(*args, check=False)
        self.put("CACHEDIR.TAG", b"Signature: 8a477f597d28d172789f06886806bc55\n")
        self.run_tool(*args, "--cache", check=False)
        digest = "0123456789abcdef"
        lib = f"libdemo-{digest}.rlib"
        new = f"debug/build/demo/{digest}/out/libdemo-{digest}.rmeta"
        inc = "debug/incremental/tool/s-x/"
        candidates = [new, "debug/deps/" + lib, inc + "query-cache.bin", inc + "unit.o"]
        excluded = [
            "other/deps/" + lib,
            "debug/deps/libdemo.rlib",
            "debug/build/demo/bad/out/" + lib,
            "debug/incremental/tool/s-x-working/unit.o",
            "debug/main",
            "debug/deps/mydata.bin",
            "debug/build/project/out/app.db",
        ]
        for name in candidates + excluded:
            (self.tree / name).parent.mkdir(parents=True, exist_ok=True)
            self.put(name, b"data" * 8192, 0o644)
        self.assertEqual(self.run_tool("--profile", "cargo")["cooling"], len(candidates))
        self.assertEqual(self.run_tool(*args)["busy"], 1)
        with (self.tree / "debug/.cargo-lock").open("wb") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            self.assertEqual(self.run_tool(*args)["busy"], 1)
        self.assertEqual(self.run_tool(*args)["profitable"], len(candidates))
        for name in candidates + excluded:
            path = self.tree / name
            self.assertEqual(
                bool(path.stat().st_flags & stat.UF_COMPRESSED), name in candidates
            )
            self.assertEqual(path.read_bytes(), b"data" * 8192)

    def test_cargo_default_cools_both_artifact_types_for_one_week(self):
        self.put("CACHEDIR.TAG", b"Signature: 8a477f597d28d172789f06886806bc55\n")
        for name in (
            "debug/deps/libdemo-0123456789abcdef.rlib",
            "debug/incremental/x/s-y/unit.o",
        ):
            (self.tree / name).parent.mkdir(parents=True, exist_ok=True)
            self.put(name, b"A" * 16384, 0o644)
        now = time.time()
        for age, options, expected in [(6, [], 0), (8, [], 2), (8, ["--min-days", "14"], 0)]:
            args = cli.parser().parse_args(
                ["compact", str(self.tree), "--profile", "cargo", *options]
            )
            with (
                patch.object(cli.time, "time", return_value=now + age * 86400),
                patch.object(cli, "emit") as emit,
            ):
                cli.compact(args)
            self.assertEqual(emit.call_args.kwargs["profitable"], expected)

    def test_index_reuse_and_invalidation(self):
        yes = self.put("good", b"A" * 65536)
        no = self.put("bad", os.urandom(65536))
        args = ("--indexed", "--min-days", "0")
        first = self.run_tool(*args)
        self.assertEqual((first["tested"], first["hits"]), (2, 0))
        again = self.run_tool(*args)
        self.assertEqual((again["tested"], again["hits"]), (0, 2))
        self.assertEqual(again["saved_bytes"], first["saved_bytes"])
        self.assertEqual(self.run_tool(*args, "--min-percent", "100")["profitable"], 0)
        applied = self.run_tool(*args, "--apply")
        self.assertEqual((applied["tested"], applied["hits"]), (1, 1))
        self.assertEqual(yes.read_bytes(), b"A" * 65536)
        self.assertEqual(self.run_tool(*args, "--apply")["tested"], 0)
        st = no.stat()
        no.chmod(0o644)
        no.write_bytes(b"B" * st.st_size)
        no.chmod(0o444)
        os.utime(no, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertEqual(self.run_tool(*args, "--apply")["profitable"], 1)
        self.assertEqual(no.read_bytes(), b"B" * st.st_size)

    def test_index_does_not_bypass_privacy_or_file_checks(self):
        a = self.put("a", b"Z" * 16384)
        self.run_tool("--indexed")
        apfs.clone(a, self.tree / "b")
        result = self.run_tool("--indexed", "--apply")
        self.assertEqual((result["hits"], result["shared"]), (0, 2))
        state = self.root / "Library/Caches/nix-apfs-compress"
        db = next(state.glob("*.sqlite3"))
        db.unlink()
        db.symlink_to(a)
        self.run_tool("--indexed", check=False)
        self.assertEqual(a.read_bytes(), b"Z" * 16384)

    def test_metadata_probe_checks_cached_positives_and_never_replaces(self):
        p = self.put("data", b"a" * 65536)
        initial = p.stat()
        estimate = self.run_tool("--indexed")
        self.assertFalse(estimate["metadata_checked"])
        self.assertEqual(estimate["probed"], 0)
        args = ("--probe-metadata", "--indexed")
        with p.open("rb") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            busy = self.run_tool(*args)
            self.assertEqual((busy["busy"], busy["saved_bytes"]), (1, 0))
        probe = self.run_tool(*args)
        self.assertEqual(probe["mode"], "probe")
        self.assertTrue(probe["metadata_checked"])
        self.assertEqual((probe["hits"], probe["tested"], probe["probed"]), (1, 0, 1))
        self.assertEqual(probe["saved_bytes"], estimate["saved_bytes"])
        self.assertEqual(p.stat().st_ctime_ns, initial.st_ctime_ns)
        self.assertEqual(list(self.tree.iterdir()), [p])
        self.run_tool(*args, "--apply", check=False)
        result = self.run_tool("--indexed", "--apply")
        self.assertEqual(result["profitable"], 1)
        self.assertEqual(result["probed"], 1)
        self.assertEqual(list(self.tree.iterdir()), [p])

    def test_probe_keeps_protected_sources_and_respects_readonly_parent(self):
        parent = self.tree / "inner"
        parent.mkdir()
        src = self.put("inner/file", b"abc" * 65536)
        protected = self.put("special", b"x" * 8192, 0o600)
        subprocess.run(["/usr/bin/xattr", "-w", "com.example.test", "v", protected], check=True)
        protected.chmod(0o444)
        parent.chmod(0o555)
        try:
            probe = self.run_tool("--probe-metadata")
            self.assertEqual(probe["readonly_parent"], 1)
            self.assertEqual(probe["source_metadata"], 1)
            self.assertEqual(probe["probed"], 0)
            probe = self.run_tool("--probe-metadata", "--unlock-parents")
            self.assertEqual(probe["profitable"], 1)
            self.assertEqual(probe["probed"], 1)
            self.assertEqual(parent.stat().st_mode & 0o777, 0o555)
            self.assertFalse(src.stat().st_flags & stat.UF_COMPRESSED)
            self.assertFalse(list(self.tree.rglob(".apfs-compact-*")))
        finally:
            parent.chmod(0o755)
