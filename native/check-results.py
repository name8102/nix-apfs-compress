"""Validate a full COMPARE_WIDTHS run from stdin (one or both implementations)."""

import json
import sys
from collections import defaultdict

groups = defaultdict(dict)
digests = defaultdict(set)
encoding = defaultdict(set)
rows = [json.loads(line) for line in sys.stdin]
assert rows
for row in rows:
    tag = row["sample"]
    group = (row["pkg"], tag, row["mode"])
    key = (row["trial"], row["variant"])
    assert key not in groups[group]
    groups[group][key] = row
    digests[tag].add((row["sha256"], row["path"], row["total"]))
    if row["variant"] not in {"off", "base"}:
        assert row["files"] and row["blocks"]
        encoding[tag].add(
            tuple(row[k] for k in ("files", "blocks", "logical", "index", "payload"))
        )
        if tag == "random":
            assert row["payload"] > row["logical"]
for pkg in {r["pkg"] for r in rows}:
    for tag in ("edges", "random", "real"):
        assert len(digests[tag]) == len(encoding[tag]) == 1
        for mode in ("cache", "import"):
            variants = {"base", "w1", "apfs"}
            if mode == "cache":
                variants.add("w4")
            if tag == "edges":
                variants.add("off")
            trials = range(6) if tag == "real" else [1]
            assert set(groups[pkg, tag, mode]) == {(i, v) for i in trials for v in variants}
print(len(rows), "records verified across all sample types and widths")
