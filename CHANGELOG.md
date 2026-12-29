# Changes

## APFS Compact 0.5.2 preview — 2026-12-29

First [desktop release](https://github.com/name8102/nix-apfs-compress/releases/tag/apfs-compact-v0.5.2)
for Apple silicon, macOS 14.4 or later. The GUI is versioned independently
of the Nix module and CLI below.

- Inspect installed apps, development caches and arbitrary folders. Compare
  current allocated space, savings and percentages, then recheck past operations.
- Compress eligible user-owned apps at their existing paths or export a
  separate copy. Compare contents and metadata, preserve the original
  signature status, and move the original to Trash after a verified swap.
- Skip already-compressed apps in batches. Test the saving threshold in
  memory before writing temporary output. Stack details below the list in
  narrow windows without losing the selection.
- Ship a standalone, ad hoc signed ZIP without a privileged helper. The
  [optional local build](desktop/README.md#enabling-one-time-authorization)
  can authorize one fixed batch of eligible administrator-owned apps.

## 0.9.0rc4 — private candidate

- Finalize private APFS files and directories on their open descriptors.
  Fall back to upstream canonicalization if metadata cannot be confirmed.
- Reuse the restore order for automatic deduplication after verification.
  Skip early links, bound the pending names and retain normal handling for
  repairs, builds and explicit optimization. See [tree measurements](docs/benchmarks.md#small-file-trees).

## 0.9.0rc3 — private candidate

- Read compressed staging files once for both NAR and recursive or flat
  content-address verification. Preserve independent hashes, NAR sizes,
  signature policy and verification before publication or repair.
- Add [opt-in stage timing](docs/benchmarks.md#encoding-and-readback) and
  tests that distinguish wrong content addresses from damaged staging files.

## 0.9.0rc2 — private candidate

- Overlap encoding of completed 64 KiB slots with incoming NAR data for
  files too large for early linking. Preserve batch size, placement and
  full NAR readback. Join in-flight work on truncated streams.
- Compare overlapping and independent signed imports separately. Use a
  blocking client wait with an independent deadline instead of timed
  polling. See the [paired measurements](docs/benchmarks.md#why-eight-clients-can-look-slow).

## 0.9.0rc1 — private candidate

Combines the planned 0.8 integration and 0.9 distribution work. No separate
0.8 release is required.

- Added a pinned flake, standalone CLI, opt-in nix-darwin module and
  independent automatic deduplication option. **Migration:** replace raw
  module imports and set `services.nix-apfs-compress.enable = true`.
- Added inode-aware read-only inventory, redacted diagnostics and a bounded
  development cache profile. No scheduled service or automatic migration.
- Added patch consistency, real Darwin enable/disable builds, recovery tests,
  benchmark guardrails and private artifact packaging. Retired legacy Lix
  and Nix 2.28 prototype patches and their benchmark harnesses.
- Original work is MIT; upstream Nix code is [listed separately](NOTICE.md).
  See [performance and limitations](docs/benchmarks.md).

## 0.7.2

Seven-day cooling for eligible Cargo libraries and incremental artifacts.
Includes adaptive file placement, staged metadata checks, streaming NAR
compression, verified backfill and Nix hard-link repacking.
