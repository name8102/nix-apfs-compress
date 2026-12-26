"""CLI for catalogue inspection, isolated previews and compression workers."""

from __future__ import annotations

import argparse
import json
import os
import select
import sqlite3
import stat
import sys
import time
from contextlib import closing
from pathlib import Path

from . import VERSION, apfs, insight
from .engine import Policy, worker
from .lab import lab
from .store import Busy, Invalid, Store


def emit(**data):
    print(json.dumps(data, ensure_ascii=True, sort_keys=True), flush=True)


def positive(n):
    if int(n) < 1:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return int(n)


def parser():
    p = argparse.ArgumentParser(prog="nix-apfs-compress", description=__doc__)
    p.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    commands = p.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor", help="Show redacted platform and daemon diagnostics")
    analyze = commands.add_parser(
        "analyze", help="Count blocks once per inode without encoding or writing"
    )
    analyze.add_argument(
        "directories", nargs="*", type=Path, help="default: Store and known development caches"
    )
    for name, help_text in [
        ("plan", "List registered paths by NAR size, read only"),
        ("preview", "Measure on disposable copies of named packages"),
        ("run", "Process a batch in a private user-owned store"),
        ("watch", "Monitor a private store in the foreground"),
        ("recover", "Reconcile interrupted work in a private store"),
    ]:
        c = commands.add_parser(name, help=help_text)
        if name == "plan":
            c.add_argument("--root", type=Path, default=Path("/"))
            c.add_argument("--match", default="", help="substring in package name")
            c.add_argument("--limit", type=positive, default=10)
        elif name == "preview":
            c.add_argument(
                "packages", nargs="+", help="exact package names or full /nix/store paths"
            )
        else:
            c.add_argument(
                "--root", type=Path, required=True, help="private root of local?root=…"
            )
        if name in ("run", "watch", "preview"):
            c.add_argument(
                "--min-file",
                type=positive,
                default=1,
                help="skip individual files smaller than this many bytes",
            )
            c.add_argument(
                "--min-percent",
                type=int,
                default=10,
                help="minimum allocated block savings per file",
            )
        if name in ("run", "watch"):
            c.add_argument(
                "--new-only",
                action="store_true",
                help="persist a starting ID on first use, excluding existing paths",
            )
            c.add_argument("--limit", type=positive, help="maximum jobs per batch")
        if name == "watch":
            c.add_argument(
                "--poll", type=positive, default=15, help="idle poll interval in seconds"
            )
            c.add_argument(
                "--reconcile", type=positive, default=900, help="seconds between repair checks"
            )
    compact = commands.add_parser(
        "compact", help="Estimate APFS savings on cold files outside Nix; no writes by default"
    )
    compact.add_argument("directory", nargs="?", type=Path)
    compact.add_argument(
        "--min-days", type=int, help="minimum age in days (default 30; cargo: 7)"
    )
    compact.add_argument(
        "--profile",
        choices=["cargo", "development"],
        help="tagged Cargo target or known development caches (omit directory)",
    )
    compact.add_argument(
        "--indexed",
        action="store_true",
        help="memoize encoder outcomes in the user cache, even during estimates",
    )
    compact.add_argument("--min-percent", type=int, default=10)
    compact.add_argument("--limit", type=positive, help="maximum files to encode")
    compact.add_argument(
        "--cache",
        action="store_true",
        help="include writable files only in a quiescent, disposable cache",
    )
    mode = compact.add_mutually_exclusive_group()
    mode.add_argument(
        "--probe-metadata",
        action="store_true",
        help="create and discard empty staging files to check metadata; never replace sources",
    )
    mode.add_argument(
        "--apply",
        action="store_true",
        help="replace verified files in place; stop writers first",
    )
    compact.add_argument(
        "--unlock-parents",
        action="store_true",
        help="temporarily grant owner write on read-only subdirectories for atomic swaps",
    )
    links = commands.add_parser(
        "repack-links", help="Re-encode indexed 4097–16383 byte files, then let Nix relink"
    )
    links.add_argument("--all-sizes", action="store_true", help="include all eligible sizes")
    links.add_argument(
        "--limit", type=positive, help="bound candidates; relinking is store-wide"
    )
    backfill = commands.add_parser("backfill", help="Compress existing system paths once")
    targets = backfill.add_mutually_exclusive_group()
    targets.add_argument("--path", type=Path, help="only process this exact registered path")
    targets.add_argument(
        "--optimise",
        action="store_true",
        help="hard-link duplicates only after a complete successful system pass",
    )
    targets.add_argument("--limit", type=positive, help="maximum paths this pass")
    return p


def compact_index(root):
    # Version the memo independently of the Store migration policy. Change the
    # namespace when the codec, batch size or block accounting changes.
    directory = Path.home() / "Library/Caches/nix-apfs-compress"
    if directory.is_relative_to(root):
        raise Invalid("the index must be outside the selected tree")
    directory.mkdir(mode=0o700, exist_ok=True)
    st = directory.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077:
        raise Invalid("expected private compact index directory")
    st = root.lstat()
    path = directory / f"cold-v1-{st.st_dev}-{st.st_ino}.sqlite3"
    if os.path.lexists(path):
        st = path.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or st.st_nlink != 1:
            raise Invalid("unsafe compact index")
    return path


def compact(args):
    if sys.platform != "darwin" or os.geteuid() == 0:
        raise Invalid("compact requires an unprivileged macOS user")
    if args.profile == "development":
        if args.directory is not None or args.cache:
            raise Invalid("development selects its own directories and write policy")
        remaining = args.limit
        saved = processed = busy = 0
        active = insight.open_paths()
        for root, cache, unlock in insight.development(Path.home()):
            if insight.is_open(root, active):
                emit(directory=str(root), status="busy")
                busy += 1
                continue
            selected = argparse.Namespace(**vars(args))
            selected.directory = root
            selected.profile = None
            selected.cache = cache
            selected.unlock_parents = unlock and args.unlock_parents
            selected.limit = remaining
            row = compact_tree(selected)
            processed += 1
            saved += row["saved_bytes"]
            if remaining:
                remaining -= row["tested"]
                if remaining == 0:
                    break
        emit(
            summary={
                "directories": processed,
                "busy_directories": busy,
                "saved_bytes": saved,
                "applied": args.apply,
            }
        )
        return 75 if busy and args.apply else 0
    if args.directory is None:
        raise Invalid("select a directory or use --profile development")
    compact_tree(args)
    return 0


def compact_tree(args):
    root = Path(os.path.abspath(args.directory))
    if (
        root == Path.home()
        or root.is_relative_to("/nix")
        or root == Path("/")
        or any(part == ".git" or part.endswith(".app") for part in root.parts)
    ):
        raise Invalid("select an explicit directory outside the Nix Store")
    cargo = args.profile == "cargo"
    if cargo and (args.cache or args.unlock_parents):
        raise Invalid(
            "cargo already selects writable artifacts; no --cache or --unlock-parents"
        )
    days = args.min_days if args.min_days is not None else (7 if cargo else 30)
    if not 0 <= days <= 36500:
        raise Invalid("min-days must be between 0 and 36500")
    policy = Policy(min_percent=args.min_percent)
    now = int(time.time())
    command = [
        apfs.encoder(),
        "compact",
        root,
        "apply" if args.apply else "probe" if args.probe_metadata else "estimate",
        "cache" if args.cache or cargo else "readonly",
        str(now - 86400 * days),
        str(args.limit or 0),
        str(policy.min_percent),
        "unlock" if args.unlock_parents else "keep",
        args.profile or "generic",
        compact_index(root) if args.indexed else "",
    ]
    result = json.loads(apfs.run_tool(command, Path("/private/tmp")))
    emit(directory=str(root), **result)
    return result


def plan(args):
    items = Store(args.root).query()
    matches = sorted(
        (i for i in items if args.match in i.name[33:]), key=lambda i: i.size, reverse=True
    )
    for item in matches[: args.limit]:
        emit(path="/nix/store/" + item.name, nar_bytes=item.size, id=item.id)
    emit(registered=len(items), matched=len(matches))


def preview(names, policy):
    if sys.platform != "darwin" or os.geteuid() == 0:
        raise Invalid("Preview requires a non-root user on macOS")
    live = Store(Path("/"))
    items = live.query()
    chosen = {}
    for name in names:
        matches = [i for i in items if name in (i.name[33:], i.name, "/nix/store/" + i.name)]
        if not matches:
            raise Invalid(f"Package not found: {name}. Use plan --match to select a package")
        item = max(matches, key=lambda i: i.id)
        chosen[item.name] = item
    before = after = errors = compressed = 0
    with lab() as sandbox, worker(sandbox.store, policy) as w:
        for item in chosen.values():
            # --add is always addressed to the private root. Never run GC or repair on the source.
            src = live.dir / item.name
            if not (src.is_dir() and not src.is_symlink()) and not (
                src.is_file() and not src.is_symlink()
            ):
                raise Invalid(f"Unsupported preview input: {item.name}")
            copy = sandbox.add(src)
            if not copy or copy.hash != item.hash:
                raise Invalid(
                    f"Original registration does not match temporary copy: {item.name}"
                )
            w.state.discover(sandbox.store)
            result = w.process(copy)
            emit(**{**result, "path": item.name})
            if result["status"] == "compressed":
                compressed += 1
                before += result["before"]
                after += result["after"]
            elif result["status"] != "skipped":
                errors += 1
        sandbox.verify()
    emit(
        paths=len(chosen),
        compressed=compressed,
        errors=errors,
        compressed_before=before,
        compressed_after=after,
        saved_bytes=before - after,
        verified=True,
        temporary_store_removed=True,
    )
    return int(bool(errors))


def batch(w, full, limit, watching=False):
    return report(w.cycle(full=full, limit=limit, watch=watching))


def report(events):
    errors = deferred = 0
    for result in events:
        emit(**result)
        errors += result.get("status") == "error"
        deferred += result.get("status") == "deferred"
    return 1 if errors else 75 if deferred else 0


def watch(w, args):
    # Register before scanning. Even if events coalesce or arrive early, the timeout
    # checks for new registrations. A full pass catches same-ID replacements.
    fd = os.open(w.store.dir, os.O_EVTONLY)
    try:
        with closing(select.kqueue()) as kq:
            kq.control(
                [
                    select.kevent(
                        fd,
                        filter=select.KQ_FILTER_VNODE,
                        flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR,
                        fflags=select.KQ_NOTE_WRITE
                        | select.KQ_NOTE_DELETE
                        | select.KQ_NOTE_RENAME,
                    )
                ],
                0,
            )
            due = 0
            emit(watching=str(w.store.dir))
            while True:
                full = time.monotonic() >= due
                if full:
                    due = time.monotonic() + args.reconcile
                try:
                    batch(w, full, args.limit, watching=True)
                except Busy as exc:
                    emit(status="deferred", reason=str(exc))
                events = kq.control(None, 1, max(0, min(args.poll, due - time.monotonic())))
                if events:
                    if events[0].fflags & (select.KQ_NOTE_DELETE | select.KQ_NOTE_RENAME):
                        raise Invalid("Store moved; restart the worker")
                    time.sleep(0.25)
    finally:
        os.close(fd)


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if args.command == "doctor":
            emit(version=VERSION, **insight.doctor())
            return 0
        if args.command == "analyze":
            for row in insight.analyze(args.directories):
                emit(**row)
            return int(bool(row["total"].get("errors")))
        if args.command == "compact":
            return compact(args)
        if args.command == "repack-links":
            from .backfill import POLICY, SystemStore
            from .links import repack

            with worker(SystemStore(), POLICY) as w:
                for result in repack(w, all_sizes=args.all_sizes, limit=args.limit):
                    emit(**result)
            return 0
        if args.command == "backfill":
            from .backfill import POLICY, SystemStore, parallel_pass

            with worker(SystemStore(), POLICY) as w:
                status = report(parallel_pass(w, args.limit, path=args.path))
                if args.path is None:
                    summary = w.state.summary()
                    emit(summary=summary)
                    if args.optimise and not status:
                        if summary.get("pending"):
                            raise Busy("Compression still pending; not optimising")
                        emit(phase="optimise", status="started")
                        w.store.optimise(w.lease)
                        emit(phase="optimise", status="complete")
                return status
        if args.command == "plan":
            plan(args)
            return 0
        policy = Policy(getattr(args, "min_file", 1), getattr(args, "min_percent", 10))
        if args.command == "preview":
            return preview(args.packages, policy)
        with worker(Store(args.root), policy) as w:
            if args.command in ("run", "watch"):
                baseline = w.state.configure(w.store, args.new_only, vars(policy))
                if baseline:
                    emit(only_after_id=baseline["after"])
            if args.command == "watch":
                watch(w, args)
            elif args.command == "recover":
                emit(recovered=w.recover())
            else:
                status = batch(w, True, args.limit)
                emit(summary=w.state.summary())
                return status
        return 0
    except KeyboardInterrupt:
        return 130
    except (Invalid, Busy, OSError, sqlite3.Error, ValueError, RuntimeError) as e:
        print(f"nix-apfs-compress: {e}", file=sys.stderr)
        return 75 if isinstance(e, Busy) else 1
