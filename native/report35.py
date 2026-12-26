"""Check signed closure trial coverage and report median timings / MiB."""

import argparse
import json
from collections import defaultdict
from pathlib import Path
from statistics import median

MIB = 2**20


def read(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def summarize(bench, stress, disjoint=None):
    rows = read(bench)
    concurrent = read(stress)
    groups = defaultdict(list)
    for r in rows:
        groups[r["mode"], r["width"]].append(r)
    assert set(groups) == {("local", w) for w in [0, 1, 4, 8]} | {("daemon", w) for w in [0, 8]}
    n = len(next(iter(groups.values())))
    assert n >= 2 and all(
        sorted(r["trial"] for r in v) == list(range(n)) for v in groups.values()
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
    if not any(r["variant"] == "baseline" for r in concurrent):
        assert {4, 8} <= {r["clients"] for r in concurrent}
    compare(concurrent, independent=False)
    if disjoint:
        separate = read(disjoint)
        assert {r["clients"] for r in separate} == {r["clients"] for r in concurrent}
        compare(separate, independent=True)


def compare(rows, independent):
    # Pair within a round. Dividing separate medians can exaggerate a
    # slowdown if the host was unusually busy for just one of the runs.
    assert len({(r["hash"], r["paths"], r["files"], r["total"]) for r in rows}) == 1
    assert all(r["independent"] == independent for r in rows)
    assert len({r["compression"] for r in rows}) == 1
    assert (
        len({(r["allocated"], r["compressed"], r["encoded"]) for r in rows if r["width"]}) == 1
    )
    counts = {r["clients"] for r in rows}
    variants = {r["variant"] for r in rows}
    assert {"stock", "candidate"} <= variants
    assert all(r["workers"] >= min(2, r["clients"]) and r["samples"] >= 2 for r in rows)
    assert all((r["variant"] == "stock") == (r["width"] == 0) for r in rows)
    print("Disjoint NARs" if independent else "Overlapping closures", rows[0]["compression"])
    print("clients variant n seconds client_cpu_s median_peak_MiB paired_vs_stock")
    groups = defaultdict(dict)
    for r in rows:
        key = (r["clients"], r["variant"])
        assert r["trial"] not in groups[key]
        groups[key][r["trial"]] = r
    assert set(groups) == {(n, v) for n in counts for v in variants}
    expected = set(range(len(next(iter(groups.values())))))
    for (clients, name), group in sorted(groups.items()):
        assert expected and group.keys() == expected
        control = groups[clients, "stock"]
        paired = [r["seconds"] / control[i]["seconds"] for i, r in group.items()]
        print(
            clients,
            name,
            len(group),
            f"{median(r['seconds'] for r in group.values()):.4f}",
            f"{median(r['client_cpu'] for r in group.values()):.4f}",
            f"{median(r['peak'] for r in group.values()) / MIB:.2f}",
            f"{median(paired):.2f}x",
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("bench", type=Path)
    parser.add_argument("stress", type=Path)
    parser.add_argument("disjoint", nargs="?", type=Path)
    args = parser.parse_args()
    if not __debug__:
        raise RuntimeError("Run with assertions enabled")
    summarize(args.bench, args.stress, args.disjoint)
