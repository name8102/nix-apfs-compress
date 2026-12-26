"""Measure repeated content under distinct Store paths, not registered-path hits."""

import argparse
import json
import os
import random
import re
import tempfile
import time
from pathlib import Path

from cache35 import MEASURE, STOCK, run
from test_nix35 import environment


def trial(binary, d):
    cli = binary / "bin/nix-store"
    env = environment(d)
    env["NIX_CONFIG"] = (
        env["NIX_CONFIG"].replace("auto-optimise-store = false", "auto-optimise-store = true")
        + "nar-buffer-size = 1048576\n"
    )
    env.update(NIX_APFS_NAR="1", NIX_APFS_NAR_STATS="1")
    run([cli, "--init"], env)
    assert (d / "store").is_dir() and (d / "state/db/db.sqlite").is_file()
    source = d / "seed"
    source.mkdir()
    rng = random.Random(27)
    for i in range(256):
        (source / f"mid{i}").write_bytes(rng.randbytes(160 * 1024) + bytes(96 * 1024))
    for i in range(1024):
        (source / f"small{i}").write_bytes(rng.randbytes(1920) + bytes(6272))

    seed = None
    for i in range(3):
        source = source.rename(d / f"batch{i}")
        start = time.monotonic()
        result = run([MEASURE, cli, "--add", source], env)
        elapsed = time.monotonic() - start
        path = Path(result.stdout.decode().strip())
        assert path.parent == d / "store"
        read, write, logical, peak, cpu = re.findall(
            rb"IO (\d+) (\d+) (\d+) (\d+) ([\d.]+)", result.stderr
        )[-1]
        run([STOCK / "bin/nix-store", "--verify-path", path], env)
        if seed is not None:
            assert path != seed and all(
                (path / f.name).samefile(seed / f.name) for f in source.iterdir()
            )
        else:
            seed = path
        # Previous releases have no counters. Keep those runs for comparison.
        counters = re.search(rb"APFS_LINKS reused=(\d+) linked=(\d+)", result.stderr)
        print(
            json.dumps(
                dict(
                    binary=str(binary),
                    trial=i,
                    seconds=elapsed,
                    cpu=float(cpu),
                    read=int(read),
                    write=int(write),
                    logicalWrites=int(logical),
                    peak=int(peak),
                    reused=int(counters[1]) if counters else None,
                    linked=int(counters[2]) if counters else None,
                )
            ),
            flush=True,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("binary", type=Path, nargs="+")
    args = parser.parse_args()
    assert __debug__ and os.getuid() != 0
    for binary in args.binary:
        with tempfile.TemporaryDirectory(dir="/private/tmp") as tmp:
            trial(binary.resolve(strict=True), Path(tmp))
