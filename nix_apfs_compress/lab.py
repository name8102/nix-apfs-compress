"""All mutating commands in tests address a fresh, explicitly rooted Nix store."""

import os
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

from nix_apfs_compress.apfs import DEFAULT_BIN, clean_env, remove_private
from nix_apfs_compress.store import Store


class Lab:
    def __init__(self, tmp):
        self.tmp = Path(tmp).resolve()
        self.root = self.tmp / "isolated"
        self.root.mkdir(mode=0o700)
        self.uri = "local?root=" + str(self.root)
        self.env = clean_env(self.tmp)
        self.env.update(
            NIX_REMOTE=self.uri,
            NIX_CONFIG="build-users-group =\nsubstituters =\nauto-optimise-store = false",
        )
        self.nix("--init")
        self.store = Store(self.root)
        self.store.prepare()

    def command(self, *args, tool="nix-store"):
        return [DEFAULT_BIN / tool, "--store", self.uri, *args]

    def nix(self, *args, tool="nix-store", data=None):
        p = subprocess.run(
            self.command(*args, tool=tool),
            input=data,
            capture_output=True,
            env=self.env,
            timeout=90,
        )
        if p.returncode:
            raise RuntimeError(os.fsdecode(p.stderr))
        return p.stdout

    def add(self, src):
        name = Path(os.fsdecode(self.nix("--add", src)).strip()).name
        return self.store.lookup(name)

    def path(self, item):
        return self.store.dir / item.name

    def verify(self):
        self.nix("--verify", "--check-contents")
        for item in self.store.query():
            self.nix("--verify-path", "/nix/store/" + item.name)


@contextmanager
def lab(cls=Lab):
    with tempfile.TemporaryDirectory(dir="/private/tmp", prefix="nix-apfs-compress-") as tmp:
        sandbox = cls(tmp)
        try:
            yield sandbox
        finally:
            # CLT Python's TemporaryDirectory cannot remove read-only store trees.
            remove_private(sandbox.root)
