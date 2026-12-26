# RC1 measurements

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

## Why eight clients can look slow

The RC1 stress test requested **the same closure eight times**. Changing
the order of the three roots does not split it: Nix topologically sorts
missing paths. The clients decompress and stream the missing NARs. Nix's
daemon locks each output, rechecks registration after waiting and must
consume the rest of the framed request even on a hit. These behaviors
come from `copyPaths`, `RemoteStore::addMultipleToStore`, the daemon's
`EnsureRead` and `LocalStore::addToStore` in the pinned upstream tree.
Use `nix build .#upstream` to inspect them.

A rerun recorded the same 61 readback reports, 568 compressed files and
131,845,810 compressed **input** bytes with one or eight clients, not eight
encoding passes. Total client CPU rose from about 0.93 to 8.93 seconds; the
stock daemon showed the same trend. The shared path locks do not mean 64
encoders are running continuously. Narrowing the batch from eight to four
in a four-round probe saved little time (1.89 → 1.87 s) and increased
allocation (39.40 → 40.61 MiB). Keep width eight.

The original comparison divided two medians from three variable trials.
It is not a general 44% cost: the stock runs alone ranged from 1.73 to
2.30 s. The updated harness rotates and reverses the three implementations
and computes the median of within-round ratios. Each trial uses a fresh
Store and verifies the same manifest and signatures. The second workload
partitions eight independent root files (~138 MiB total, each made from
three copies of the pinned rg executable plus a unique byte). This
isolates concurrent encoders without duplicate output locks; its file
mix is different, so compare versions **within** each workload.

| xz workload | Clients | Stock (s) | RC1 (s) | RC2 (s) | Paired RC2 vs RC1 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Shared closure | 1 | 1.198 | 1.529 | 1.508 | -1.0% |
| Shared closure | 8 | 1.612 | 1.819 | 1.787 | -2.4% |
| Independent NARs | 1 | 0.846 | 1.115 | 1.104 | -1.3% |
| Independent NARs | 8 | 0.223 | 0.308 | 0.296 | -4.8% |

Six rounds per row, Apple M4 Pro. The table shows median elapsed seconds;
the last column uses paired differences relative to RC1. RC2 still took
31.7% longer than stock with eight independent imports and
9.3% longer with eight requests for one closure. The absolute
differences are small and subject to scheduling noise. Removing xz from
the cache with `--compression none` left an eight-client RC2 change of
-1.5% shared and -1.6% independent relative to RC1. Encoding and verified
readback still cost CPU even with no client decompression. The experiment
does not isolate readback time. Allocation was identical between RC1
and RC2 in each workload, including 39.40 MiB on the shared closure.

For short trials Python's timed wait can sleep for up to 50 ms after a
child exits. This is comparable to the change being measured. All figures
in this table use blocking waits with a separate watchdog; the original
RC1 measurements above used timed waits.

For files larger than a batch, RC1 waited for up to 512 KiB before starting
any encoding. RC2 submits completed 64 KiB slots as the NAR arrives.
The input thread can parse and hash subsequent bytes while helpers encode.
It joins them before packing the ordered output or discarding a failed
stream. The original batch size, thread ceiling and readback check remain.
Buffered files still check the hard-link index before any encoding.

To reproduce after building the measurement tools with the validation
script, point BASELINE at an RC1 daemon and run in `nix develop`:

```sh
python3 native/stress35.py "$NIX_APFS_TEST_PACKAGE" --baseline "$BASELINE" --rounds 6 --clients 1 8 > build/overlap.jsonl
python3 native/stress35.py "$NIX_APFS_TEST_PACKAGE" --baseline "$BASELINE" --rounds 6 --clients 1 8 --independent > build/disjoint.jsonl
```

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
