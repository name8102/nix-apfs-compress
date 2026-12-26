"""Darwin multi-user policy. A service may process only canonical Nix objects."""

from __future__ import annotations

import ctypes
import errno
import grp
import os
import stat
from functools import lru_cache
from pathlib import Path

from .apfs import DEFAULT_BIN, Skip, encoder
from .store import Invalid, owned_dir


@lru_cache(maxsize=1)
def build_gid():
    return grp.getgrnam("nixbld").gr_gid


@lru_cache(maxsize=1)
def libc():
    c = ctypes.CDLL(None, use_errno=True)
    c.acl_get_link_np.argtypes = [ctypes.c_char_p, ctypes.c_int]
    c.acl_get_link_np.restype = ctypes.c_void_p
    c.acl_free.argtypes = [ctypes.c_void_p]
    c.listxattr.argtypes = [ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
    c.listxattr.restype = ctypes.c_ssize_t
    return c


def has_acl(p):
    lib = libc()
    ctypes.set_errno(0)
    acl = lib.acl_get_link_np(os.fsencode(p), 0x100)  # ACL_TYPE_EXTENDED, no symlink traversal
    if acl:
        lib.acl_free(acl)
        return True
    err = ctypes.get_errno()
    if err != errno.ENOENT:
        raise OSError(err, "Cannot determine ACL", str(p))
    return False


def validate_member(p, s, *, indexed=False):
    mode = s.st_mode
    if s.st_uid != 0 or s.st_gid not in (0, build_gid()):
        raise Skip("noncanonical uid/gid")
    if stat.S_ISDIR(mode):
        valid = stat.S_IMODE(mode) == 0o555
    elif stat.S_ISREG(mode):
        valid = stat.S_IMODE(mode) in (0o444, 0o555) and (indexed or s.st_nlink == 1)
    else:
        valid = stat.S_ISLNK(mode) and s.st_nlink == 1
    if not valid or p.name.startswith("._") or has_acl(p):
        raise Skip("noncanonical member or extended ACL")
    buf = ctypes.create_string_buffer(4096)
    n = libc().listxattr(os.fsencode(p), buf, len(buf), 1)  # XATTR_NOFOLLOW
    if n < 0:
        raise Skip("cannot enumerate extended attributes")
    attrs = set(buf.raw[:n].split(b"\0")) - {b"", b"com.apple.provenance"}
    if attrs:
        raise Skip("extended attributes outside the supported set")


def trusted_node(p, *, regular=False, private=False, store_tool=False):
    s = p.lstat()
    good = stat.S_ISREG(s.st_mode) if regular else stat.S_ISDIR(s.st_mode)
    if (
        not good
        or s.st_uid != 0
        or s.st_mode & (0o077 if private else 0o022)
        # Nix links immutable executables into .links; mutable state must be unique.
        or (regular and s.st_nlink != 1 and not store_tool)
        or (store_tool and stat.S_IMODE(s.st_mode) != 0o555)
        or has_acl(p)
    ):
        raise Invalid(f"Untrusted path {p}")


def check_nix(store):
    for p in [Path("/nix"), Path("/nix/var"), store.var, store.var / "db"]:
        trusted_node(p)
    trusted_node(store.db, regular=True)
    s = store.dir.lstat()
    if (
        not stat.S_ISDIR(s.st_mode)
        or s.st_uid != 0
        or s.st_gid != build_gid()
        or stat.S_IMODE(s.st_mode) not in (0o1775, 0o1755)
        or has_acl(store.dir)
    ):
        raise Invalid("Expected a root-owned sticky nixbld store")
    if store.var.stat().st_dev != s.st_dev or not os.path.ismount("/nix"):
        raise Invalid("Expected mounted /nix and local same-volume state")
    for p in [
        store.var / "profiles",
        store.var / "profiles/per-user",
        store.var / "profiles/per-user/root",
    ]:
        trusted_node(p)
    for tool in (DEFAULT_BIN / "nix-hash", DEFAULT_BIN / "nix-store", encoder()):
        actual = tool.resolve(strict=True)
        if not actual.is_relative_to(store.dir):
            raise Invalid(f"Expected a Nix Store executable: {actual}")
        for component in actual.parents:
            if component == store.dir:
                break
            trusted_node(component)
        trusted_node(actual, regular=True, store_tool=True)


def check_work(store, *, create=False):
    if create:
        store.work.mkdir(mode=0o700, exist_ok=True)
    owned_dir(store.work, private=True)
    trusted_node(store.work, private=True)
    if store.dir.stat().st_dev != store.work.stat().st_dev:
        raise Invalid("Different service state volume")
    for name in ("state.sqlite", "worker.lock", "enrollment.json"):
        p = store.work / name
        if os.path.lexists(p):
            trusted_node(p, regular=True, private=True)
