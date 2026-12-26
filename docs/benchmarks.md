# Compression benchmarks

## RC4 results

We imported jq, ripgrep, Nix and their dependencies from a signed local
cache into a fresh Store. Both runs verified the same manifest: 61 paths,
1,291 files and 132,557,082 logical bytes. RC4 compressed 568 files.
APFS allocated **90.55 MiB less space (69.7%)** before any
deduplication. This measures allocated file space, not volume free space.

| Median | Stock Nix | RC4, width 8 |
| --- | ---: | ---: |
| Allocated file space | 129.95 MiB | 39.40 MiB |
| Import via daemon, one client | 0.490 s | 0.880 s |
| Warm `jq -n '3+4'` | 3.576 ms | 3.573 ms |
| Warm `rg --version` | 3.397 ms | 3.367 ms |
| Warm `nix --version` | 44.263 ms | 44.192 ms |
| Verify all 61 paths | 88.548 ms | 89.999 ms |

Import times use five trials after warm-up. The [read tests](../native/read35.py)
alternate between the two Stores, with 30 pairs per command and 10 pairs for
verification. These short commands measure warm launches, not cold starts or
sustained reads. The import cost depends on the workload and the cache.

To reproduce, run `nix develop -c sh native/validate35.sh --bench` at
[RC4](https://github.com/name8102/nix-apfs-compress/commit/fff063ad274fbccb8ba316cb744b1e4bebe6b0ee)
on an idle machine. Test host: Apple M4 Pro, macOS 27.0.1, 4 KiB APFS,
Nix 2.35.6+1.

## Development caches

The [cache results](../README.md#development-caches) come from earlier
`compact --apply` runs on the same Mac, separate from the RC4 Store benchmark.
We kept the caches in place and compressed eligible files in several passes:

- Three [Cargo build trees](cargo.md#收益与生命周期), first with separate age
  thresholds for libraries and incremental files, then with a seven-day
  threshold for both. The Cargo row includes the first 437 replacements,
  another 8,265 after the metadata fix and 2,603 in the seven-day pass.
- Rustup, Go modules, Cargo registry sources and uv files at least 30 days
  old. The Go run used `--unlock-parents` for read-only module directories.

The logs record 42,230,394,880 bytes tested and 24,797,483,008 bytes saved.
For each row and the total, reduction is **sum(saved_bytes) / sum(tested_bytes)**,
calculated before rounding. These counters use APFS allocation at the time of
each pass. Files that were encoded but not replaced contribute their original
allocation and zero savings. Files skipped before encoding don't count.
After = tested − saved, not a later rescan or a change in volume free space.

## RC1 measurements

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

## Encoding and readback

RC3 feeds Nix's content-address check and the APFS verifier from the same
staged file bytes. Recursive addresses consume the entire NAR. Flat addresses
consume only the file contents, while the NAR hash also covers the executable
bit, length, framing and padding. Nix still handles self-references and checks
the specified CA hash. Ordinary signed imports have no second pass to remove.
The incoming NAR hash alone cannot detect a damaged staging file.

Use `--timing` on a separate candidate run. No timing switch is needed for
the paired comparison above; point BASELINE at RC2 for that comparison.

```sh
python3 native/stress35.py "$NIX_APFS_TEST_PACKAGE" --timing --rounds 6 --clients 1 8
python3 native/stress35.py "$NIX_APFS_TEST_PACKAGE" --timing --rounds 6 --clients 1 8 --independent
```

The harness enables `NIX_APFS_NAR_TIMING` only on its isolated daemon.
Each trial sums times over verified paths. The restore interval includes
input, encoding and writes. Encode is the time spent by the importing thread
submitting, encoding and joining batches. Join is a subset, including any
work the importer takes over. Codec CPU sums thread CPU across concurrent
blocks and overlaps input. Verify includes reads, transparent decompression,
traversal, serialization and hash updates. The hash column times sink updates
(including CA rewriting), not finalization. Subtracting it does **not**
measure physical disk latency. Concurrent imports overlap; their accumulated
times are not fractions of end-to-end elapsed time.

Six-round medians in milliseconds on the same M4 Pro, xz cache, width 8.
The shared closure had 61 ordinary paths and **zero** CA passes to merge.
All eight independent files used recursive CA verification.

| Workload | Clients | Restore | Encode | Of which join | Codec CPU | Verify | Of which hash |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Shared | 1 | 1182 | 174 | 39 | 691 | 174 | 44 |
| Shared | 8 | 1413 | 192 | 46 | 735 | 184 | 45 |
| Independent | 1 | 802 | 119 | <1 | 905 | 228 | 109 |
| Independent | 8 | 1502 | 143 | <1 | 1050 | 263 | 115 |

With timers off, the within-round median changes versus RC2 were -0.1%
and -1.0% for one and eight independent clients. The change removes one
logical traversal of 137.9 MiB per trial, **not** the 228–263 ms still
needed for the combined check. The shared control moved -2.6% and -1.1%
without eliminating any reads. Neither indicates a reliable speedup on
these workloads. Both versions produced identical manifests and file
allocation.

A directory-heavy case did benefit. A recursive nixpkgs source NAR
(220,304,744 bytes; 56,501 files) was replayed from a signed uncompressed
cache to one client, alternating RC2/RC3 order in four pairs. Median
elapsed time fell from **16.45 to 14.02 s**. The within-pair reduction
was 13.5% (range 6.5–16.7%). Two additional profiled RC3 imports spent
0.57 s in importer-side encoding, 0.85 s of codec CPU and 3.22 s in
verification, including 0.45 s of hash updates. Skipping a second tree
walk matters more here than skipping a second sequential read.

All ten directory runs passed stock verification with the same manifest,
6,587 compressed files and 137,252,836 encoded input bytes. The separate
experiment's exact allocation equality check failed: file blocks ranged
from 240.95 to 243.40 MiB, including variation within a version. Do not
infer a space saving from this change. For a smaller recursive tree
(cm-super-15878-tex, 840 files, xz cache), the six-pair change was only
-1.0%. To repeat either directory experiment with an available recursive
source, pass `([path], *make_cache(d, [path], compression=...))` to
`stress35.replay` with width 8, one client and `independent=True`.
Use a fresh temporary root per run and separate profiling from comparisons.

## Small-file trees

RC4 uses the private restore descriptors to set mode and mtime together
and check the result. With auto-optimisation on it also records leaf names
during parsing, skipping early hard links. After verification the optimiser
visits the remaining names without enumerating directories again. This
does **not** remove the independent NAR walk. An 8 MiB name budget bounds
the additional queue; a separate test with 11,000 long names exceeded it
and verified all 11,000 anchors via the fallback walk.

Use the same recursive source path in both versions. The runner creates an
uncompressed, locally signed cache, alternates the version order and uses
a fresh isolated daemon and Store for every sample. Only client import
time is measured. Stock verification, manifest and index checks are outside
the interval. To repeat in the development shell, set BASELINE to RC3 and
SOURCE to a recursive nixpkgs source Store path without references:

```sh
python3 native/tree35.py "$NIX_APFS_TEST_PACKAGE" "$SOURCE" --baseline "$BASELINE" --rounds 3
```

The 220,304,744-byte nixpkgs NAR above was imported by one client.
Medians are elapsed seconds; changes are medians of within-pair ratios.

| Auto-optimise | RC3 | RC4 | Paired change |
| --- | ---: | ---: | ---: |
| On, empty index | 38.51 | 30.68 | -22.8% |
| Off | 20.98 | 16.65 | -24.6% |

The pairs varied considerably: 0.7–32.0% faster with indexing and
20.6–40.3% faster without. Compare within each pair, not to earlier runs.
All 12 trials had the same manifest, 56,501 regular files, 6,587 compressed
files and 137,252,836 encoded bytes. Both indexed versions created 56,154
anchors. RC4 visited 56,504 leaves (including symlinks) without another
directory walk. Median sampled worker peak with indexing grew from 39.13
to 41.74 MiB. This trades memory for less metadata work, not for a change
in compression ratio.

In a separate repeat-import check (`native/links35.py`, four alternating
pairs, two repeats per pair), all 1,280 files per repeat shared the
original inodes. Post-verification hash lookups for those files fell from
1,280 to zero. The median paired time reduction was 5.7%, with two slower
repeats out of eight. Writing the first copy, reading the NAR back and
linking the files still cost time.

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
