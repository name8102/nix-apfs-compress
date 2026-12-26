"""Replay signed overlapping or disjoint imports with concurrent untrusted clients."""

import argparse
import json
import os
import re
import resource
import subprocess as sp
import tempfile
import threading
import time
from contextlib import ExitStack
from pathlib import Path

from cache35 import (
    PROJECT,
    STOCK,
    daemon,
    env_root,
    initialize,
    make_cache,
    packages,
    run,
    validate,
)


def independent_cache(d, count, compression):
    # Fixed total work, evenly partitioned across clients. Distinct root files,
    # no references or contended output locks; only the seed reads the host.
    source = d / "seed"
    env = env_root(source)
    payload = (packages()[1] / "bin/rg").read_bytes() * 3
    paths = []
    for i in range(count):
        file = d / f"fixture-{i}"
        file.write_bytes(payload + bytes([i]))
        path = run([STOCK / "bin/nix-store", "--add", file], env).stdout.decode().strip()
        paths.append(Path(path))
        file.unlink()
    return paths, *make_cache(d, paths, compression, source=source)


def timings(log, reports):
    rows = re.findall(
        rb"APFS_TIMING mode=(nar|recursive|flat) bytes=(\d+) restore=(\d+) encode=(\d+) "
        rb"join=(\d+) cpu=(\d+) verify=(\d+) hash=(\d+)",
        log,
    )
    assert len(rows) == reports and rows, (len(rows), reports)
    sums = [sum(map(int, column)) for column in list(zip(*rows, strict=True))[1:]]
    size, restore, encode, join, cpu, verify, hashing = sums
    assert size and restore >= encode >= join and cpu and verify >= hashing > 0, sums
    return dict(
        modes={
            mode.decode(): sum(row[0] == mode for row in rows)
            for mode in (b"nar", b"recursive", b"flat")
        },
        nar_bytes=size,
        restore_ns=restore,
        encode_ns=encode,
        join_ns=join,
        codec_cpu_ns=cpu,
        verify_ns=verify,
        hash_ns=hashing,
    )


def replay(binary, d, args, width, n, independent=False, *, timing=False, optimise=False):
    paths, cache, public, records = args
    base = initialize(d, public)
    env = dict(base, NIX_APFS_NAR="1" if width else "0", NIX_APFS_NAR_WIDTH=str(width or 1))
    env["NIX_APFS_NAR_STATS"] = "1"
    if optimise:
        env["NIX_CONFIG"] += "\nauto-optimise-store = true\n"
    if timing:
        env["NIX_APFS_NAR_TIMING"] = "1"
    with daemon(binary if width else STOCK, d, env, report_pid=True) as (client, pid):
        monitor = sp.Popen(
            [PROJECT / "build/nix35/worker-memory", str(pid)], stdin=sp.PIPE, stdout=sp.PIPE
        )
        try:
            assert monitor.stdout.readline() == b"ready\n"
            before = resource.getrusage(resource.RUSAGE_CHILDREN)
            start = time.monotonic()
            # Nix sorts paths before copying. Rotating the arguments alone
            # does not partition the closure or remove output lock contention.
            with ExitStack() as stack:
                running = []
                for i in range(n):
                    pos = i % len(paths)
                    log = stack.enter_context((d / f"client-{i}.log").open("w+b"))
                    requested = paths[i::n] if independent else paths[pos:] + paths[:pos]
                    cmd = [
                        STOCK / "bin/nix",
                        "copy",
                        "--from",
                        cache,
                        *requested,
                    ]
                    p = stack.enter_context(sp.Popen(cmd, env=client, stdout=log, stderr=log))
                    running.append((p, log))

                # Popen.wait(timeout=...) polls with sleeps up to 50 ms, large
                # enough to distort a 250 ms trial. Block and time out separately.
                def expire():
                    for process, _ in running:
                        if process.returncode is None:
                            process.kill()

                deadline = threading.Timer(150, expire)
                deadline.start()
                try:
                    for p, log in running:
                        if p.wait():
                            log.seek(0)
                            raise RuntimeError(log.read()[-800:])
                    seconds = time.monotonic() - start
                finally:
                    deadline.cancel()
                    deadline.join()
                    expire()
            after = resource.getrusage(resource.RUSAGE_CHILDREN)
            client_cpu = after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime
        finally:
            data, _ = monitor.communicate(timeout=15)
        assert monitor.returncode == 0, monitor.returncode
        peak, workers, samples = map(int, data.split())
        assert workers >= min(n, 2) and samples >= 2, data
    result = validate(d, base, records, tools=not independent)
    log = (d / "daemon.log").read_bytes()
    stats = re.findall(rb"APFS_NAR files=(\d+) logical=(\d+)", log)
    if optimise:
        result["anchors"] = sum(1 for _ in (d / "nix/store/.links").iterdir())
        leaves = re.findall(rb"APFS_LEAVES visited=(\d+) early=(\d+)", log)
        result["visited"] = sum(int(n) for n, _ in leaves) if leaves else None
        result["early"] = sum(int(n) for _, n in leaves) if leaves else None
    if timing:
        result["timing"] = timings(log, len(stats))
        if independent:
            assert result["timing"]["modes"]["recursive"] == len(records)
            assert result["timing"]["nar_bytes"] == sum(n for _, n in records.values())
    assert sum(int(files) for files, _ in stats) == result["compressed"], stats
    assert bool(result["compressed"]) == bool(width), result
    return dict(
        result,
        clients=n,
        client_cpu=client_cpu,
        encoded=sum(int(size) for _, size in stats),
        reports=len(stats),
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
    parser.add_argument("--baseline", type=Path, help="also run this earlier patched daemon")
    parser.add_argument(
        "--independent", action="store_true", help="partition eight disjoint NARs"
    )
    parser.add_argument("--clients", nargs="+", type=int, choices=(1, 2, 4, 8), default=[4, 8])
    parser.add_argument("--compression", choices=("none", "xz"), default="xz")
    parser.add_argument(
        "--timing", action="store_true", help="profile candidate only, without control runs"
    )
    args = parser.parse_args()
    if args.timing and args.baseline:
        parser.error("use a separate uninstrumented run for baseline comparisons")
    if args.rounds < 1 or len(args.clients) != len(set(args.clients)):
        parser.error("expected positive rounds and distinct client counts")
    assert __debug__ and os.geteuid() != 0
    cases = [("stock", STOCK, 0), ("candidate", args.binary.resolve(strict=True), 8)]
    if args.timing:
        cases = cases[1:]
    if args.baseline:
        cases.append(("baseline", args.baseline.resolve(strict=True), 8))
    with tempfile.TemporaryDirectory(dir="/private/tmp") as temp:
        d = Path(temp)
        if args.independent:
            cfg = independent_cache(d, 8, args.compression)
        else:
            paths = packages()
            cfg = (paths, *make_cache(d, paths, compression=args.compression))
        for trial in range(args.rounds):
            # Rotate and reverse the order to balance warm-up and thermal drift.
            pos = (trial // 2) % len(cases)
            order = cases[pos:] + cases[:pos]
            if trial % 2:
                order.reverse()
            for clients in args.clients:
                for variant, binary, width in order:
                    with tempfile.TemporaryDirectory(dir=d) as root:
                        data = replay(
                            binary,
                            Path(root),
                            cfg,
                            width,
                            clients,
                            args.independent,
                            timing=args.timing,
                        )
                        data.update(
                            trial=trial,
                            variant=variant,
                            independent=args.independent,
                            compression=args.compression,
                        )
                        print(json.dumps(data), flush=True)


if __name__ == "__main__":
    main()
