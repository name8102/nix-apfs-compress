# APFS Compact for macOS

A standalone, local SwiftUI app. The UI is in Simplified Chinese. It uses the
same encoder and checked cold-file exchange as the CLI. No daemon, login
item, Python or network service is required at runtime. An optional one-shot
worker handles certain administrator-owned apps. The Nix Store is
**analysis only**. There is no Steam game or Workshop integration.

## Build and try

On an Apple Silicon Mac with Xcode Command Line Tools and a macOS 14+ SDK:

```sh
desktop/build.sh test
desktop/build.sh
open "build/desktop/APFS Compact.app"
```

Builds are for local use, not notarized for distribution.
The smoke test constructs a disposable directory and signed application on
the local 4 KiB APFS volume. It checks writable opens, busy files, hard links,
changed files, nested bundles, receipt round trips, signature verification,
launch, refusal to overwrite an existing export, occupied app rejection,
both exchange boundaries, rollback identity, and preservation of ACLs and
extended attributes. It exercises status-time changes with and without real
changes to bytes or labels, including writes with the original mtime restored.
It tests passive resource reads and conflicting memory mappings without
requesting administrator access.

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
dialog already configured for `sudo` (e.g. Touch ID). After a successful
preview, **授权并压缩** uses a fresh `sudo -k` invocation on a private terminal.
A terminal password prompt, cancellation or timeout stops the attempt. It
does not change PAM or install a sudoers rule.
The worker receives one app name and its volume, wrapper and Contents
identities, not a file plan or arbitrary paths. It checks eligibility again,
clones into a root-private directory on the same volume, and independently
compresses and validates the clone. It only exchanges `Contents`.

macOS **Privacy & Security → App Management** is independent of administrator
authentication. If macOS blocks the exchange, allow APFS Compact there,
relaunch and retry. This setting persists until revoked and an ad hoc rebuild
may require a new grant. It does not grant administrator privileges.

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
  permission policy does not apply to application compression or analysis-only
  estimates. The threshold is 10% per file. Estimates are not promises:
  the filesystem can allocate more blocks, labels can prevent replacement,
  and snapshots or clones can retain storage.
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
  and its helpers first. The app checks occupancy, runs a trial automatically
  if needed, and prepares a sibling APFS clone. It checks signatures and
  compares every file, symlink, owner, group, mode, ACL and visible attribute
  before swapping the two directories at the original path. Quarantine and
  MAC labels must match. macOS can assign a different provenance token to
  newly created files; the tool never fabricates one or accepts loss of an
  existing token. It does not re-sign the program. File identities change:
  some bookmarks or grants may need renewal. Ordinary replacement requires
  a user-owned bundle with a writable parent. macOS may ask for App Management
  access.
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
- After rechecking the published application, the original goes to Trash.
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
