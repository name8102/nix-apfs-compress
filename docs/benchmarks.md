# RC measurements

Apple M4 Pro, macOS 27.0.1, 4 KiB APFS. Inputs: [flake.lock](../flake.lock).
Run `nix develop -c sh native/validate35.sh --bench` on an idle machine.
The harness replays a local signed cache of jq, ripgrep and Nix into a
new disposable Store for each trial. It compares the same 61 paths, 1,291
files, 132,557,082 logical bytes and verified manifest. 568 files were
compressed at width 8. This is **not** an estimate for arbitrary Stores.

| Metric | Stock | Patched, width 8 |
| --- | ---: | ---: |
| Allocated file blocks, MiB | 129.95 | 39.40 |
| Single client via daemon, s | 0.984 | 0.870 |
| Direct LocalStore import, s | 0.256 | 0.484 |
| Direct import CPU, s | 0.645 | 1.530 |
| Direct import process writes, MiB | 131.80 | 43.17 |
| Direct import peak, MiB | 10.77 | 67.97 |
| 4 clients, daemon, xz, s | 2.286 | 2.274 |
| 8 clients, daemon, xz, s | 1.851 | 2.671 |
| 8 clients, sampled worker peak, MiB | 32.28 | 51.02 |

Values are medians: five single-client trials after warm-up, three per
concurrency level. The 69.7% allocation reduction trades CPU and memory
for fewer writes. Direct imports and the eight-client case were slower.
Timing differences are not guarantees. Process counters are not device
writes. Warm launches (30 paired observations) in ms: jq 3.120 → 3.168,
rg 3.015 → 3.020, nix 44.869 → 44.664. Whole-closure verification
(10 pairs) was 88.866 → 89.461 ms. This does not measure cold page faults.

A separate 72 MiB repeated-content trial used different Store names, not
registration hits. The second and third imports linked 1,280/1,280 files
before encoding, with 80 KiB process writes each versus 49.1 MiB initially.
This is a deliberately high-duplication fixture.

[Adaptive placement](inline.md) and [Cargo experiments](cargo.md) cover
other workloads. Do not sum logical hard-link savings, per-inode allocation
changes, or volume-wide free-space deltas from different runs. Snapshots,
shared extents, metadata and concurrent writes affect the last measurement.

## Path through the system

1. The [restore adapter](../native/nix35-restore.hh) preserves Nix's NAR parser,
   signatures and normal registration. [Build output handling](../native/nix35-output.hh)
   runs before registration. Both use the [same encoder](../native/apfs-nar.hh)
   as explicit backfill and cold-file compression.
2. Tiny files (1–511 B) try inline zlib. The 512–4,096 B range is skipped
   because an attribute can cost the block it would save. Larger supported
   files use LZFSE, inline or in a resource fork. A buffered batch can fall
   back to ordinary bytes before publication. Larger streams do not keep
   a second complete copy and may expand slightly on incompressible input.
3. [Deduplication](../native/nix35-links.hh) hashes while reading. A buffered
   duplicate may link a validated anchor early. The whole NAR is still read
   back independently. Cold, mutable files never enter this hard-link index.

See the [detailed design in Chinese](nix35.md) for publication and recovery.
