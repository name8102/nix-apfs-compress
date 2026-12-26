# nix-apfs-compress

[中文说明](README.zh-CN.md) · [Candidate notes](docs/release.md) · [Measurements](docs/benchmarks.md) · [Safety](SECURITY.md) · [Contributing](CONTRIBUTING.md)

Write compressed files as Nix imports a NAR on macOS. APFS handles reads and execution; no background recompression service or custom reader is needed. Local builds are compressed **after** the builder exits, before registration. An optional CLI handles existing Store paths and cold development caches.

**Release candidate.** Tested on Apple Silicon, macOS 27.0.1, 4 KiB APFS and multi-user Nix 2.35.6+1. No Intel, Linux, Lix or single-user daemon support is claimed. This changes a privileged daemon. Keep a working system generation and backups.

## Try without installing

From a checkout with flakes enabled:

```sh
nix run . -- doctor
nix run . -- analyze /nix/store
nix run . -- compact --profile development --limit 1000
nix build .#cli
./result/bin/nix-apfs-compress --help
```

These commands do not activate a system configuration or repack existing files. Nix itself can fetch inputs and build outputs. The standalone arm64 archive requires Python 3.11+; keep both files together and run `python3 -I -S nix-apfs-compress.pyz doctor`. It contains no Nix daemon and is not Developer ID signed or notarized. Never elevate the unpacked archive.

## nix-darwin

In your host flake, use a URL accessible to your account. For a private checkout use Git credentials outside the flake. Commit the resulting lock file.

```nix
inputs.nix-apfs-compress = {
  url = "git+https://github.com/name8102/nix-apfs-compress.git?ref=main";
  inputs.nixpkgs.follows = "nixpkgs";
  inputs.nix-darwin.follows = "nix-darwin";
};
```

Add these entries to the existing `darwinSystem` modules list:

```nix
inputs.nix-apfs-compress.darwinModules.default
({ pkgs, ... }: {
  nix.package = pkgs.nixVersions.nix_2_35;
  services.nix-apfs-compress = {
    enable = true;
    autoOptimise = false; # opt in after the initial migration
  };
})
```

Build with `darwin-rebuild build --flake .#HOST`, then use your normal nix-darwin switch. Check `nix-apfs-compress doctor`: both flags should be true. For managed Nix the module replaces only the daemon's command, not the stock client or installer profile. Both options default to false. Leaving `autoOptimise` off does not override an existing Nix setting.

The module accepts the host nixpkgs' official 2.35.x package, including packaging revisions. A disabled Nix service, custom package, different series or missing components leaves the daemon alone with a warning and installs only the CLI. Incompatible upstream edits can still fail the build. Do not force a patch onto another series.

**Upgrade from 0.7:** replace the raw module import and separate CLI installation, explicitly enable the service, and move the existing auto-optimise setting if desired. To upgrade later, update the locked input, build, switch and verify. To roll back, disable the module and switch or activate the previous generation. To uninstall, also remove its import and input. Finish pending recovery before removing the CLI. Existing compressed files remain readable; do not clear `.links` or delete the recovery journal.

## Existing Stores

No migration is required. For a first pass, update packages and run your normal GC first, retaining a rollback generation. Leave automatic optimisation off until the pass completes. Use only the immutable system installation for administrative work:

```sh
nix-apfs-compress plan --limit 10
nix-apfs-compress preview jq-1.8.2
sudo /run/current-system/sw/bin/nix-apfs-compress backfill --optimise
```

To bound work, replace `--optimise` with `--limit 20` or `--path /nix/store/HASH-name`. Backfill verifies a private clone against the registered NAR hash before swapping under locks. A full successful pass can then invoke Nix's own deduplication. For already indexed hard links use `repack-links` with the patched daemon; it verifies the new anchor and lets Nix relink existing paths. By default only 4,097–16,383 byte candidates are considered; `--all-sizes` expands that range. Even a limited run can trigger a Store-wide relink. Allow room for both representations.

Rerun the same command after interruption or exit 75 (busy). On error, inspect the first failure and check free space. Do not edit the Nix database, the journal in `/nix/var/nix/nix-apfs-compress-backfill`, or orphaned workspaces manually. See [recovery](SECURITY.md).

## Measurement

Output is JSON Lines. `analyze` with no arguments inventories the Store and [known cache roots](nix_apfs_compress/insight.py); pass disjoint directories to narrow the scan. It reads metadata, not payloads. Hard links count once across roots, attributed to the first root. `compressed_logical_bytes / logical_bytes` is byte coverage. Allocation uses `st_blocks × 512`. Private/shared extent accounting excludes compressed files because APFS may report zero private bytes for a compressed resource fork. Hard-link bytes overlap these categories. Errors make the report partial.

`candidate_ceiling_bytes` is **input allocation**, not predicted savings: eligible size, single link, private blocks, no special flags or holes. Age, metadata, permissions, compressibility and policy checks can reduce it substantially. `preview` measures an uncompressed disposable import, not incremental savings. Neither allocation differences nor Nix's logical deduplication totals equal free-space changes; never add them.

## Cold files outside Nix

```sh
nix-apfs-compress compact --profile development
nix-apfs-compress compact --profile cargo ./target --indexed --probe-metadata
nix-apfs-compress compact /path/to/cold-readonly-files
```

Only `--apply` replaces files. Stop writers first. The default is 30 days since modification, read-only files and at least 10% block savings. The development profile includes writable Cargo registry sources, Rustup toolchains, uv archives/Python installations and VS Code extensions. Go modules and selected Nix caches are read-only candidates; SQLite state is outside the selected roots. The profile skips roots with visible open files at the activity check. Go parent permission changes require explicit `--unlock-parents`. The separate [Cargo profile](docs/cargo.md) selects tagged build artifacts cold for seven days and checks build locks.

Use `--cache` only for a stopped, disposable cache. Estimates encode in memory. `--indexed` writes a disposable user-side SQLite memo; `--probe-metadata` creates temporary files to check eligibility without replacing originals. `saved_bytes` is estimated unless applying. Actual replacements are independently decoded and SHA-256 checked. The tool refuses unsafe metadata, shared extents and hard links. See [limitations](SECURITY.md) before applying.

## License

[MIT](LICENSE) for independent original work. Nix-derived portions are separate; see [attribution and LGPL terms](NOTICE.md).
