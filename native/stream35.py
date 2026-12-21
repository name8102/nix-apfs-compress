"""Scale a single cache entry without putting the test payload in a production Store."""

import argparse
import hashlib
import json
import os
import random
import re
import stat
import tempfile
import time
from pathlib import Path

from cache35 import MEASURE, STOCK, initialize, registered, run


def trial(pkg, d, mib):
    source = d / "source"
    env = initialize(source, "")
    payload = d / "stream-probe"
    gen = random.Random(35)
    with payload.open("wb") as f:
        for _ in range(mib * 16):
            f.write(gen.randbytes(32768))
            f.write(bytes(32768))
        f.write(b"tail")
    with payload.open("rb") as f:
        expected = hashlib.file_digest(f, "sha256").digest()
    obj = run([STOCK / "bin/nix-store", "--add", payload], env).stdout.decode().strip()
    cache = (d / "cache").as_uri() + "?compression=none"
    run([STOCK / "bin/nix", "copy", "--to", cache, obj], env)
    for enabled in [False, True]:
        root = d / ("encoded" if enabled else "stock")
        mode = initialize(root, "")
        mode.update(NIX_APFS_NAR=str(int(enabled)), NIX_APFS_NAR_STATS="1")
        exe = (pkg if enabled else STOCK) / "bin/nix"
        start = time.monotonic()
        r = run([MEASURE, exe, "copy", "--from", cache, obj], mode)
        elapsed = time.monotonic() - start
        read, write, logical, peak, cpu = re.findall(
            rb"IO (\d+) (\d+) (\d+) (\d+) ([\d.]+)", r.stderr
        )[-1]
        assert registered(root) == registered(source)
        run([STOCK / "bin/nix-store", "--verify-path", obj], mode)
        out = root / obj.lstrip("/")
        with out.open("rb") as f:
            assert hashlib.file_digest(f, "sha256").digest() == expected
        st = out.stat()
        assert bool(st.st_flags & stat.UF_COMPRESSED) == enabled
        assert st.st_size == mib * 1024 * 1024 + 4
        if enabled:
            assert f"blocks={mib * 16 + 1}\n".encode() in r.stderr
        print(
            json.dumps(
                dict(
                    width=8 if enabled else 0,
                    logical=st.st_size,
                    allocated=st.st_blocks * 512,
                    seconds=elapsed,
                    cpu=float(cpu),
                    read=int(read),
                    write=int(write),
                    logicalWrites=int(logical),
                    peak=int(peak),
                )
            ),
            flush=True,
        )


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("binary", type=Path)
    args = ap.parse_args()
    assert __debug__ and os.getuid() != 0
    for mib in [8, 64, 256]:
        with tempfile.TemporaryDirectory(dir="/private/tmp") as tmp:
            trial(args.binary.resolve(strict=True), Path(tmp), mib)
