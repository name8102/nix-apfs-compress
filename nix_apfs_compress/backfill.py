"""One explicit system-store pass, independent of the retired launchd enrollment."""

import os
import stat
import subprocess
import sys
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from queue import SimpleQueue
from threading import Event, Lock

from . import apfs
from .engine import Policy, Worker
from .permissions import check_nix, check_work
from .store import Invalid, Store

POLICY = Policy()


class SystemStore(Store):
    system = True

    def __init__(self):
        if sys.platform != "darwin" or os.geteuid() != 0:
            raise Invalid("System backfill requires macOS administrator privileges")
        if not sys.flags.isolated or not sys.flags.no_site:
            raise Invalid("Run the zipapp with python3 -I -S")
        os.umask(0o077)
        super().__init__(Path("/"))
        self.work = self.var / "nix-apfs-compress-backfill"

    def prepare(self):
        check_nix(self)
        result = subprocess.run(
            ["/bin/launchctl", "print", "system/local.lix-apfs"],
            capture_output=True,
        )
        if result.returncode != 113:
            raise Invalid("Cannot confirm the old launchd job is unloaded")
        check_work(self, create=True)

    def optimise(self, lease):
        # Nix owns .links, GC coordination, Darwin exclusions and atomic relinking.
        result = subprocess.run(
            [apfs.DEFAULT_BIN / "nix-store", "--store", "daemon", "--optimise"],
            stdin=subprocess.DEVNULL,
            env=apfs.clean_env(self.work),
            pass_fds=(lease,),
        )
        if result.returncode:
            raise Invalid(f"Nix Store optimisation failed ({result.returncode})")

    def query(self, predicate="1", args=()):
        items = super().query(predicate, args)
        if predicate != "1":
            return items
        # Avoid queuing tens of thousands of single-file derivations which
        # cannot save a block. A directory can contain tiny inline candidates.
        selected = []
        for item in items:
            try:
                st = (self.dir / item.name).lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISDIR(st.st_mode) or (stat.S_ISREG(st.st_mode) and apfs.candidate(st)):
                selected.append(item)
        return selected


# Slot numbers are durable: recover all journals before redistributing pending jobs.
SLOTS = 6


class Group:
    """Requests arriving during a tool invocation share the next invocation."""

    def __init__(self, run):
        self.run = run
        self.pending = []
        self.guard = Lock()
        self.running = Lock()

    def __call__(self, path):
        result = Future()
        with self.guard:
            self.pending.append((path, result))
        with self.running:
            if not result.done():
                with self.guard:
                    batch, self.pending = self.pending, []
                try:
                    values = self.run([p for p, _ in batch])
                    if len(values) != len(batch):
                        raise Invalid("Incomplete batch response")
                except Exception as e:
                    for _, f in batch:
                        f.set_exception(e)
                else:
                    for i, (_, f) in enumerate(batch):
                        f.set_result(values[i])
        return result.result()


def parallel_pass(main, limit=None, *, path=None):
    work = main.work

    def occupied(paths):
        if not apfs.directories_busy(paths, work):
            return [False] * len(paths)
        if len(paths) == 1:
            return [True]
        return [apfs.directory_busy(p, work) for p in paths]

    def hashes(paths):
        data = apfs.run_tool(
            [apfs.DEFAULT_BIN / "nix-hash", "--type", "sha256", *paths], work, main.lease
        )
        return ["sha256:" + h for h in data.decode("ascii").splitlines()]

    busy, digest = Group(occupied), Group(hashes)

    def check(path, _work):
        return path.is_dir() and not path.is_symlink() and busy(path)

    def verify(path, expected, _work, _lease):
        if digest(path) != expected:
            raise Invalid(f"NAR mismatch: {path.name}")

    for w in [main] + [
        Worker(main.store, main.state, main.lease, main.policy, slot=i) for i in range(SLOTS)
    ]:
        action = w.recover()
        if action != "idle":
            yield {"recovered": action}
        w.reap()
    if path is not None:
        if path.parent != main.store.dir or not (item := main.store.lookup(path.name)):
            raise Invalid("Expected an exact registered Store path")
        yield main.process(item)
        return

    main.state.configure(main.store, False, vars(main.policy))
    main.state.discover(main.store, full=True)
    jobs = iter(main.state.pending(limit=limit))
    stop = Event()
    events = SimpleQueue()

    def run(slot):
        try:
            w = Worker(main.store, main.state, main.lease, main.policy, slot=slot)
            w.busy, w.verify = check, verify
            while not stop.is_set():
                item = next(jobs, None)
                if item is None:
                    break
                event = w.process(item)
                if event["status"] in ("error", "deferred"):
                    main.state.retry(item)
                events.put(event)
        except BaseException:
            stop.set()
            raise
        finally:
            events.put(None)

    with ThreadPoolExecutor(max_workers=SLOTS) as pool:
        tasks = [pool.submit(run, slot) for slot in range(SLOTS)]
        try:
            for _ in tasks:
                yield from iter(events.get, None)
            for task in tasks:
                task.result()
        finally:
            stop.set()
