"""Replay overlapping signed .nar.xz closures with concurrent untrusted clients."""

import argparse
import json
import os
import subprocess as sp
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path

from cache35 import PROJECT, STOCK, daemon, initialize, make_cache, packages, validate


def replay(binary, d, args, width, n):
    paths, cache, public, records = args
    base = initialize(d, public)
    env = dict(base, NIX_APFS_NAR="1" if width else "0", NIX_APFS_NAR_WIDTH=str(width or 1))
    with daemon(binary if width else STOCK, d, env, report_pid=True) as (client, pid):
        monitor = sp.Popen(
            [PROJECT / "build/nix35/worker-memory", str(pid)], stdin=sp.PIPE, stdout=sp.PIPE
        )
        try:
            assert monitor.stdout.readline() == b"ready\n"
            start = time.monotonic()
            # Launch all clients before waiting on any of them. Each requests
            # the closure in a rotated order, with identical final contents.
            with ExitStack() as stack:
                running = []
                for i in range(n):
                    pos = i % len(paths)
                    log = stack.enter_context((d / f"client-{i}.log").open("w+b"))
                    cmd = [
                        STOCK / "bin/nix",
                        "copy",
                        "--from",
                        cache,
                        *paths[pos:],
                        *paths[:pos],
                    ]
                    p = stack.enter_context(sp.Popen(cmd, env=client, stdout=log, stderr=log))
                    running.append((p, log))
                for p, log in running:
                    if p.wait(timeout=150):
                        log.seek(0)
                        raise RuntimeError(log.read()[-800:])
            seconds = time.monotonic() - start
        finally:
            data, _ = monitor.communicate(timeout=15)
        assert monitor.returncode == 0, monitor.returncode
        peak, workers, samples = map(int, data.split())
        assert workers >= 2 and samples >= 2, data
    result = validate(d, base, records)
    assert bool(result["compressed"]) == bool(width), result
    return dict(
        result,
        clients=n,
        workers=workers,
        peak=peak,
        samples=samples,
        seconds=seconds,
        width=width,
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("binary", type=Path)
    parser.add_argument("--rounds", type=int, default=2)
    args = parser.parse_args()
    assert __debug__ and os.geteuid() != 0
    binary = args.binary.resolve(strict=True)
    paths = packages()
    with tempfile.TemporaryDirectory(dir="/private/tmp") as temp:
        d = Path(temp)
        cfg = (paths, *make_cache(d, paths, compression="xz"))
        for trial in range(args.rounds):
            for clients in (4, 8):
                for width in [0, 8] if trial % 2 == 0 else [8, 0]:
                    with tempfile.TemporaryDirectory(dir=d) as root:
                        data = replay(binary, Path(root), cfg, width, clients)
                        print(json.dumps(dict(data, trial=trial)), flush=True)


if __name__ == "__main__":
    main()
