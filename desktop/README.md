# APFS Compact for macOS

A standalone, local SwiftUI app. The UI is in Simplified Chinese. It uses the
same encoder and checked cold-file exchange as the CLI, with no Nix daemon,
Python, login item, privileged helper or network service. The Nix Store is
**analysis only**. There is no Steam game or Workshop integration.

## Build and try

On an Apple Silicon Mac with Xcode Command Line Tools and a macOS 14+ SDK:

```sh
desktop/build.sh test
desktop/build.sh
open "build/desktop/APFS Compact.app"
```

The build is ad hoc signed for local use, not notarized for distribution.
The smoke test constructs a disposable directory and signed application on
the local 4 KiB APFS volume. It checks writable opens, busy files, hard links,
changed files, nested bundles, receipt round trips, signature verification,
launch and refusal to overwrite an existing destination.

## What each action means

- **应用程序** inventories the immediate application bundles in the system
  and user Applications folders. **开发工具** lists known package and tool
  directories. Press **⌘O** or drag in a folder to inspect another tree.
  The initial walk reads metadata, not the contents of every candidate.
  Select a large child in the inspector to open it separately.
- **只读试压** (⌘R) actually encodes eligible files in memory. The default
  for arbitrary folders is files without write bits, idle for at least 30
  days, measured from the latest birth, modification or status change.
  Development targets also allow writable files by default. The age and
  permission policy does not apply to application exports or analysis-only
  estimates. The threshold is 10% per file. Estimates are not promises:
  the filesystem can allocate more blocks, labels can prevent replacement,
  and snapshots or clones can retain storage.
- **查看近期变化** replays up to 14 days of FSEvents for one directory on
  demand, falling back to shorter windows. A missing or interrupted stream
  is unknown. Counts can overlap or be coalesced; clone-only events aren't
  counted as modifications. **检查当前占用** is a single snapshot of the
  current user's open paths, not a trace. Neither proves a file is read-only.
  Cask links and package receipts are provenance hints, not continuous history.
- **创建压缩副本** makes a full private copy of a signed application on the
  same APFS volume. Allow room for that copy plus a staged file. The OS
  assigns origin metadata during copying. Only the private copy is compacted;
  each replacement is read back, and the application signature is checked
  before copying and again before exclusive publication. The app does not
  re-sign, launch, remove or replace an installation. Keeping both uses
  **more** total space. A valid signature alone does not establish that the
  program is trusted or will work from another location.
- **压缩** replaces eligible ordinary files **in place**, one verified file at
  a time. Stop writers first. Don't use live databases, sync roots or
  irreplaceable data. Busy checks are advisory. A failed or interrupted job
  can leave earlier replacements in place. See [safety and recovery](../SECURITY.md).
  A hidden `.apfs-export-*` is private copy staging, not the installed app.
- **压缩记录 → 复查留存** rechecks compressed flags, file identities,
  modification times, sizes and allocated blocks against that operation.
  An unmatched file is unconfirmed, not necessarily decompressed. Records
  are binary property lists under
  `~/Library/Application Support/APFS Compact/Receipts/`; they contain
  the root path and per-file identifiers and measurements, not file contents.
  Removing a record does not change compressed files. The in-memory allowlist
  never comes from these records.
