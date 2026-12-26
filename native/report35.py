"""Check signed closure trial coverage and report median timings / MiB."""

import argparse
import json
from collections import defaultdict
from pathlib import Path
from statistics import median

MIB = 2**20


def read(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def summarize(bench, stress):
    rows = read(bench)
    concurrent = read(stress)
    groups = defaultdict(list)
    tests = defaultdict(list)
    for r in rows:
        groups[r["mode"], r["width"]].append(r)
    for r in concurrent:
        tests[r["clients"], r["width"]].append(r)
    assert set(groups) == {("local", w) for w in [0, 1, 4, 8]} | {("daemon", w) for w in [0, 8]}
    assert set(tests) == {(n, w) for n in [4, 8] for w in [0, 8]}
    for matrix, minimum in [(groups, 2), (tests, 1)]:
        n = len(next(iter(matrix.values())))
        assert n >= minimum and all(
            sorted(r["trial"] for r in v) == list(range(n)) for v in matrix.values()
        )
    closure = {(r["hash"], r["paths"], r["files"], r["total"]) for r in rows + concurrent}
    assert len(closure) == 1
    (digest, paths, files, size) = closure.pop()
    assert all(bool(r["width"]) == bool(r["compressed"]) for r in rows + concurrent)
    packed = {r["compressed"] for r in rows + concurrent if r["width"]}
    assert len(packed) == 1 and files >= next(iter(packed)) > 0
    print(
        f"{paths} paths, {files} files, {size} bytes, {packed.pop()} compressed, manifest {digest}"
    )

    def metric(rs, name):
        if name not in rs[0]:
            return "-"
        scale = 1 if name in ("seconds", "cpu", "workers") else MIB
        return f"{median(r[name] for r in rs) / scale:.4f}"

    # Compare paired workloads, not absolute timings from another Mac.
    for mode in ("local", "daemon"):

        def ratio(field, mode=mode):
            def value(width):
                return median(r[field] for r in groups[mode, width] if r["trial"])

            return value(8) / value(0)

        allocation = ratio("allocated")
        elapsed = ratio("seconds")
        print(f"{mode}: allocation {allocation:.1%} of stock, elapsed {elapsed:.2f}x")
        if allocation > 0.60 or elapsed > (3.0 if mode == "local" else 2.0):
            raise RuntimeError(f"{mode} regression: repeat on an idle host and investigate")

    columns = ["seconds", "cpu", "allocated", "read", "write", "logicalWrites", "peak"]
    print("Single client (trial 0 omitted), seconds and MiB")
    print("mode width n", *columns)
    for (mode, width), trials in sorted(groups.items()):
        values = [r for r in trials if r["trial"] > 0]
        print(mode, width, len(values), *(metric(values, k) for k in columns))
    print("Concurrent .nar.xz, daemon process tree sampled, all trials")
    print("clients width n seconds median_peak_MiB max_peak_MiB median_workers")
    for (n, width), v in sorted(tests.items()):
        assert all(r["workers"] >= 2 and r["samples"] >= 2 for r in v)
        print(
            n,
            width,
            len(v),
            metric(v, "seconds"),
            metric(v, "peak"),
            f"{max(r['peak'] for r in v) / MIB:.4f}",
            metric(v, "workers"),
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("bench", type=Path)
    parser.add_argument("stress", type=Path)
    args = parser.parse_args()
    if not __debug__:
        raise RuntimeError("Run with assertions enabled")
    summarize(args.bench, args.stress)
