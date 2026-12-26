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
            patch("nix_apfs_compress.backfill.parallel_pass") as parallel,
            patch("nix_apfs_compress.cli.emit"),
        ):
            self.assertEqual(main(["backfill", "--limit", "7"]), 0)
            w = worker.return_value.__enter__.return_value
            parallel.assert_called_once_with(w, 7, path=None)

    def test_optimise_requires_completed_pass(self):
        with (
            patch("nix_apfs_compress.backfill.SystemStore"),
            patch("nix_apfs_compress.cli.worker") as ctx,
            patch("nix_apfs_compress.backfill.parallel_pass") as jobs,
            patch("nix_apfs_compress.cli.emit"),
            patch("sys.stderr"),
        ):
            w = ctx.return_value.__enter__.return_value
            w.state.summary.return_value = {}
            for flag in (["--limit", "1"], ["--path", "/nix/store/example"]):
                with self.assertRaises(SystemExit):
                    main(["backfill", "--optimise", *flag])
            for outcome, code in [("deferred", 75), ("error", 1)]:
                jobs.return_value = [{"status": outcome}]
                self.assertEqual(main(["backfill", "--optimise"]), code)
            jobs.return_value = [{"status": "compressed"}]
            w.state.summary.return_value = {"pending": {"paths": 1}}
            self.assertEqual(main(["backfill", "--optimise"]), 75)
            w.state.summary.return_value = {}
            self.assertEqual(main(["backfill"]), 0)
            w.store.optimise.assert_not_called()
            self.assertEqual(main(["backfill", "--optimise"]), 0)
            w.store.optimise.assert_called_once_with(w.lease)

    def test_only_immutable_store_tools_may_be_linked(self):
        import stat
        from unittest.mock import Mock

        from nix_apfs_compress.permissions import trusted_node

        tool = Mock()
        attrs = tool.lstat.return_value
        attrs.st_uid = 0
        attrs.st_mode = stat.S_IFREG | 0o555
        attrs.st_nlink = 2
        with patch("nix_apfs_compress.permissions.has_acl", return_value=False):
            trusted_node(tool, regular=True, store_tool=True)
            with self.assertRaises(Invalid):
                trusted_node(tool, regular=True)
            attrs.st_mode |= stat.S_IWUSR
            with self.assertRaises(Invalid):
                trusted_node(tool, regular=True, store_tool=True)

    def test_size_filter_does_not_hide_replacements(self):
        store = object.__new__(SystemStore)
        with patch.object(Store, "query", return_value=[]) as query:
            store.query()
            query.assert_called_once_with("1", ())
            store.lookup("example")
            query.assert_called_with("path=?", ("/nix/store/example",))

    def test_parallel_resume_and_verify(self):
        from nix_apfs_compress.backfill import parallel_pass
        from nix_apfs_compress.engine import worker
        from tests.support import lab

        with lab() as t, worker(t.store) as w:
            for i in range(15):
                t.sample(f"pkg-{i}", size=100000 + i * 6000)
            events = list(parallel_pass(w, 9))
            self.assertEqual(len(events), 9)
            events += list(parallel_pass(w))
            self.assertEqual(len({e["path"] for e in events}), 15)
            self.assertTrue(all(e["status"] == "compressed" for e in events), events)
            self.assertEqual(list(parallel_pass(w)), [])
            t.verify()

    def test_parallel_recovery(self):
        from nix_apfs_compress.backfill import parallel_pass
        from nix_apfs_compress.engine import Worker, worker
        from tests.support import lab

        def interrupt(phase):
            if phase == "swapped":
                raise InterruptedErrorForTest

        class InterruptedErrorForTest(Exception):
            pass

        with lab() as t, worker(t.store) as w:
            item = t.sample()
            slot = Worker(t.store, w.state, w.lease, hook=interrupt, slot=3)
            with self.assertRaises(InterruptedErrorForTest):
                slot.process(item)
            events = list(parallel_pass(w))
            self.assertEqual(events[0], {"recovered": "keep"})
            self.assertIsNone(w.state.get("txn-3"))
            t.verify()
