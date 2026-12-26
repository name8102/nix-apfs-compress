import sys
import unittest

from nix_apfs_compress.engine import worker
from nix_apfs_compress.store import identity
from tests.support import lab


@unittest.skipUnless(sys.platform == "darwin", "macOS APFS and Lix required")
class Integration(unittest.TestCase):
    def test_incremental(self):
        with lab() as t:
            a = t.sample()
            with worker(t.store) as w:
                result = list(w.cycle())
                self.assertEqual(result[0]["status"], "compressed", result)
                old = identity(t.path(a))
                self.assertFalse(list(w.cycle(full=True)))
            b = t.sample("more")
            with worker(t.store) as w:
                out = list(w.cycle())
                self.assertEqual([e["path"] for e in out], [b.name])
                self.assertEqual(out[0]["status"], "compressed", out)
            self.assertEqual(identity(t.path(a)), old)
            t.verify()
