"""Alternate warm reads of independent stock and compressed copies, without evicting system caches."""

import argparse
import json
import os
import stat
import tempfile
import time
from pathlib import Path
from statistics import median

from cache35 import STOCK, initialize, make_cache, packages, run, validate


def main(pkg, d):
    paths = packages()
    cache, public, manifest = make_cache(d, paths)
    groups = {}
    for width in (0, 8):
        root = d / str(width)
        env = initialize(root, public)
        exe = pkg if width else STOCK
        run(
            [exe / "bin/nix", "copy", "--from", cache, *paths],
            dict(env, NIX_APFS_NAR="1" if width else "0"),
        )
        validate(root, env, manifest)
        tests = {}
        for p, cmd, args in zip(
            paths,
            ["jq", "rg", "nix"],
            [["-n", "3+4"], ["--version"], ["--version"]],
            strict=True,
        ):
            binary = root / p.relative_to("/") / "bin" / cmd
            assert binary.resolve().is_relative_to(root / "nix/store")
            assert bool(binary.stat().st_flags & stat.UF_COMPRESSED) == bool(width)
            tests[cmd] = [binary, *args]
        tests["verify"] = [STOCK / "bin/nix", "store", "verify", "--all", "--sigs-needed", "1"]
        groups[width] = (env, tests)
    for name in ["jq", "rg", "nix", "verify"]:
        timings = {0: [], 8: []}
        expected = None
        for trial in range(12 if name == "verify" else 32):
            for w in [8, 0] if trial % 2 else [0, 8]:
                env, commands = groups[w]
                start = time.perf_counter_ns()
                result = run(commands[name], env)
                ms = (time.perf_counter_ns() - start) / 1e6
                if expected is None:
                    expected = result.stdout
                assert result.stdout == expected
                if trial >= 2:
                    timings[w].append(ms)
        for w, records in timings.items():
            print(
                json.dumps(
                    dict(test=name, width=w, milliseconds=records, median=median(records))
                ),
                flush=True,
            )


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("binary", type=Path)
    args = ap.parse_args()
    assert __debug__ and os.getuid() != 0
    with tempfile.TemporaryDirectory(dir="/private/tmp") as tmp:
        main(args.binary.resolve(strict=True), Path(tmp))
