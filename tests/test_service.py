"""Exercise the real new-only scheduler with a private database and a temporary user job."""

import json
import os
import plistlib
import shutil
import subprocess as sp
import sys
import time
import unittest
import uuid
from pathlib import Path

from lix_apfs.service import PYTHON, ManagedStore, definition, service_pass
from lix_apfs.store import Invalid, identity
from tests.support import lab


class ServiceSpec(unittest.TestCase):
    def test_fixed_arguments(self):
        spec = plistlib.loads(definition())
        self.assertTrue(spec["RunAtLoad"])
        self.assertEqual(spec["StartInterval"], 60)
        self.assertEqual(spec["ProgramArguments"][-1], "system-tick")
        self.assertEqual(spec["ProgramArguments"][1:4], ["-I", "-S", "-B"])
        self.assertNotIn("--root", spec["ProgramArguments"])


@unittest.skipUnless(sys.platform == "darwin", "requires macOS and Lix")
class Service(unittest.TestCase):
    def test_baseline_and_reinstall(self):
        with lab() as t:
            store = ManagedStore(t.root)
            old = t.sample("old")
            baseline = service_pass(store, initialize=True)
            self.assertEqual(baseline["protected"], 1)
            self.assertEqual(service_pass(store)["processed"], 0)
            t.nix("--gc")
            replacement = t.add(t.tmp / "old")
            self.assertGreater(replacement.id, old.id)
            stamp = identity(t.path(old))
            new = t.sample("added")
            self.assertEqual(service_pass(store)["jobs"]["compressed"]["paths"], 1)
            self.assertEqual(identity(t.path(old)), stamp)
            self.assertTrue((t.path(new) / "file").stat().st_flags & 32)
            self.assertEqual(service_pass(store)["processed"], 0)
            t.verify()

    def test_no_silent_reset(self):
        with lab() as t:
            store = ManagedStore(t.root)
            with self.assertRaises(FileNotFoundError):
                service_pass(store)
            service_pass(store, initialize=True)
            item = t.sample()
            stamp = identity(t.path(item))
            with self.assertRaises(Invalid):
                service_pass(store, initialize=True)
            p = store.work / "enrollment.json"
            obj = json.loads(p.read_text())
            obj["after"] = -1
            p.write_text(json.dumps(obj))
            with self.assertRaises(Invalid):
                service_pass(store)
            self.assertEqual(stamp, identity(t.path(item)))

    @unittest.skipUnless(
        os.environ.get("LIX_APFS_LAUNCH_TEST") == "1", "opt in to temporary launchd job"
    )
    def test_user_launchd(self):
        with lab() as t:
            old = t.sample("old")
            before = identity(t.path(old))
            label = "local.lix-apfs.test-" + uuid.uuid4().hex
            domain = "gui/" + str(os.getuid())
            target = domain + "/" + label
            app = t.tmp / "trial.pyz"
            shutil.copyfile(Path("dist/lix-apfs.pyz"), app)
            cmd = ["trial-tick", "--root", str(t.root)]
            sp.run([PYTHON, "-I", "-S", "-B", app, *cmd, "--init"], check=True)
            new = t.sample("fresh")
            plist = t.tmp / (label + ".plist")
            spec = plistlib.loads(definition(label=label, app=app, command=cmd, interval=8))
            spec.update(
                StandardErrorPath=str(t.tmp / "err"), StandardOutPath=str(t.tmp / "out")
            )
            plist.write_bytes(plistlib.dumps(spec))
            sp.run(["/usr/bin/plutil", "-lint", plist], check=True)

            def wait(item):
                for _ in range(100):
                    if (t.path(item) / "file").stat().st_flags & 32:
                        return
                    time.sleep(0.25)
                self.fail(
                    (t.tmp / "err").read_text()
                    if (t.tmp / "err").exists()
                    else "job never started"
                )

            ctl = "/bin/launchctl"
            sp.run([ctl, "bootstrap", domain, plist], check=True)
            try:
                wait(new)
                more = t.sample("second")
                wait(more)
                self.assertEqual(identity(t.path(old)), before)
                self.assertFalse((t.path(old) / "file").stat().st_flags & 32)
                t.verify()
                print((t.tmp / "out").read_text())
            finally:
                sp.run([ctl, "bootout", target], check=True)
            self.assertNotEqual(
                sp.run([ctl, "print", target], capture_output=True).returncode, 0
            )
