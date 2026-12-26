"""Paired signed import of one recursive source tree, with and without .links."""

import argparse
import json
import os
import tempfile
from pathlib import Path
from statistics import median

from stress35 import make_cache, replay


def compare(d, path, baseline, candidate, rounds):
    paths = [path]
    cfg = (paths, *make_cache(d, paths, compression="none"))
    if len(cfg[-1]) != 1:
        raise ValueError("choose a source tree without references")
    cases = [("baseline", baseline), ("candidate", candidate)]
    manifest = set()
    for optimise in (True, False):
        pairs = []
        anchors = set()
        for trial in range(rounds):
            pair = {}
            for variant, binary in cases[::-1] if trial % 2 else cases:
                with tempfile.TemporaryDirectory(dir=d) as root:
                    row = replay(
                        binary, Path(root), cfg, 8, 1, independent=True, optimise=optimise
                    )
                    manifest.add((row["hash"], row["files"], row["encoded"], row["compressed"]))
                    assert len(manifest) == 1
                    if optimise:
                        anchors.add(row["anchors"])
                        assert row["anchors"] and len(anchors) == 1
                        if variant == "candidate":
                            assert row["visited"] is not None, "did not use the leaf queue"
                    pair[variant] = row["seconds"]
                    print(
                        json.dumps(dict(row, trial=trial, variant=variant, optimise=optimise)),
                        flush=True,
                    )
            pairs.append(pair)
        print(
            json.dumps(
                dict(
                    optimise=optimise,
                    baseline=median(p["baseline"] for p in pairs),
                    candidate=median(p["candidate"] for p in pairs),
                    paired_ratio=median(p["candidate"] / p["baseline"] for p in pairs),
                )
            ),
            flush=True,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("binary", type=Path)
    parser.add_argument("source", type=Path)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=4)
    args = parser.parse_args()
    path = args.source.resolve(strict=True)
    if args.rounds < 1 or not path.is_dir() or path.parent != Path("/nix/store"):
        parser.error("expected a Store source directory and positive round count")
    assert __debug__ and os.geteuid() != 0
    with tempfile.TemporaryDirectory(dir="/private/tmp") as tmp:
        compare(
            Path(tmp),
            path,
            args.baseline.resolve(strict=True),
            args.binary.resolve(strict=True),
            args.rounds,
        )
