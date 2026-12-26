import json
import select
import signal
import subprocess as sp
import sys
import time
import unittest
from pathlib import Path

from nix_apfs_compress.store import identity
from tests.support import lab


def command(*args):
    return [sys.executable, "-B", "-m", "nix_apfs_compress", *args]


def read_until(proc, key):
    until = time.monotonic() + 10
    while time.monotonic() < until:
        if select.select([proc.stdout], [], [], 1)[0]:
            line = proc.stdout.readline()
            if not line:
                raise AssertionError(proc.stderr.read())
            result = json.loads(line)
            if key in result:
                return result
    raise AssertionError(f"No CLI event containing {key}")


@unittest.skipUnless(sys.platform == "darwin", "macOS APFS and Lix required")
class CLI(unittest.TestCase):
    def test_watch_new_only_restart(self):
        with lab() as t:
            old = t.sample("old")
            before = identity(t.path(old))
            with sp.Popen(
                command(
                    "watch", "--new-only", "--root", t.root, "--poll", "1", "--reconcile", "2"
                ),
                stdout=sp.PIPE,
                stderr=sp.PIPE,
                bufsize=0,
                env=t.env,
            ) as proc:
                try:
                    self.assertEqual(read_until(proc, "only_after_id")["only_after_id"], old.id)
                    read_until(proc, "watching")
                    added = t.sample("new")
                    res = read_until(proc, "status")
                    self.assertEqual(res["path"], added.name)
                    self.assertEqual(res["status"], "compressed")
                    compressed = identity(t.path(added))
                finally:
                    proc.send_signal(signal.SIGINT)
                    proc.wait(timeout=10)
            late = t.sample("during-downtime")
            out = sp.check_output(command("run", "--root", t.root), env=t.env, timeout=20)
            lines = [json.loads(s) for s in out.splitlines()]
            self.assertEqual([i["path"] for i in lines if "path" in i], [late.name])
            self.assertEqual(before, identity(t.path(old)))
            self.assertEqual(compressed, identity(t.path(added)))
            t.verify()

    def test_policy_change(self):
        with lab() as t:
            t.sample()
            out = sp.check_output(
                command("run", "--root", t.root, "--min-file", "2000000"), env=t.env
            )
            self.assertEqual(json.loads(out.splitlines()[0])["status"], "skipped")
            out = sp.check_output(command("run", "--root", t.root), env=t.env)
            self.assertEqual(json.loads(out.splitlines()[0])["status"], "compressed")
            t.verify()

    def test_no_real_store_mutations(self):
        from nix_apfs_compress.store import Invalid, Store

        live = Store(Path("/"))
        with self.assertRaises(Invalid):
            live.prepare()
