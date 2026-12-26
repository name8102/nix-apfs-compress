# Development and release checks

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

## Candidate checklist

1. Review the complete history, author metadata, issue templates and
   [licensing split](NOTICE.md). Scan with `gitleaks git --redact --log-opts=--all`.
   Secret scanning does not rule out personal information.
2. From a clean checkout run the checks above. Verify enable, disable,
   migration and rollback; record hardware, OS, version and performance.
3. Update [version](pyproject.toml) and [changes](CHANGELOG.md). From the
   committed tree run `nix develop -c sh native/release.sh`. Verify
   `(cd dist/release && shasum -a 256 -c SHA256SUMS)`, extract in a fresh
   directory and test the CLI and source flake. The archive is a development
   build, not a signed installer. Never include a patched Nix binary in it.
4. PRs run Darwin checks. Manual workflow dispatch additionally uploads
   short-lived artifacts, not a GitHub Release. Confirm hosted-runner
   results, the private report channel, consent to expose history and the
   distribution/signing decision before any public launch. Changing visibility,
   tagging and publishing each require a separate maintainer decision.
