import unittest
from unittest.mock import patch

from nix_apfs_compress.backfill import SystemStore
from nix_apfs_compress.cli import main
from nix_apfs_compress.store import Invalid, Store


class Backfill(unittest.TestCase):
    def test_requires_admin(self):
        with patch("os.geteuid", return_value=501):
            with self.assertRaises(Invalid):
                SystemStore()

    def test_refuse_active_or_unknown_job(self):
        store = object.__new__(SystemStore)
        with (
            patch("nix_apfs_compress.backfill.check_nix"),
            patch("nix_apfs_compress.backfill.check_work") as work,
            patch("subprocess.run") as run,
        ):
            for code in (0, 1):
                run.return_value.returncode = code
                with self.assertRaises(Invalid):
                    store.prepare()
            work.assert_not_called()
            run.return_value.returncode = 113
            store.prepare()
            work.assert_called_once_with(store, create=True)

    def test_limit_and_full_pass(self):
        with (
            patch("nix_apfs_compress.backfill.SystemStore"),
            patch("nix_apfs_compress.cli.worker") as worker,
            patch("nix_apfs_compress.cli.emit"),
        ):
            self.assertEqual(main(["backfill", "--limit", "7"]), 0)
            w = worker.return_value.__enter__.return_value
            w.cycle.assert_called_once_with(full=True, limit=7, watch=False)

    def test_size_filter_does_not_hide_replacements(self):
        store = object.__new__(SystemStore)
        with patch.object(Store, "query", return_value=[]) as query:
            store.query()
            query.assert_called_once_with("narSize >= ?", (16384,))
            store.lookup("example")
            query.assert_called_with("path=?", ("/nix/store/example",))
