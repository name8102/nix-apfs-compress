# nix-apfs-compress

**Use less disk space for `/nix/store` on macOS.** Nix writes packages with native APFS compression. macOS decompresses files as you read or run them. Your Nix commands and Store paths stay the same, with no scheduled scans.

**69.7% less disk space** in our [test with jq, ripgrep, Nix and their dependencies](docs/benchmarks.md#rc4-results): 130.0 MiB → 39.4 MiB across 61 Store paths. Importing them from a local cache took 0.88 s instead of 0.49 s. Median warm startup times differed by less than 0.1 ms for each tool.

[中文说明](README.zh-CN.md) · [How it works](docs/benchmarks.md#path-through-the-system) · [Benchmarks](docs/benchmarks.md) · [Maintenance](docs/usage.md)

## APFS Compact for Mac

**[APFS Compact 0.5.2 · Preview](https://github.com/name8102/nix-apfs-compress/releases/tag/apfs-compact-v0.5.2)** · [Desktop guide](desktop/README.md) · [中文指南](desktop/README.zh-CN.md)

> Tested on macOS 27.0.1. macOS 15 verification is pending. Try an exported copy first.

See how much space apps and folders already save, select several items to compress, then check how much is still compressed after an update. The standalone app needs **Apple silicon and macOS 14.4+**, not Nix. Its interface is in Simplified Chinese.

The ZIP is ad hoc signed, not notarized. You can also [build locally](desktop/README.md#build-and-try). It replaces eligible apps you own and sends the originals to Trash. The ZIP has no administrator worker; root-owned apps are export-only. The Nix Store is read-only in the GUI. The instructions below are for the separate Nix tools.

## Try it on one package

Build the CLI and let it compress a temporary copy of itself. No clone, sudo or daemon change required.

```sh
pkg=$(nix build github:name8102/nix-apfs-compress --no-link --print-out-paths)
"$pkg/bin/nix-apfs-compress" preview "$pkg"
```

The last line reports `saved_bytes` and `verified`. To try a package you use, replace the last `"$pkg"` with its full Store path. The preview starts from an uncompressed copy and leaves the installed package alone.

## nix-darwin

**1. Add the input** to your host's `flake.nix`:

```nix
inputs.nix-apfs-compress.url = "github:name8102/nix-apfs-compress";
```

**2. Enable compression** in your existing `darwinSystem` modules list. If needed, bind `inputs` with `outputs = inputs@{ ... }:`. If you already set `nix.package`, update that setting in place.

```nix
modules = [
  # Keep your existing modules here.
  inputs.nix-apfs-compress.darwinModules.default
  ({ pkgs, ... }: {
    nix.package = pkgs.nixVersions.nix_2_35;
    services.nix-apfs-compress.enable = true;
  })
];
```

**3. Switch and verify.** Replace `HOST` with your Darwin configuration name. The module changes the system daemon; keep a working generation for rollback.

```sh
darwin-rebuild switch --sudo --flake .#HOST
nix-apfs-compress doctor
```

Check that `NIX_APFS_NAR` and `NIX_APFS_RELINK` are both `true` under `flags`. The module uses the official nixpkgs Nix 2.35.x package. If the daemon is incompatible, it installs only the CLI and prints a warning.

**New packages are now compressed automatically.** Nix compresses downloads as it unpacks them. Local build outputs are compressed after the builder exits. Nix reads the stored contents back and verifies them before registration. The module does not rewrite existing packages.

## Already have a large Store?

Start with `nix-apfs-compress analyze /nix/store` for a read-only inventory. To compress existing packages and then deduplicate identical files, run this once using the system installation:

```sh
sudo /run/current-system/sw/bin/nix-apfs-compress backfill --optimise
```

For a small first batch, replace `--optimise` with `--limit 20`. To deduplicate future imports too, set `services.nix-apfs-compress.autoOptimise = true;` and switch again. See [existing hard links and recovery](docs/usage.md#existing-stores).

## Development caches

On one Mac, compressing older development files saved **23.09 GiB (58.7%)** without clearing the caches. Rust build artifacts accounted for 18.59 GiB of that.

| Files tested | Before (GiB) | After (GiB) | Saved (GiB) | Reduction |
| --- | ---: | ---: | ---: | ---: |
| Rust build artifacts (`target`) | 32.44 | 13.85 | 18.59 | 57.3% |
| Rustup toolchains | 3.04 | 1.08 | 1.96 | 64.5% |
| Go modules | 1.77 | 0.65 | 1.11 | 63.1% |
| Cargo registry sources | 1.26 | 0.36 | 0.90 | 71.1% |
| uv cache and Python installs | 0.82 | 0.29 | 0.53 | 64.9% |
| **Total** | **39.33** | **16.24** | **23.09** | **58.7%** |

These are [actual compression runs](docs/benchmarks.md#development-caches). Percentages use the space allocated to files tested, not entire directories.

Estimate savings for known caches or a specific Cargo project:

```sh
nix-apfs-compress compact --profile development
nix-apfs-compress compact --profile cargo ./target
```

Stop writers before adding `--apply` to replace files. [Cache selection and safe use](docs/usage.md#cold-files-outside-nix) · [Cargo build timings](docs/cargo.md#实际构建)

[Upgrade and rollback](docs/release.md#upgrade-and-recovery) · [Safety](SECURITY.md) · [Contributing](CONTRIBUTING.md) · [MIT and Nix licensing](NOTICE.md)

*Development environment: Apple M4 Pro, macOS 27.0.1, 4 KiB APFS, multi-user Nix 2.35.6+1 with flakes and nix-darwin.*
