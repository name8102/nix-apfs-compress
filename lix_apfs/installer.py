"""One-time root installer. Runs only from the verified, privately staged application."""

from __future__ import annotations

import hashlib
import json
import os
import plistlib
import shutil
import subprocess as sp
import sys
import tempfile
import time
from pathlib import Path

from .apfs import DEFAULT_BIN, clean_env, scan
from .permissions import build_gid, check_nix, check_work, trusted_node
from .service import (
    APP,
    BASE,
    LABEL,
    PLIST,
    PYTHON,
    STATUS,
    ManagedStore,
    SystemStore,
    atomic_json,
    definition,
    service_pass,
)
from .store import Invalid, identity

CTL = "/bin/launchctl"
TARGET = "system/" + LABEL


class RootTrial(ManagedStore):
    system = True

    def prepare(self):
        if self.root.parent != Path("/nix/var/nix") or not self.root.name.startswith(
            ".lix-apfs-test-"
        ):
            raise Invalid("Expected private smoke-test store")
        trusted_node(self.root, private=True)
        check_work(self, create=True)


def smoke():
    """Prove root/wheel + root/nixbld preservation on the actual filesystem."""
    with tempfile.TemporaryDirectory(prefix=".lix-apfs-test-", dir="/nix/var/nix") as tmp:
        root = Path(tmp)
        uri = "local?root=" + tmp
        env = clean_env(root)
        env.update(
            NIX_REMOTE=uri,
            NIX_CONFIG="build-users-group =\nsubstituters =\nauto-optimise-store = false",
        )

        def nix(*args):
            return (
                sp.check_output(
                    [DEFAULT_BIN / "nix-store", "--store", uri, *args], env=env, timeout=90
                )
                .decode()
                .strip()
            )

        nix("--init")
        store = RootTrial(root)
        if store.dir.samefile("/nix/store") or store.db.samefile("/nix/var/nix/db/db.sqlite"):
            raise Invalid("Smoke test did not get a private database")
        old = root / "existing"
        old.write_bytes(b"old object" * 80000)
        old_path = store.dir / Path(nix("--add", old)).name
        initial = identity(old_path)
        service_pass(store, initialize=True)
        new = root / "mixed"
        new.mkdir()
        (new / "data").write_bytes(b"lix-apfs\n" * 150000)
        (new / "link").symlink_to("data")
        (new / "executable").write_bytes(b"#!/bin/sh\nexit 0\n")
        (new / "executable").chmod(0o755)
        logical = nix("--add", new)
        src = store.dir / Path(logical).name
        os.chown(src, 0, 0)
        os.chown(src / "data", 0, build_gid())
        os.chown(src / "link", 0, build_gid(), follow_symlinks=False)
        original = scan(src, source=True, system=True)
        report = service_pass(store)
        if report["jobs"].get("compressed", {}).get("paths") != 1:
            import sqlite3
            from contextlib import closing

            with closing(sqlite3.connect(store.work / "state.sqlite")) as db:
                why = db.execute(
                    "SELECT value FROM settings WHERE key='last_events'"
                ).fetchone()
            raise Invalid(f"Smoke test did not compress: {why}")
        result = scan(src, system=True)
        if (
            not result.compressed
            or result.meta != original.meta
            or identity(old_path) != initial
        ):
            raise Invalid("Multi-user smoke test mismatch")
        nix("--verify-path", logical)
        nix("--verify", "--check-contents")
        if service_pass(store)["processed"] != 0:
            raise Invalid("Second service pass repeated work")
        return {
            "mixed_owner_check": True,
            "existing_untouched": True,
            "nar_check": True,
            "saved_bytes": original.allocated - result.allocated,
        }


def write_new(target, payload, mode):
    with target.open("xb") as f:
        f.write(payload)
        f.flush()
        os.fchmod(f.fileno(), mode)
        os.fsync(f.fileno())


def preflight():
    if sys.platform != "darwin" or not (sys.flags.no_site and sys.flags.isolated):
        raise Invalid("Use the isolated macOS runtime")
    for p in (BASE.parent, PLIST.parent):
        trusted_node(p)
    trusted_node(PYTHON.resolve(strict=True), regular=True)
    from .store import Store

    check_nix(Store(Path("/")))
    if any(os.path.lexists(p) for p in (BASE, PLIST)):
        raise Invalid("An installation already exists; refusing to overwrite")
    if sp.run([CTL, "print", TARGET], capture_output=True).returncode == 0:
        raise Invalid("Service label is already in use")
    if shutil.disk_usage("/nix").free < 512 * 1024 * 1024:
        raise Invalid("Insufficient free space for enrollment")
    sp.run(
        ["/usr/bin/plutil", "-lint", "-"], input=definition(), check=True, capture_output=True
    )


def install():
    if os.geteuid() != 0:
        raise Invalid("Administrator authentication required")
    os.umask(0o077)
    preflight()
    source = Path(sys.argv[0])
    trusted_node(source.parent, private=True)
    trusted_node(source, regular=True, private=True)
    payload = source.read_bytes()
    store = SystemStore()
    if os.path.lexists(store.work):
        raise Invalid("Existing service state requires explicit review")
    tested = smoke()
    print(json.dumps(tested), flush=True)
    # No live paths are touched during installation. An incomplete setup is never re-enrolled.
    check_work(store, create=True)
    baseline = service_pass(store, initialize=True)
    installed = []
    loaded = False
    try:
        BASE.mkdir(mode=0o755)
        BASE.chmod(0o755)
        installed.append(BASE)
        write_new(APP, payload, 0o644)
        installed.append(APP)
        atomic_json(STATUS, baseline, 0o644)
        installed.append(STATUS)
        write_new(PLIST, definition(), 0o644)
        installed.append(PLIST)
        trusted_node(PLIST, regular=True)
        if plistlib.loads(PLIST.read_bytes()) != plistlib.loads(definition()):
            raise Invalid("Installation verification failed")
        sp.run([CTL, "bootstrap", "system", PLIST], check=True, timeout=30)
        loaded = True
        for _ in range(60):
            status = json.loads(STATUS.read_text())
            if status["status"] != "ready":
                break
            time.sleep(1)
        if status["status"] != "ok" or status["baseline_id"] != baseline["baseline_id"]:
            raise Invalid(f"Initial daemon run failed: {status}")
        print(
            json.dumps(
                {
                    "installed": LABEL,
                    "sha256": hashlib.sha256(payload).hexdigest(),
                    "initial": status,
                }
            ),
            flush=True,
        )
    except BaseException:
        if loaded or sp.run([CTL, "print", TARGET], capture_output=True).returncode == 0:
            sp.run([CTL, "bootout", TARGET], check=True, timeout=90)
        for entry in reversed(installed):
            if entry == BASE:
                entry.rmdir()
            else:
                entry.unlink(missing_ok=True)
        # Keep the registry and backups for inspection. Never clear an interrupted transaction.
        raise
