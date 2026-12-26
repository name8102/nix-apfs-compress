"""Read-only allocation inventory and the bounded development profile."""

import ctypes
import os
import platform
import re
import stat
import struct
import subprocess
from collections import Counter
from pathlib import Path

from . import apfs
from .store import Invalid

# Relative to home, include regenerable writable files, allow explicit parent unlock.
DEVELOPMENT = (
    (".cargo/registry/src", True, False),
    (".rustup/toolchains", True, False),
    (".cache/uv/archive-v0", True, False),
    (".local/share/uv/python", True, False),
    (".vscode/extensions", True, False),
    ("go/pkg/mod", False, True),
    # Do not walk SQLite databases, evaluation state or fetcher locks.
    (".cache/nix/tarball-cache", False, False),
    (".cache/nix/tarball-cache-v2", False, False),
    (".cache/nix/gitv3", False, False),
)


def development(home):
    for name, cache, unlock in DEVELOPMENT:
        root = home / name
        if root.is_dir() and root.resolve() == root:
            yield root, cache, unlock


def open_paths():
    # A single process snapshot avoids lsof +D traversing every cache a second time.
    try:
        result = subprocess.run(
            ["/usr/sbin/lsof", "-nP", "-F0n", "-u", str(os.geteuid())],
            capture_output=True,
            timeout=30,
            env=apfs.clean_env("/private/tmp"),
        )
    except subprocess.TimeoutExpired as e:
        raise Invalid("cannot check cache activity") from e
    names = [os.fsdecode(f[1:]) for f in result.stdout.split(b"\0") if f.startswith(b"n/")]
    if result.returncode or result.stderr or not names:
        raise Invalid("cannot confirm cache inactivity")
    return names


def is_open(root, names):
    prefix = str(root) + "/"
    return any(p == str(root) or p.startswith(prefix) for p in names)


# ATTR_CMN_RETURNED_ATTRS + ATTR_CMNEXT_PRIVATESIZE, FSOPT_NOFOLLOW | EXTENDED_COMMON.
_QUERY = struct.pack("=HH5I", 5, 0, 0x80000000, 0, 0, 0, 8)
_LIBC = ctypes.CDLL(None)


def private_size(fd, name):
    buf = ctypes.create_string_buffer(32)
    if _LIBC.getattrlistat(fd, os.fsencode(name), _QUERY, buf, 32, 0x21):
        return None
    length, *fields, size = struct.unpack("=6IQ", buf.raw)
    return size if length == 32 and fields[-1] & 8 else None


def inventory(root, seen):
    counts = Counter(
        files=0,
        logical_bytes=0,
        allocated_bytes=0,
        compressed=0,
        compressed_logical_bytes=0,
        compressed_allocated_bytes=0,
        hardlinked_bytes=0,
        duplicate_entries=0,
        private_bytes=0,
        shared_extent_bytes=0,
        unknown_extent_bytes=0,
        candidate_ceiling_bytes=0,
        errors=0,
    )

    def failed(_):
        counts["errors"] += 1

    if root.resolve(strict=True) != root:
        raise Invalid("select a directory without symlinks")
    device = root.stat().st_dev
    if not root.is_dir():
        raise Invalid("expected a directory")
    for _, dirs, files, fd in os.fwalk(root, onerror=failed):
        for name in dirs.copy():
            try:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if not stat.S_ISDIR(info.st_mode) or info.st_dev != device:
                    dirs.remove(name)
            except OSError as e:
                dirs.remove(name)
                failed(e)
        for name in files:
            try:
                st = os.stat(name, dir_fd=fd, follow_symlinks=False)
            except OSError as e:
                failed(e)
                continue
            if not stat.S_ISREG(st.st_mode) or st.st_dev != device:
                counts["non_regular"] += 1
                continue
            allocated = st.st_blocks * 512
            if st.st_nlink > 1:
                key = (device, st.st_ino)
                if key in seen:
                    counts["duplicate_entries"] += 1
                    continue
                seen.add(key)
                counts["hardlinked_bytes"] += allocated
            n = st.st_size
            counts["files"] += 1
            counts["logical_bytes"] += n
            counts["allocated_bytes"] += allocated
            if st.st_flags & apfs.COMPRESSED:
                counts["compressed"] += 1
                counts["compressed_logical_bytes"] += n
                counts["compressed_allocated_bytes"] += allocated
                continue
            private = private_size(fd, name)
            if private is None or private > allocated:
                counts["unknown_extent_bytes"] += allocated
                continue
            counts["private_bytes"] += private
            counts["shared_extent_bytes"] += allocated - private
            if st.st_nlink > 1 or private != allocated:
                counts["shared_files"] += 1
            elif st.st_flags or st.st_mode & 0o7000 or allocated < n:
                counts["flags_or_sparse"] += 1
            elif 0 < n < 512 or 4096 < n <= 0x7FF00000:
                counts["candidate_ceiling_bytes"] += allocated
            else:
                counts["unsupported_size"] += 1
    return counts


def analyze(roots):
    if not roots:
        roots = [p for p in [Path("/nix/store")] if p.is_dir()]
        roots.extend(p for p, _, _ in development(Path.home()))
    total = Counter()
    seen = set()
    previous = []
    for path in roots:
        root = Path(os.path.abspath(path))
        if any(root.is_relative_to(p) or p.is_relative_to(root) for p in previous):
            raise Invalid("select non-overlapping roots")
        previous.append(root)
        row = inventory(root, seen)
        total.update(row)
        yield {"directory": str(root), **row}
    yield {"total": dict(total), "roots": len(roots)}


def doctor():
    def read(*cmd):
        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=10,
                env=apfs.clean_env("/private/tmp"),
            )
            return result.stdout if not result.returncode else ""
        except (OSError, subprocess.TimeoutExpired):
            return ""

    job = read("/bin/launchctl", "print", "system/org.nixos.nix-daemon")
    version = read(apfs.DEFAULT_BIN / "nix", "--version")
    mount = re.search(r" on /nix \(([^,)]*)", read("/sbin/mount"))
    match = re.search(r"^nix \(Nix\) ([0-9.]+(?:\+[0-9]+)?)$", version, re.M)
    return {
        "macos": platform.mac_ver()[0],
        "arch": platform.machine(),
        "store_fs": mount[1] if mount else None,
        "encoder": os.access(apfs.encoder(), os.X_OK),
        "nix": match[1] if match else None,
        "daemon_visible": bool(job),
        "flags": {
            key: bool(re.search(rf"(?m)^\s*{key} => 1\s*$", job)) if job else None
            for key in ("NIX_APFS_NAR", "NIX_APFS_RELINK")
        },
    }
