"""Read Lix's catalogue and cooperate with its existing locks."""

from __future__ import annotations

import fcntl
import os
import re
import sqlite3
import stat
import sys
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

NAME = re.compile(r"[0-9abcdfghijklmnpqrsvwxyz]{32}-[A-Za-z0-9+._?=-]+")
HASH = re.compile(r"sha256:[0-9a-f]{64}")


class Invalid(RuntimeError):
    """Unsafe environment or inconsistent state."""


class Busy(RuntimeError):
    """Transient contention. Leave the item queued."""


@dataclass(frozen=True)
class Item:
    id: int
    name: str
    hash: str
    size: int

    @classmethod
    def row(cls, ident, path, digest, size):
        name = path.removeprefix("/nix/store/")
        if not path.startswith("/nix/store/") or not NAME.fullmatch(name):
            raise Invalid(f"Invalid store path {path!r}")
        if not HASH.fullmatch(digest):
            raise Invalid(f"Unexpected NAR hash for {name}")
        return cls(ident, name, digest, size or 0)


def identity(path):
    s = path.lstat()
    return [
        s.st_dev,
        s.st_ino,
        getattr(s, "st_birthtime_ns", int(getattr(s, "st_birthtime", 0) * 1_000_000_000)),
    ]


def fingerprint(path):
    s = path.lstat()
    return [
        s.st_dev,
        s.st_ino,
        getattr(s, "st_birthtime_ns", int(getattr(s, "st_birthtime", 0) * 1_000_000_000)),
        s.st_ctime_ns,
        s.st_mtime_ns,
        s.st_mode,
        s.st_flags if hasattr(s, "st_flags") else 0,
    ]


def owned_dir(p, private=False):
    s = p.lstat()
    forbidden = 0o077 if private else 0o022
    if not stat.S_ISDIR(s.st_mode) or s.st_uid != os.geteuid() or s.st_mode & forbidden:
        raise Invalid(f"Expected an owned, protected directory: {p}")


@contextmanager
def lock(path: Path, *, shared=False, path_lock=False):
    """A Lix waiter can wake on an unlinked, stale lock file. Never trust that fd."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        s = os.fstat(fd)
        if not stat.S_ISREG(s.st_mode) or s.st_uid != os.geteuid() or s.st_nlink != 1:
            raise Invalid(f"Unsafe lock {path}")
        try:
            fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise Busy(f"locked: {path.name}") from e
        s = os.fstat(fd)
        if not os.path.samestat(s, path.lstat()) or (path_lock and s.st_size):
            raise Busy(f"stale lock: {path.name}")
        yield fd
    finally:
        os.close(fd)


class Store:
    system = False

    def __init__(self, root: Path):
        self.root = root.resolve(strict=True)
        self.dir = self.root / "nix/store"
        self.var = self.root / "nix/var/nix"
        self.db = self.var / "db/db.sqlite"
        self.work = self.var / "lix-apfs"
        for p in (self.dir, self.db):
            if p.resolve(strict=True) != p:
                raise Invalid(f"Indirect path: {p}")
        if not self.dir.is_dir() or not self.db.is_file():
            raise Invalid("Not a local Lix store")

    def prepare(self):
        # Interactive commands always use a private, user-owned store.
        if self.root == Path("/") or os.geteuid() == 0:
            raise Invalid("Private commands require a non-root user and a private store")
        if sys.platform != "darwin":
            raise Invalid("Transactions require macOS")
        if Path("/nix/store").exists() and self.dir.samefile("/nix/store"):
            raise Invalid("Refusing the system store")
        owned_dir(self.root, private=True)
        for p in (self.root / "nix", self.root / "nix/var", self.var, self.var / "db"):
            owned_dir(p)
        if self.dir.stat().st_uid != os.geteuid() or self.db.stat().st_uid != os.geteuid():
            raise Invalid("Isolated store must belong to the caller")
        self.work.mkdir(mode=0o700, exist_ok=True)
        owned_dir(self.work, private=True)
        if self.work.stat().st_dev != self.dir.stat().st_dev:
            raise Invalid("Workspace must be on the store's filesystem")

    def query(self, predicate="1", args=()):
        with closing(
            sqlite3.connect(self.db.as_uri() + "?mode=ro", uri=True, timeout=30)
        ) as db:
            db.execute("PRAGMA query_only=ON")
            return [
                Item.row(*row)
                for row in db.execute(
                    "SELECT id,path,hash,narSize FROM ValidPaths WHERE "
                    + predicate
                    + " ORDER BY id",
                    args,
                )
            ]

    def authorize(self, item):
        """Private stores have no system enrollment policy."""

    def lookup(self, name):
        result = self.query("path=?", ("/nix/store/" + name,))
        return result[0] if result else None

    @contextmanager
    def locks(self, item):
        with (
            lock(self.var / "gc.lock", shared=True),
            lock(self.dir / (item.name + ".lock"), path_lock=True),
        ):
            yield
