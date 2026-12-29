# nix-apfs-compress 0.9.0rc4

These notes cover the Nix and CLI candidate only. For the separately versioned
Mac app, see [APFS Compact downloads and installation](../desktop/README.md#download-and-install).

A release candidate for multi-user Nix on Apple Silicon Macs with APFS.
The nix-darwin module is opt-in. It changes the privileged daemon, not the
client, and does not start a migration or a background job.

## What changed since 0.7

- NAR imports stream into native APFS compression. Local builds are processed
  after the builder exits. Verification reads the stored bytes before
  registration. Flat and recursive content-address checks share that read.
- Small-file metadata is finalized during restore. Optional automatic
  deduplication reuses the import's file hashes and avoids a second directory
  enumeration when possible. [Measurements](benchmarks.md#small-file-trees)
  include the extra memory and timing variation.
- The CLI can inventory a Store, backfill existing paths, repack indexed
  files and compact selected cold caches. Existing files can be left alone.

## Candidate archives

For installation from the public repository, use the [quick start](../README.md).
The following instructions apply if you have a matching pair of test archives.

Check the expected revision and SHA-256 values with the maintainer. Download
both archives and the matching checksum file from **one** build into an empty
directory. Run `shasum -a 256 -c SHA256SUMS` before extraction. Checksums
detect mismatches, not a compromised distributor. Each archive contains
`REVISION`. Extract them into **separate** directories.

- **Source** (`-source.tar.gz`): locked Nix flake, module, upstream patch,
  CLI and tests. This is the distribution for daemon users. From its root
  run `nix run . -- doctor` for diagnostics or `nix flake check` for the
  build checks. Neither activates the module.
- **Standalone CLI** (`-arm64-darwin.tar.gz`): Python 3.11+ and the adjacent
  native helper are required. Run `python3 -I -S nix-apfs-compress.pyz doctor`.
  This development build is not Developer ID signed or notarized. It contains
  no daemon. Do not use sudo or bypass macOS security controls to run it.

## Upgrade and recovery

Follow the [module instructions](../README.md#nix-darwin). Use the official
Nix 2.35.x package from the host's nixpkgs. Keep the old lock and system
generation. Review the daemon build and switch before enabling automatic
optimisation. If coming from 0.7, replace the raw import and separate CLI
installation; enable the module explicitly. For RC1–RC3 update the pinned
revision; no new backfill is required.

After switching, check both daemon flags with `nix-apfs-compress doctor`.
If the module falls back to CLI-only operation, check the selected package
and build warnings. To roll back, activate the previous generation.
APFS files remain readable. Preserve any interrupted operation's journal;
see [recovery and private reporting](../SECURITY.md).

Large incompressible streams can grow. CPU cost, free space and hard-link
savings vary by workload. Avoid live or irreplaceable files. See the
[benchmarks](benchmarks.md) and [licensing split](../NOTICE.md).
