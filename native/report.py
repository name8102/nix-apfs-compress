"""Print per-group medians in ms and MiB. Trial zero is a warmup."""

import json
import sys
from collections import defaultdict
from statistics import median

groups = defaultdict(list)
for line in sys.stdin:
    row = json.loads(line)
    if row["trial"]:
        groups[tuple(row[k] for k in ("pkg", "sample", "mode", "variant"))].append(row)
print(
    "package sample mode variant n wall_ms cpu_ms allocated requested read write logicalWrites peak"
)
for group, rows in sorted(groups.items()):
    metrics = []
    for key in "seconds cpu allocated requested read write logicalWrites peak".split():
        value = median(r[key] for r in rows)
        metrics.append(round(value * (1000 if key in ("seconds", "cpu") else 2**-20), 3))
    print(*group, len(rows), *metrics)
