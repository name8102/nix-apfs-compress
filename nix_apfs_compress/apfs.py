"""Native APFS operations. Never modify a source file in place."""

from __future__ import annotations

import ctypes
import errno
import os
import shutil
import stat
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from .store import Invalid

COMPRESSED = 0x20
RENAME_SWAP = 0x2
RENAME_EXCL = 0x4
CLONE_NOFOLLOW = 0x1
DEFAULT_BIN = Path("/nix/var/nix/profiles/default/bin")
if os.geteuid() and "NIX_APFS_STOCK" in os.environ:
    DEFAULT_BIN = Path(os.environ["NIX_APFS_STOCK"]) / "bin"


class Skip(RuntimeError):
    """Policy exclusion for this version of the object."""


def native(fn, src, dst, flags):
    if sys.platform != "darwin":
        raise Invalid("APFS operations require macOS")
    call = getattr(ctypes.CDLL(None, use_errno=True), fn)
    call.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
    call.restype = ctypes.c_int
    if call(os.fsencode(src), os.fsencode(dst), flags):
        e = ctypes.get_errno()
        raise OSError(e, os.strerror(e), str(src))


def clone(src, dst):
    native("clonefile", src, dst, CLONE_NOFOLLOW)


def exchange(a, b):
    native("renamex_np", a, b, RENAME_SWAP)


def move_new(a, b):
    # Directories must be writable for cross-parent moves on macOS.
    mode = a.lstat().st_mode
    if stat.S_ISDIR(mode):
        a.chmod(stat.S_IMODE(mode) | 0o200)
    native("renamex_np", a, b, RENAME_EXCL)
    if stat.S_ISDIR(mode):
        b.chmod(stat.S_IMODE(mode))


def directory_busy(path, work):
    """Limit lsof to this tree. macOS lsof can return 1 even with matches."""
    if not path.is_dir() or path.is_symlink():
        return False
    return directories_busy([path], work)


def directories_busy(paths, work):
    try:
        result = subprocess.run(
            ["/usr/sbin/lsof", "-nP", "-Ft", *(arg for p in paths for arg in ("+D", p))],
            env=clean_env(work),
            capture_output=True,
            timeout=30,
        )
    except subprocess.TimeoutExpired:
        return True
    if result.returncode not in (0, 1) or result.stderr:
        return True
    return b"tDIR" in result.stdout.splitlines()


def remove_private(p):
    """Delete only a known private copy. Never follow symlinks or chmod files."""
    try:
        s = p.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISDIR(s.st_mode):
        p.unlink()
        return
    for base, _, _ in os.walk(p, followlinks=False):
        os.chmod(base, 0o700)
    shutil.rmtree(p)


def clean_env(work):
    return dict(
        PATH="/usr/bin:/bin:/usr/sbin:/sbin",
        HOME=str(work),
        TMPDIR=str(work),
        NIX_CONF_DIR=str(work),
        NIX_USER_CONF_FILES="/dev/null",
    )


def run_tool(command, work, lease=None):
    # A surviving encoder must finish before a new worker can reuse its output.
    result = subprocess.run(
        command,
        env=clean_env(work),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        pass_fds=() if lease is None else (lease,),
    )
    if result.returncode:
        raise Invalid(
            f"{command[0]} returned {result.returncode}: {os.fsdecode(result.stderr[:512])}"
        )
    return result.stdout.strip()


def nar(path, work, lease=None):
    digest = run_tool([DEFAULT_BIN / "nix-hash", "--type", "sha256", path], work, lease)
    return "sha256:" + digest.decode("ascii")


def encoder():
    base = Path(__file__).resolve().parents[1]
    return (base.parent if base.suffix == ".pyz" else base / "dist") / "apfs-pack"


def encode(work, policy, lease):
    if not encoder().is_file():
        raise Invalid("Missing apfs-pack: use the Nix package or run python3 build.py")
    data = run_tool(
        [encoder(), work, str(policy.min_file), str(policy.min_percent)], work, lease
    )
    inline, forked = map(int, data.split())
    return inline, forked


def candidate(s):
    return (
        not s.st_flags
        and (0 < s.st_size < 512 or 4096 < s.st_size <= 0x7FF00000)
        and s.st_blocks * 512 >= s.st_size
    )


@dataclass(frozen=True)
class Meta:
    mode: int
    uid: int
    gid: int
    mtime: int
    size: int


@dataclass
class Tree:
    meta: dict[str, Meta]
    allocated: int = 0
    logical: int = 0
    compressed: int = 0
    files: int = 0
    eligible: int = 0


def scan(path: Path, *, source=False, min_file=1, system=False):
    tree = Tree({})
    pending = [path]
    while pending:
        p = pending.pop()
        s = p.lstat()
        if system:
            from .permissions import validate_member

            validate_member(p, s)
        mode = s.st_mode
        flags = getattr(s, "st_flags", 0)
        regular = stat.S_ISREG(mode)
        if stat.S_ISDIR(mode):
            pending.extend(p.iterdir())
        elif regular:
            if s.st_nlink != 1:
                raise Skip("hardlink")
            tree.files += 1
            tree.allocated += s.st_blocks * 512
            tree.compressed += bool(flags & COMPRESSED)
            if s.st_size >= min_file and candidate(s):
                tree.logical += s.st_size
                tree.eligible += 1
        elif not stat.S_ISLNK(mode) or p == path:
            raise Skip("unsupported file type")
        if source:
            if flags & ~COMPRESSED:
                raise Skip("special flags")
            if not stat.S_ISLNK(mode) and (mode & 0o7222):
                raise Skip("writable or special mode")
        tree.meta[str(p.relative_to(path))] = Meta(
            mode, s.st_uid, s.st_gid, s.st_mtime_ns, s.st_size if regular else 0
        )
    return tree


def restore_metadata(original, dst, *, system=False):
    # Replacing a file in the private clone also changes its parent mtime.
    for name, meta in original.meta.items():
        p = dst / name
        s = p.lstat()
        if s.st_mode != meta.mode:
            raise Invalid(f"mode changed: {name}")
        # Only touch our private, never-published copy. Nix uses wheel and nixbld.
        if system and (s.st_uid, s.st_gid) != (meta.uid, meta.gid):
            if s.st_uid != 0 or meta.uid != 0:
                raise Invalid("Unexpected staged owner")
            os.chown(p, meta.uid, meta.gid, follow_symlinks=False)
        if s.st_mtime_ns != meta.mtime:
            os.utime(p, ns=(s.st_atime_ns, meta.mtime), follow_symlinks=False)
    copied = scan(dst, system=system)
    if copied.meta != original.meta:
        raise Invalid("mode, uid, gid, mtime, size or tree changed")
    return copied


def require_space(work, tree):
    # Reserve room for an uncompressible copy and a margin for filesystem metadata.
    need = tree.logical + max(64 << 20, len(tree.meta) * 8192)
    if shutil.disk_usage(work).free < need:
        raise OSError(errno.ENOSPC, "insufficient working space")


def verify_hash(p, expected, work, lease=None):
    if nar(p, work, lease) != expected:
        raise Invalid(f"NAR mismatch: {p.name}")
