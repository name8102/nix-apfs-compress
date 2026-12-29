# Safety and private reports

The maintained versions are APFS Compact 0.5.2 and the 0.9 Nix/CLI candidate.
If you suspect an integrity failure, contact the maintainer privately.
If you need a private channel, open an issue asking for one without
including details of the problem. GitHub issues are public.
In private, share the revision, macOS version and a disposable reproducer.
For Nix issues include redacted `doctor` output. For desktop issues include
the app version and build number, not unredacted receipts or exchange logs.
Never include tokens, full launchd environments, Nix configuration or key files.

## Boundaries

- The [desktop ZIP](desktop/README.md#download-and-install) is ad hoc signed
  and not notarized. Its checksum detects a mismatched download, not publisher
  identity. It contains no privileged worker. If macOS blocks it, build from
  reviewed source rather than weakening system protections.
- Compress only applications you already trust. A pre-existing signature
  defect may be preserved on a user-owned app; compression does not fix the
  defect or guarantee that the app will launch. Keep the original until tested.
- Keep normal Nix signature and trust policy. Only the system-installed Nix
  package is suitable for privileged Store maintenance. Do not run code from a writable
  checkout, an archive, or an unreviewed fork with sudo.
- The desktop app never needs to run as root. Its [optional one-shot worker](desktop/README.md#enabling-one-time-authorization)
  is a separate, pinned, root-owned executable restricted to a fixed list of
  signed applications in `/Applications`. It cannot accept additional targets
  after authorization and is not a general privileged file writer. Do not grant
  passwordless access or weaken file permissions to enable it.
- Backfill uses a private same-volume clone and journal. It checks permissions,
  NAR hashes and identities before replacing a registered path. Repacking an
  anchor and the subsequent Nix relink are separate steps. Do not delete the
  journal, hand-edit the Store, run concurrent maintenance or assume power-loss
  atomicity across APFS and SQLite.
- Cold compaction is per file, not a transaction over the tree. It changes
  inode, ctime and directory timestamps. Open-file snapshots, advisory locks
  and identity checks cannot stop a non-cooperating writer. Stop builds,
  editors and package managers. Do not select live databases, sync roots or
  irreplaceable files. Never strip ACLs, provenance, MAC labels or quarantine
  to make an estimate achievable.
- Explicit parent unlocking may leave owner-write permission after a crash.
  Inspect affected directories before resuming. A leftover `.apfs-compact-*`
  workspace can contain an original file; compare copies before cleanup.

## Recovery

For an interrupted desktop application exchange, do not delete hidden
`.apfs-exchange-*` directories. They may contain the only original.
See [desktop recovery](desktop/README.md#interrupted-application-exchanges).

Stop the affected operation. Preserve the failing output and free space
outside the affected tree. For Store jobs, retry the same command with the
same version to reconcile the journal. If integrity is uncertain, stop
maintenance, switch to a known-good daemon, and use
`nix store verify --no-trust /nix/store/HASH-name` to check contents against
the local registration. This is not a signature check. Restore damaged
objects from trusted substitutes or rebuild them; preserve evidence first.
After cold-file failures, inspect the original, regenerate disposable caches
or restore from a known-good backup. Tests cover process interruption and
a full disposable APFS volume, not sudden power loss or hardware failure.
