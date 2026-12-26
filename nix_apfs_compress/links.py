"""Re-encode a Nix .links anchor once, leaving all live links untouched.

Only the upstream optimiser may re-link Store members. Until it runs, either
inode is a valid representation of the same single-file NAR, even after a crash.
"""

import os
import re
import stat
import subprocess

from . import apfs
from .permissions import trusted_node, validate_member
from .store import Busy, Invalid, lock, owned_dir

KEY = re.compile("[01][0-9abcdfghijklmnpqrsvwxyz]{51}")


def candidates(store, links, all_sizes):
    # Snapshot names before replacing entries. Neither a path nor its inode is
    # pinned by this list; recheck before publishing under the shared GC lock.
    for name in os.listdir(links):
        if not KEY.fullmatch(name):
            continue
        path = links / name
        try:
            st = path.lstat()
            if (
                not stat.S_ISREG(st.st_mode)
                or st.st_nlink < 2
                or not apfs.candidate(st)
                or (not all_sizes and not 4096 < st.st_size < 16384)
                or st.st_uid != os.geteuid()
                or stat.S_IMODE(st.st_mode) not in (0o444, 0o555)
                or st.st_mtime_ns != 1_000_000_000
            ):
                continue
            if store.system:
                validate_member(path, st, indexed=True)
            yield path, st
        except (FileNotFoundError, apfs.Skip):
            continue


def publish(w, batch, folder):
    selected = []
    for path, st in batch:
        try:
            apfs.clone(path, folder / path.name)
        except FileNotFoundError:
            continue
        selected.append((path, st))
    if not selected:
        return 0, 0
    apfs.encode(folder.parent, w.policy, w.lease)
    ready = []
    for path, st in selected:
        target = folder / path.name
        out = target.lstat()
        if not out.st_flags & apfs.COMPRESSED:
            continue
        if (
            not stat.S_ISREG(out.st_mode)
            or out.st_nlink != 1
            or out.st_mode != st.st_mode
            or (out.st_uid, out.st_gid) != (st.st_uid, st.st_gid)
            or out.st_size != st.st_size
            or out.st_blocks >= st.st_blocks
        ):
            raise Invalid("Inconsistent private link candidate")
        os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns))
        if w.store.system:
            validate_member(target, target.lstat())
        ready.append((path, st, target, (st.st_blocks - out.st_blocks) * 512))
    if not ready:
        return 0, 0
    hashes = apfs.run_tool(
        [apfs.DEFAULT_BIN / "nix-hash", "--type", "sha256", "--base32", *(r[2] for r in ready)],
        folder.parent,
        w.lease,
    )
    if hashes.decode("ascii").splitlines() != [r[0].name for r in ready]:
        raise Invalid("Refusing to publish: compressed NAR does not match its .links key")

    if not w.state.get("relink"):
        w.state.put("relink", True)
    count = saved = 0
    with lock(w.store.var / "gc.lock", shared=True):
        for path, st, target, gain in ready:
            try:
                now = path.lstat()
            except FileNotFoundError:
                continue
            if (
                not os.path.samestat(st, now)
                or st.st_ctime_ns != now.st_ctime_ns
                or now.st_nlink < 2
            ):
                continue
            # Never write through a hard link. The old inode remains available
            # to every existing reader until Nix independently matches it.
            os.replace(target, path)
            count += 1
            saved += gain
    return count, saved


def repack(w, *, all_sizes=False, limit=None):
    links = w.store.dir / ".links"
    if w.store.system:
        trusted_node(links)
        daemon = subprocess.run(
            ["/bin/launchctl", "print", "system/org.nixos.nix-daemon"],
            capture_output=True,
        )
        if daemon.returncode or b"NIX_APFS_RELINK => 1" not in daemon.stdout:
            raise Invalid("Activate the matching APFS daemon before replacing indexed files")
        from .backfill import SLOTS

        if w.state.get("txn") or any(w.state.get(f"txn-{i}") for i in range(SLOTS)):
            raise Busy("Finish interrupted backfill before repacking the index")
    else:
        owned_dir(links)
    work = w.work / "repack"
    work.mkdir(mode=0o700, exist_ok=True)
    owned_dir(work, private=True)
    folder = work / "candidate"
    apfs.remove_private(work / "encoding")
    apfs.remove_private(folder)
    if w.state.get("relink"):
        # Finish an interrupted publish before scanning. Retrying is idempotent.
        w.store.optimise(w.lease)
        w.state.put("relink", False)
    checked = packed = potential = 0
    items = iter(candidates(w.store, links, all_sizes))
    while not limit or checked < limit:
        batch = []
        size = 0
        while len(batch) < 128 and size < 64 << 20 and (not limit or checked < limit):
            pair = next(items, None)
            if not pair:
                break
            batch.append(pair)
            size += pair[1].st_size
            checked += 1
        if not batch:
            break
        folder.mkdir(mode=0o700)
        try:
            count, saving = publish(w, batch, folder)
        finally:
            apfs.remove_private(folder)
            apfs.remove_private(work / "encoding")
        packed += count
        potential += saving
        yield dict(checked=checked, anchors=packed, potential_bytes=potential)
    if w.state.get("relink"):
        yield dict(phase="optimise", status="started")
        w.store.optimise(w.lease)
        w.state.put("relink", False)
    yield dict(status="complete", checked=checked, anchors=packed, potential_bytes=potential)
