"""A helper that survives its worker must exclude later cleanup."""

import subprocess as sp
import sys
import tempfile
import unittest
from pathlib import Path

from nix_apfs_compress.store import Busy, lock


class Lease(unittest.TestCase):
    def test_child_lease(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "lease"
            with lock(path) as fd:
                child = sp.Popen(
                    [
                        sys.executable,
                        "-B",
                        "-c",
                        "import sys; print('ready',flush=True);sys.stdin.read()",
                    ],
                    stdin=sp.PIPE,
                    stdout=sp.PIPE,
                    pass_fds=(fd,),
                )
            with child:
                try:
                    self.assertEqual(child.stdout.readline(), b"ready\n")
                    with self.assertRaises(Busy), lock(path):
                        self.fail("child lost the lease")
                finally:
                    child.communicate(timeout=10)
            with lock(path):
                pass
