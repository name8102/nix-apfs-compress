# Development and release checks

## APFS Compact

The desktop app has its own [version and deployment target](desktop/Info.plist).
Do not bump the Nix/CLI version for a desktop-only release.

1. Run `desktop/build.sh test` on an Apple silicon Mac with 4 KiB APFS and
   recent Command Line Tools. Check a narrow window, a multi-selection and
   a disposable app exchange. No administrator privileges are needed.
2. Update the app version and build number, [changes](CHANGELOG.md), download
   links and [English](desktop/README.md) and [Chinese](desktop/README.zh-CN.md)
   guides. Commit, then run `desktop/release.sh` from a clean checkout.
   It builds a Git archive with no personal signing pin, embeds the source
   commit, verifies the **extracted** ZIP and writes the ZIP and `SHA256SUMS`
   to `dist/desktop/$(git rev-parse HEAD)/`. Never upload `build/desktop`,
   a local administrator build, a certificate or a worker.
3. Review the diff, run `gitleaks git --redact --log-opts=--all` and check
   the **APFS Compact** workflow on the release commit. It runs tests and
   packaging only, never publishes. With maintainer approval, tag that
   commit `apfs-compact-v<version>` and publish the two matching files.
   State the signing and worker limitations. Download both again and run
   `shasum -a 256 -c SHA256SUMS` in an empty download directory.

## Nix and CLI

Use an unprivileged Apple Silicon Mac, APFS, Xcode Command Line Tools and
multi-user Nix with flakes enabled. The lock file pins nixpkgs and nix-darwin.
Do not use a production Store as a test target.

```sh
nix flake check --no-update-lock-file
nix develop -c sh native/ci.sh
nix develop -c python3 native/enospc.py
nix develop -c sh native/validate35.sh --bench
```

The flake builds the CLI, daemon and two minimal Darwin systems. It checks
the installed launchd plists, the opt-in and unsupported-package cases, and
regenerates the upstream patch byte for byte. When changing shared headers
or upstream versions, run `nix build .#upstream` followed by
`python3 native/patch35.py result`, inspect the diff and run all checks.
Never relax signature, metadata or readback checks to improve coverage.

The local CI script lints, scans Git history, exercises thread/address/UB
sanitizers and round trips, then runs the isolated Store, cold tree, race,
fault, signed-cache and recovery tests. The production Store supplies
read-only fixture inputs. The space test mounts and detaches its own bounded
128 MiB APFS image. The benchmark writes local logs below `build/nix35/`;
do not commit them. The [report](native/report35.py) checks comparability
and flags allocation above 60% of stock or times above 3× local / 2× daemon.
Investigate on an idle machine rather than treating noisy timing as proof.
For a daemon change, use the [paired benchmark](docs/benchmarks.md#why-eight-clients-can-look-slow)
with a previous patched build as baseline. Check the disjoint as well as the
overlapping workload; identical client requests do not imply concurrent encodes.

For a host already running nix-darwin, optionally run
`nix develop -c sh native/validate35.sh --system /path/to/built-system`
to check the expected plist change and rehearse stock → patched → stock →
patched in the GUI launchd domain. This requires a logged-in session.
Do not use `--cross-uid` without permission: it submits a real system build.

### Nix and CLI candidate checklist

1. Review the complete history, author metadata, issue templates and
   [licensing split](NOTICE.md). Scan with `gitleaks git --redact --log-opts=--all`.
   Secret scanning does not rule out personal information.
2. From a clean checkout run the checks above. Verify enable, disable,
   migration and rollback; record hardware, OS, version and performance.
3. Update [version](pyproject.toml) and [changes](CHANGELOG.md). From the
   committed tree run `nix develop -c sh native/release.sh` after the
   flake checks have populated the local Nix store. It checks the extracted
   source flake offline, then builds and re-extracts the CLI for a real APFS
   round trip. Only distribute the three files in
   `dist/release/$(git rev-parse HEAD)/` from one build; do not mix machines
   or revisions. A rerun compares against existing files instead of quietly
   overwriting them. See [candidate notes](docs/release.md). Never include
   a patched Nix binary in the standalone archive.
4. PRs run Darwin checks. Manual workflow dispatch additionally uploads
   short-lived artifacts, not a GitHub Release. Confirm hosted-runner
   results, the private report channel, consent to expose history and the
   distribution/signing decision before any public launch. Changing visibility,
   tagging and publishing each require a separate maintainer decision.
