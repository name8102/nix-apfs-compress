"""One explicit system-store pass, independent of the retired launchd enrollment."""

import os
import subprocess
import sys
from pathlib import Path

from .engine import Policy
from .permissions import check_nix, check_work
from .store import Invalid, Store

POLICY = Policy(min_file=16384, min_percent=10)


class SystemStore(Store):
    system = True

    def __init__(self):
        if sys.platform != "darwin" or os.geteuid() != 0:
            raise Invalid("System backfill requires macOS administrator privileges")
        if not sys.flags.isolated or not sys.flags.no_site:
            raise Invalid("Run the zipapp with python3 -I -S")
        os.umask(0o077)
        super().__init__(Path("/"))
        self.work = self.var / "nix-apfs-compress-backfill"

    def prepare(self):
        check_nix(self)
        result = subprocess.run(
            ["/bin/launchctl", "print", "system/local.lix-apfs"],
            capture_output=True,
        )
        if result.returncode != 113:
            raise Invalid("Cannot confirm the old launchd job is unloaded")
        check_work(self, create=True)

    def query(self, predicate="1", args=()):
        # A NAR smaller than a block candidate cannot contain one.
        if predicate == "1":
            return super().query("narSize >= ?", (POLICY.min_file,))
        return super().query(predicate, args)
