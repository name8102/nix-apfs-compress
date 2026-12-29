# APFS Compact for macOS

[中文指南](README.zh-CN.md) · [Preview 0.5.2](https://github.com/name8102/nix-apfs-compress/releases/tag/apfs-compact-v0.5.2) · [Recovery](#interrupted-application-exchanges)

> **Compatibility:** 14.4 is the build target. Tested locally on macOS 27.0.1; an earlier macOS 15 test stopped unexpectedly and a rerun is pending. Start with an exported copy or a disposable folder.

See what's compressed, compact apps and infrequently changed files, and
recheck savings after normal use. macOS reads compressed files directly.
The interface is in Simplified Chinese. No Nix, Python, login item or
network service is required. The Nix Store is **analysis only**.
There is no Steam game or Workshop integration.

## Download and install

**Apple silicon · macOS 14.4 or later · 4 KiB APFS for writes.**
Download `APFS-Compact-0.5.2-arm64.zip` and `SHA256SUMS` from the
[same release](https://github.com/name8102/nix-apfs-compress/releases/tag/apfs-compact-v0.5.2).
In the download directory run:

```sh
shasum -a 256 -c SHA256SUMS
```

Expect `APFS-Compact-0.5.2-arm64.zip: OK`. Unzip and move **APFS Compact.app**
to Applications. The ZIP is ad hoc signed, **not** Developer ID signed or
notarized. If macOS blocks it, [build from source](#build-and-try).
The ZIP has **no administrator worker**: root-owned apps can be analyzed
or exported, not replaced. For that capability use the
[local admin build](#enabling-one-time-authorization) instead.

To upgrade, finish the queue, quit and replace only APFS Compact.app.
Keep the same build type and signing identity if you already use a local
admin build. The ZIP does not carry your local privileges or signing identity.
Receipts and settings live outside the bundle.

## First run

1. Review current usage in **应用程序** or press **⌘O** to add a folder.
   Scanning does not start compression. **已节省** is an estimate of
   existing savings, not how much more can be saved.
2. Quit the target app and its helpers. Select **压缩应用…** to review the
   replacement, or **导出压缩副本…** to keep the original in place.
   A successful replacement moves the original to Trash. Test the new app
   before discarding its original. For folders, stop writers and back up
   anything important: files are replaced individually, not moved to Trash.
3. Use **压缩记录 → 复查留存** to see how much of that operation still holds.
   In a narrow window, details move below the list and the percentage may
   appear under **已节省**.

## Build and try

On an Apple silicon Mac with recent Xcode Command
Line Tools, build the release tag (or start from the release's source ZIP):

```sh
git clone --branch apfs-compact-v0.5.2 --depth 1 https://github.com/name8102/nix-apfs-compress.git
cd nix-apfs-compress
desktop/build.sh
open "build/desktop/APFS Compact.app"
```

With an extracted source ZIP, skip the clone and run the last two commands
from the extracted root. Local builds are not notarized.

The optional `desktop/build.sh test` constructs a disposable directory and signed application on
the local 4 KiB APFS volume. It checks writable opens, busy files, hard links,
changed files, nested bundles, receipt round trips, signature verification,
launch, refusal to overwrite an existing export, occupied app rejection,
both exchange boundaries, rollback identity, and preservation of ACLs and
extended attributes. It exercises status-time changes with and without real
changes to bytes or labels, including writes with the original mtime restored.
It tests passive resource reads, conflicting memory mappings, live savings,
parallel copy cancellation, changed leaves, and batch failure isolation
without requesting administrator access. It also resizes an offscreen workspace
from 1230 to 600 points and back, checking pane bounds and selection.

### Keeping App Management access across updates

By default local builds use ad hoc signing, so a rebuild may invalidate the
previous App Management grant. To retain a stable identity, select an existing
code signing identity from `security find-identity -p codesigning`. Write just
its 40-digit certificate fingerprint to
`${XDG_CONFIG_HOME:-$HOME/.config}/apfs-compact/macos-signing.sha1`.
Keep the private key in Keychain. A local self-signed code signing identity
is sufficient; do not change system trust settings. Both the app and worker
are signed and checked against their distinct identifiers and the pinned
certificate. An invalid pin or unavailable identity fails the build.

When migrating from an ad hoc build, remove the stale APFS Compact entry in
App Management and add the installed app again. Check `codesign -dr -` on the
app: the designated requirement should identify the app and certificate,
not a particular build's CDHash. See [Apple TN3127](https://developer.apple.com/documentation/technotes/tn3127-inside-code-signing-requirements).

### Enabling one-time authorization

On a multi-user Nix installation, use `desktop/build.sh admin` instead of
the plain build. This adds the separately compiled worker to the read-only
Store and keeps a GC root in `~/Library/Application Support/APFS Compact/Tools/`.
The GUI pins the exact Store path and SHA-256. The plain build looks only for
a separately provisioned matching binary at
`/Library/PrivilegedHelperTools/io.github.name8102.APFSCompact.once`.
Without a trusted, root-owned binary the action is export only. Never run the
GUI or a helper in a writable build directory as root.

This option requires local administrator access and a system authorization
dialog already configured for `sudo` (e.g. Touch ID). **授权并压缩** uses a fresh
`sudo -k` invocation on a private terminal as soon as you confirm.
A terminal password prompt, cancellation or timeout stops the attempt. It
does not change PAM or install a sudoers rule.
The worker starts with a fixed list of app names and their volume, wrapper
and Contents identities, not file plans or arbitrary paths. After authorization
the GUI can only advance through that list or close the session. For each app,
the worker checks eligibility again, clones into a root-private directory on
the same volume, and validates the compressed clone. It only exchanges `Contents`.

macOS **Privacy & Security → App Management** is independent of administrator
authentication. If macOS blocks the exchange, allow APFS Compact there,
relaunch and retry. This setting persists until revoked and an ad hoc rebuild
may require a new grant. It does not grant administrator privileges.

## Reading the numbers

**已压缩** means at least one regular file currently has the compression flag.
The inspector shows the file count, not a claim that every file benefits.
**已节省** measures the current footprint, not a prediction. For each compressed
file the app rounds its logical size up to the volume's allocation block
and subtracts its current allocated bytes, with a floor of zero. Ordinary
sparse files don't contribute. Hard links count once per tree. Estimates do
not account for physical sharing across clones, snapshots, Trash or separate
trees.

The percentage is total savings divided by (current allocation + savings)
for the **whole** item. Filtered lists and selections use the same weighted
calculation, not an average of percentages. Unscanned items are excluded;
overlapping roots are counted at the outermost scanned level. Press **⌘R**
to refresh selected items. History measures individual operations at write
time; allocations may change afterwards. Past receipts are not summed to
estimate today's savings.

## Working in batches

Use ⌘/⇧ to select multiple rows, or filter and choose **全选**. **批量压缩…**
shows the exact queue, exclusions and directory policies before one
confirmation. If the queue includes administrator-owned apps, authorization
happens once, **before the first item**, including user-owned apps or folders.
Cancellation or timeout leaves the whole queue untouched. The worker exits
when finished or stopped. A queue without admin work never prompts.
Multi-selection skips apps already marked **已压缩**, even if only some files
are compressed. Select one app to retry it. Directories still process eligible
uncompressed files. Overlapping writable roots must be selected separately.
Items are processed in order. An occupied app doesn't block independent items. Denied authorization,
an unresolved recovery or a partial write stops the queue. **当前项完成后停止**
leaves completed items intact. **批量结果** shows per-item outcomes.

## What each action means

- **应用程序** inventories the immediate application bundles in the system
  and user Applications folders. **开发工具** lists known package and tool
  directories. Press **⌘O** or drag in a folder to inspect another tree.
  The initial walk reads metadata, not the contents of every candidate.
  Select a large child in the inspector to open it separately.
- The default for arbitrary folders is files without write bits, idle for at
  least 30 days, measured from the latest birth, modification or status change.
  Development targets also allow writable files by default. The age and
  write-bit policy does not apply to application compression. The desktop
  app prepares a metadata-only list and encodes files during the actual
  operation. It keeps only verified replacements saving at least 10% per file.
- **查看近期变化** replays up to 14 days of FSEvents for one directory on
  demand, falling back to shorter windows. A missing or interrupted stream
  is unknown. Counts can overlap or be coalesced; clone-only events aren't
  counted as modifications. **检查当前占用** is a single snapshot of the
  current user's open paths, not a trace. Neither proves a file is read-only.
  For app replacement, an external process merely reading a non-executable
  resource need not quit. For a mapped file (`lsof` reports both code and
  data as `txt`), the checker matches the volume and inode against the
  process's VM region metadata. Only verified read-only mappings without
  shared write potential pass. An app process, loaded code, a writable
  handle or an ambiguous use still blocks the operation. The worker repeats
  the occupancy check across users before cloning and before publishing.
  Cask links and package receipts are provenance hints, not continuous history.
- **压缩应用…** (or double-click a bundle) asks once. Quit the application
  and its helpers first. The app checks occupancy and prepares a sibling
  APFS clone for user-owned applications. It checks the original signature and
  compares every file, symlink, owner, group, mode, ACL and visible attribute
  before swapping the two directories at the original path. Quarantine and
  MAC labels must match. macOS can assign a different provenance token to
  newly created files; the tool never fabricates one or accepts loss of an
  existing token. It does not re-sign the program. File identities change:
  some bookmarks or grants may need renewal. Ordinary replacement requires
  a user-owned bundle with a writable parent. macOS may ask for App Management
  access.
- A valid signature must still pass strict verification after compression.
  For an entirely user-owned tree, a known pre-existing defect (e.g. an
  unsigned component, unsealed files or Finder metadata) need not prevent
  a byte-preserving replacement. [Signature checks](Signature.swift) compare
  the original and published status, including reported component and resource
  paths. A sideband failure also triggers a separate content check. Unknown
  errors stop the operation. The original status appears in results and new
  receipts; this neither repairs signatures nor establishes trust. Exports
  with such defects also require the full tree comparison before publication.
  The administrator worker never accepts this exception.
- The encoder checks the 10% saving threshold in memory before creating
  a per-file temporary clone or output file. It reuses the encoded bytes,
  retaining at most 192 MiB of multi-block output per large-file stream
  (at most two streams). Above that limit it finishes measuring and only
  re-encodes if the result qualifies. Actual disk allocation, including
  metadata, is checked again before publishing.
- Only files in a private app copy are encoded concurrently. Large files
  share a smaller concurrency limit because they already encode multiple
  blocks in parallel. For user-owned apps, original signature verification
  overlaps staging. Before exchange, the full tree comparison reads back
  every compressed file against the original, so there is no separate
  encoder readback or signature check on the staged replacement. Exports
  retain both checks; in-place folder writes retain the readback.
- **需要管理员授权** is a separate, optional path for third-party Developer ID
  bundles directly under `/Applications`. It requires a valid deep signature
  on all architectures, only `Contents` in the wrapper, uniform `root:wheel`
  ownership, no extended ACLs, hard-linked files, set-ID bits or world-writable
  files/directories, and a private same-volume Trash. Use **导出压缩副本…**
  for unsupported installations or if Touch ID isn't available.
- Exchanging an entire bundle can cause macOS to change its root MAC label.
  For labelled roots the app therefore swaps only the `Contents` directories,
  and only if each wrapper contains exactly that directory. The installed
  wrapper keeps its identity; the complete app in Trash has the cloned
  wrapper and the **original** `Contents`. Neither label is rewritten by the
  tool. The journal and receipt also identify the exchanged directories.
- A status-time change before the exchange stops the operation. After the
  exchange, if only a status time changed, the app checks the affected
  entry's bytes or link target and ACLs and attributes against digests
  recorded during comparison. A changed security label is not ignored.
- After the swap, the new app is visible at its installation path while
  signature verification runs alongside the file checks on both trees for
  valid signatures. For pre-existing defects the file checks run last.
  Keep the app closed until both checks finish. Only if both pass and the
  identities still match does the original go to Trash.
  **Space is not reclaimed while Trash still holds the original blocks.**
  Launch and check the compressed app before discarding its old version.
  To restore, quit the app, move the compressed bundle aside, and drag the
  original out of Trash to the installation path. Do not rely on Finder's
  Put Back: the immediate source of the trash move was a staging directory.
  Restoring an administrator-owned app may require authorization. Keep
  its ownership and permissions intact.
- **… → 导出压缩副本…** keeps the original in place and asks for a same-volume
  destination. Allow room for a full copy. It never overwrites an existing
  export. Keeping both copies uses more total space.
- **压缩** replaces eligible ordinary files **in place**, one verified file at
  a time. Stop writers first. Don't use live databases, sync roots or
  irreplaceable data. Busy checks are advisory. A failed or interrupted job
  can leave earlier replacements in place. See [safety and recovery](../SECURITY.md).
  A hidden `.apfs-export-*` is private copy staging, not the installed app.
- **压缩记录 → 复查留存** rechecks compressed flags, file identities,
  modification times, sizes and allocated blocks against that operation.
  A still-compressed file with fewer blocks than recorded retains credit
  for the original saving only. An unmatched file is unconfirmed, not
  necessarily decompressed. Records
  are binary property lists under
  `~/Library/Application Support/APFS Compact/Receipts/`; they contain
  the root path and per-file identifiers and measurements, not file contents.
  Removing a record does not change compressed files. The in-memory allowlist
  never comes from these records.

## Interrupted application exchanges

The directory exchange is atomic, but the signature recheck and Trash move
are separate operations. If a post-swap check or Trash fails, the app attempts
to swap back only while both identities match. If identities are uncertain,
preserve both paths. A sibling `.apfs-exchange-*` can hold the **only original**.
On restart the app reports unresolved pairs with a surviving backup. Use
Finder's Go to Folder to inspect them before any manual cleanup. Entries in
`~/Library/Application Support/APFS Compact/Exchanges/` identify both paths
and inodes; they are advisory and never trigger automatic deletion or replay.

One-time administrator exchanges use `/private/var/tmp/.apfs-exchange-XXXXXXXX`
instead of a sibling folder. It is private to root. After an interruption,
have an administrator compare the installation, staging and Trash before
moving anything. The worker's `exchange.txt` records the source path, device,
installed and staged wrapper inodes, then original and compressed `Contents`
inodes, one line per group. Follow the original **Contents** identity, not
the wrapper's name. A missing GUI receipt does not imply a failed exchange.
