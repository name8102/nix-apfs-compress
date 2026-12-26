# Store maintenance and cold files

[Quick start](../README.md) · [中文操作指南](usage.zh-CN.md) · [Recovery](../SECURITY.md)

## Installation details

Commit the updated `flake.lock` with your host configuration. The module
changes only the daemon command, not the Nix client. Both module options
default to false. Leaving `autoOptimise` off does not override a separate
`nix.settings.auto-optimise-store` setting.

The module accepts the host nixpkgs' official 2.35.x package, including packaging revisions. A disabled Nix service, custom package, different series or missing components leaves the daemon alone with a warning and installs only the CLI. Incompatible upstream edits can still fail the build. Do not force a patch onto another series.

**Upgrade from 0.7:** replace the raw module import and separate CLI installation, explicitly enable the service, and move the existing auto-optimise setting if desired. To upgrade later, update the locked input, build, switch and verify. To roll back, disable the module and switch or activate the previous generation. To uninstall, also remove its import and input. Finish pending recovery before removing the CLI. Existing compressed files remain readable; do not clear `.links` or delete the recovery journal.

## Existing Stores

No migration is required. For a first pass, update packages and run your normal GC first, retaining a rollback generation. Leave automatic optimisation off until the pass completes. Use only the immutable system installation for administrative work:

```sh
nix-apfs-compress plan --limit 10
# Set store_path to one full path from the output above.
nix-apfs-compress preview "$store_path"
```

To compress the whole Store and then deduplicate it:

```sh
sudo /run/current-system/sw/bin/nix-apfs-compress backfill --optimise
```

To bound work, replace `--optimise` with `--limit 20` or `--path /nix/store/HASH-name`. Backfill verifies a private clone against the registered NAR hash before swapping under locks. A full successful pass can then invoke Nix's own deduplication. For already indexed hard links use `repack-links` with the patched daemon; it verifies the new anchor and lets Nix relink existing paths. By default only 4,097–16,383 byte candidates are considered; `--all-sizes` expands that range. Even a limited run can trigger a Store-wide relink. Allow room for both representations.

Rerun the same command after interruption or exit 75 (busy). On error, inspect the first failure and check free space. Do not edit the Nix database, the journal in `/nix/var/nix/nix-apfs-compress-backfill`, or orphaned workspaces manually. See [recovery](../SECURITY.md).

## Measurement

Output is JSON Lines. `analyze` with no arguments inventories the Store and [known cache roots](../nix_apfs_compress/insight.py); pass disjoint directories to narrow the scan. It reads metadata, not payloads. Hard links count once across roots, attributed to the first root. `compressed_logical_bytes / logical_bytes` is byte coverage. Allocation uses `st_blocks × 512`. Private/shared extent accounting excludes compressed files because APFS may report zero private bytes for a compressed resource fork. Hard-link bytes overlap these categories. Errors make the report partial.

`candidate_ceiling_bytes` is **input allocation**, not predicted savings: eligible size, single link, private blocks, no special flags or holes. Age, metadata, permissions, compressibility and policy checks can reduce it substantially. `preview` measures an uncompressed disposable import, not incremental savings. Neither allocation differences nor Nix's logical deduplication totals equal free-space changes; never add them.

## Cold files outside Nix

```sh
nix-apfs-compress compact --profile development
nix-apfs-compress compact --profile cargo ./target --indexed --probe-metadata
nix-apfs-compress compact /path/to/cold-readonly-files
```

Only `--apply` replaces files. Stop writers first. The default is 30 days since modification, read-only files and at least 10% block savings. The development profile includes writable Cargo registry sources, Rustup toolchains, uv archives/Python installations and VS Code extensions. Go modules and selected Nix caches are read-only candidates; SQLite state is outside the selected roots. The profile skips roots with visible open files at the activity check. Go parent permission changes require explicit `--unlock-parents`. The separate [Cargo profile](cargo.md) selects tagged build artifacts cold for seven days and checks build locks.

Use `--cache` only for a stopped, disposable cache. Estimates encode in memory. `--indexed` writes a disposable user-side SQLite memo; `--probe-metadata` creates temporary files to check eligibility without replacing originals. `saved_bytes` is estimated unless applying. Actual replacements are independently decoded and SHA-256 checked. The tool refuses unsafe metadata, shared extents and hard links. See [limitations](../SECURITY.md) before applying.
