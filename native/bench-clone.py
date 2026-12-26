"""Check APFS sharing and write isolation on disposable copies of one artifact."""

import ctypes
import errno
import hashlib
import json
import os
import stat
import struct
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict
from pathlib import Path

cli = Path(__file__).resolve().parents[1] / "dist/nix-apfs-compress.pyz"
libc = ctypes.CDLL(None, use_errno=True)


def private(path):
    # attrlist bitmapcount, ATTR_CMN_RETURNED_ATTRS, ATTR_CMNEXT_PRIVATESIZE.
    query = struct.pack("=HH5I", 5, 0, 0x80000000, 0, 0, 0, 8)
    out = ctypes.create_string_buffer(32)
    if libc.getattrlist(os.fsencode(path), query, out, 32, 0x21):
        raise OSError(ctypes.get_errno(), "getattrlist")
    size, *fields, n = struct.unpack("=6IQ", out.raw)
    assert size == 32 and fields[-1] & 8
    return n


def survey(roots):
    """Read-only upper bound before compression; never replace live artifacts."""
    sizes = defaultdict(list)
    counts = Counter()
    seen = set()
    cutoff = time.time() - 7 * 86400
    for root in roots:
        for dr, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d != ".git" and not d.endswith(".app")]
            for name in files:
                path = Path(dr) / name
                s = path.lstat()
                if (
                    not stat.S_ISREG(s.st_mode)
                    or s.st_nlink != 1
                    or s.st_flags
                    or s.st_size < 16384
                    or s.st_blocks * 512 < s.st_size
                    or (s.st_dev, s.st_ino) in seen
                    or private(path) < s.st_blocks * 512
                ):
                    continue
                seen.add((s.st_dev, s.st_ino))
                sizes[s.st_dev, s.st_size].append((path, s))
                counts["candidates"] += s.st_blocks * 512

    def groups(items, full):
        buckets = defaultdict(list)
        for path, s in items:
            with os.fdopen(
                os.open(path, os.O_RDONLY | os.O_NOFOLLOW_ANY | os.O_NONBLOCK), "rb"
            ) as f:
                opened = os.fstat(f.fileno())
                if not os.path.samestat(opened, s) or opened.st_ctime_ns != s.st_ctime_ns:
                    continue
                if full:
                    key = hashlib.file_digest(f, "sha256").digest()
                    counts["full_read"] += s.st_size
                else:
                    start = f.read(4096)
                    f.seek(-4096, 2)
                    key = hashlib.sha256(start + f.read(4096)).digest()
                    counts["sample_read"] += 8192
                if os.fstat(f.fileno()).st_ctime_ns == s.st_ctime_ns:
                    buckets[key].append((path, s))
        return (group for group in buckets.values() if len(group) > 1)

    for items in sizes.values():
        if len(items) < 2:
            continue
        for sample in groups(items, False):
            for duplicate in groups(sample, True):
                counts["duplicates"] += sum(s.st_blocks * 512 for _, s in duplicate[1:])
                matched = set()
                for path, s in sorted(duplicate, key=lambda item: item[1].st_mtime):
                    buf = ctypes.create_string_buffer(128)
                    n = libc.getxattr(
                        os.fsencode(path), b"com.apple.provenance", buf, 128, 0, 1
                    )
                    if n < 0 and ctypes.get_errno() != errno.ENOATTR:
                        continue
                    meta = (s.st_mode, s.st_uid, s.st_gid, buf.raw[:n] if n >= 0 else None)
                    if meta in matched:
                        counts["matching_meta"] += s.st_blocks * 512
                        if s.st_mtime <= cutoff:
                            counts["matching_meta_7d"] += s.st_blocks * 512
                    matched.add(meta)
    print(json.dumps(counts))


def trial(root, data, compress):
    src = root / "src"
    dst = root / "clone"
    src.write_bytes(data)
    if compress:
        subprocess.run(
            [sys.executable, cli, "compact", root, "--cache", "--min-days", "0", "--apply"],
            check=True,
        )
    assert bool(src.stat().st_flags & stat.UF_COMPRESSED) == compress
    original = private(src)
    start = time.perf_counter()
    if libc.clonefile(os.fsencode(src), os.fsencode(dst), 1):
        raise OSError(ctypes.get_errno(), "clonefile")
    clone_seconds = time.perf_counter() - start
    assert dst.stat().st_ino != src.stat().st_ino
    assert dst.read_bytes() == src.read_bytes() == data
    shared = [private(src), private(dst)]
    flags = bool(dst.stat().st_flags & stat.UF_COMPRESSED)
    start = time.perf_counter()
    with dst.open("r+b") as f:
        f.write(bytes([data[0] ^ 1]))
        f.flush()
        os.fsync(f.fileno())
    write_seconds = time.perf_counter() - start
    assert src.read_bytes() == data and dst.read_bytes() == bytes([data[0] ^ 1]) + data[1:]
    print(
        json.dumps(
            dict(
                sha256=hashlib.sha256(data).hexdigest(),
                compressed=compress,
                private_before=original,
                clone_compressed=flags,
                private_cloned=shared,
                private_modified=[private(src), private(dst)],
                clone_seconds=clone_seconds,
                write_seconds=write_seconds,
            )
        )
    )


if __name__ == "__main__":
    if sys.argv[1:2] == ["--survey"]:
        survey(sys.argv[2:])
        raise SystemExit
    sample = Path(sys.argv[1]).read_bytes()
    for enabled in (False, True):
        with tempfile.TemporaryDirectory(dir="/private/tmp") as work:
            trial(Path(work), sample, enabled)
