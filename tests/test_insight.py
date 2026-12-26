import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nix_apfs_compress import cli, insight
from nix_apfs_compress.store import Invalid


@unittest.skipUnless(sys.platform == "darwin" and os.geteuid() != 0, "user APFS")
class Insight(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir="/private/tmp")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.cargo = self.home / ".cargo/registry/src"
        self.nix = self.home / ".cache/nix/tarball-cache"
        for directory in [self.cargo, self.nix]:
            directory.mkdir(parents=True)
        self.source = self.cargo / "sample"
        self.data = b"test" * 8192
        self.source.write_bytes(self.data)

    def profile(self, *params, opened=()):
        with (
            patch.object(Path, "home", return_value=self.home),
            patch.object(insight, "open_paths", return_value=opened),
            patch.object(cli, "emit") as emit,
        ):
            status = cli.main(
                ["compact", "--profile", "development", "--min-days", "0", *params]
            )
            return status, [c.kwargs for c in emit.call_args_list]

    def test_allocation_does_not_follow_or_double_count(self):
        os.link(self.source, self.nix / "same")
        (self.nix / "cycle").symlink_to(self.nix)
        (self.nix / "outside").symlink_to("/etc/passwd")
        rows = list(insight.analyze([self.cargo, self.nix]))
        total = rows[-1]["total"]
        self.assertEqual(total["files"], 1)
        self.assertEqual(total["logical_bytes"], len(self.data))
        self.assertEqual(total["hardlinked_bytes"], self.source.stat().st_blocks * 512)
        self.assertEqual(total["candidate_ceiling_bytes"], 0)
        self.assertEqual(total["duplicate_entries"], 1)
        with self.assertRaises(Invalid):
            list(insight.analyze([self.home, self.cargo]))
        with self.assertRaises(Invalid):
            list(insight.analyze([self.nix / "cycle"]))

    def test_only_allowlisted_cold_cache(self):
        (self.home / ".rustup").symlink_to(self.home / ".cargo")
        (self.home / ".cargo/toolchains").mkdir()
        db = self.nix.parent / "cache.sqlite"
        db.write_bytes(self.data)
        db.chmod(0o444)
        old = self.source.stat()
        status, rows = self.profile()
        self.assertEqual(status, 0)
        self.assertEqual(rows[-1]["summary"]["directories"], 2)
        self.assertEqual(rows[0]["tested"], 1)
        self.assertEqual(rows[1]["tested"], 0)
        self.assertEqual(self.source.stat().st_ino, old.st_ino)
        status, rows = self.profile("--apply", opened=[str(self.source)])
        self.assertEqual(status, 75)
        self.assertEqual(rows[0]["status"], "busy")
        self.assertEqual(self.source.stat().st_ino, old.st_ino)
        status, _ = self.profile("--apply")
        self.assertEqual(status, 0)
        self.assertTrue(self.source.stat().st_flags & stat.UF_COMPRESSED)
        self.assertFalse(db.stat().st_flags & stat.UF_COMPRESSED)
        self.assertEqual(self.source.read_bytes(), self.data)
        after = insight.inventory(self.cargo, set())
        self.assertEqual(after["compressed"], 1)
        self.assertEqual(after["candidate_ceiling_bytes"], 0)

    def test_limit_shared_across_roots(self):
        (self.nix / "readonly").write_bytes(self.data)
        (self.nix / "readonly").chmod(0o444)
        _, rows = self.profile("--limit", "1")
        self.assertEqual(rows[-1]["summary"]["directories"], 1)

    def test_activity_snapshot(self):
        with self.source.open("rb"):
            self.assertTrue(insight.is_open(self.cargo, insight.open_paths()))
        self.assertFalse(insight.is_open(self.cargo, [str(self.cargo) + "-other/data"]))

    def test_doctor_never_returns_raw_launchd_environment(self):
        with patch("subprocess.run") as run:
            run.return_value.returncode = 0
            run.return_value.stdout = "NIX_APFS_NAR => 1\nTOKEN => hidden\n"
            data = insight.doctor()
            self.assertTrue(data["flags"]["NIX_APFS_NAR"])
            self.assertFalse(data["flags"]["NIX_APFS_RELINK"])
            self.assertNotIn("hidden", str(data))
