"""Validate the candidate plist and rehearse launchd handover in the user's GUI domain."""

import argparse
import copy
import json
import os
import plistlib
import re
import stat
import subprocess as sp
import tempfile
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from test_nix35 import environment

LABEL = "org.nixos.nix-daemon"
FILE = Path("Library/LaunchDaemons") / (LABEL + ".plist")
LIVE = Path("/") / FILE
CLI = Path("/run/current-system/sw/bin")
CTL = "/bin/launchctl"


def validate(old, new, binary):
    assert old["Label"] == LABEL
    expected = copy.deepcopy(old)
    shell, flag, command = old["ProgramArguments"]
    assert shell == "/bin/sh" and flag == "-c"
    prefix = "/bin/wait4path /nix/store && exec "
    assert command.startswith(prefix) and re.fullmatch(r"/nix/store/[a-z0-9]{32}-nix-2\.35\.\d+(?:\+\d+)?/bin/nix-daemon", command[len(prefix):])
    assert old["EnvironmentVariables"].get("NIX_APFS_NAR") in (None, "1")
    assert re.fullmatch(r"/nix/store/[a-z0-9]{32}-nix-2\.35\.\d+(?:\+\d+)?", str(binary))
    expected["ProgramArguments"][-1] = prefix + str(binary / "bin/nix-daemon")
    expected["EnvironmentVariables"]["NIX_APFS_NAR"] = "1"
    expected["EnvironmentVariables"]["NIX_APFS_RELINK"] = "1"
    assert expected == new, "unexpected changes to the daemon plist"
    assert (binary / "bin/nix-daemon").is_file()


def run(binary, system):
    assert __debug__ and os.geteuid() != 0
    assert LIVE.read_bytes() == (Path("/run/current-system") / FILE).read_bytes()
    before = LIVE.read_bytes()
    old = plistlib.loads(before)
    target = (system / FILE).resolve(strict=True)
    new = plistlib.loads(target.read_bytes())
    validate(old, new, binary)
    refs = sp.check_output(
        [CLI / "nix-store", "-q", "--references", target], text=True
    ).splitlines()
    assert str(binary) in refs
    malicious = copy.deepcopy(new)
    malicious["ProgramArguments"][-1] += " # changed"
    try:
        validate(old, malicious, binary)
    except AssertionError:
        pass
    else:
        raise AssertionError("unexpected plist accepted")
    print("daemon settings validated, package reference retained", flush=True)
    # Rehearse a stock rollback even when the live system is already patched.
    old["ProgramArguments"][-1] = "/bin/wait4path /nix/store && exec /run/current-system/sw/bin/nix-daemon"
    old["EnvironmentVariables"].pop("NIX_APFS_NAR", None)
    old["EnvironmentVariables"].pop("NIX_APFS_RELINK", None)
    domain = "gui/" + str(os.getuid())
    label = "local.nix-apfs.rehearsal-" + uuid.uuid4().hex
    address = domain + "/" + label
    live = sp.check_output([CTL, "print", "system/" + LABEL], text=True)
    live_pid = re.search(r"\bpid = (\d+)", live)[1]
    with tempfile.TemporaryDirectory(dir="/private/tmp") as td:
        d = Path(td)
        env = environment(d)
        sp.run([CLI / "nix-store", "--init"], env=env, check=True)
        client = dict(env, NIX_REMOTE="unix://" + str(d / "sock"))

        def invoke(*cmd, tool="nix-store"):
            proc = sp.run([CLI / tool, *cmd], env=client, capture_output=True, timeout=45)
            if proc.returncode:
                raise RuntimeError(proc.stderr.decode()[-800:])
            return proc.stdout.decode().strip()

        @contextmanager
        def load(settings):
            spec = copy.deepcopy(settings)
            spec["Label"] = label
            spec["EnvironmentVariables"].update(env)
            spec["StandardErrorPath"] = str(d / "err")
            spec["StandardOutPath"] = str(d / "out")
            pf = d / (label + ".plist")
            pf.write_bytes(plistlib.dumps(spec))
            sp.run([CTL, "bootstrap", domain, pf], check=True, timeout=30)
            try:
                for _ in range(300):
                    if (d / "sock").is_socket():
                        break
                    time.sleep(0.025)
                else:
                    raise TimeoutError("isolated daemon did not create its socket")
                assert (
                    json.loads(invoke("store", "info", "--json", tool="nix"))["version"].startswith("2.35.")
                )
                yield
            except BaseException:
                if (d / "err").exists():
                    print((d / "err").read_text()[-1000:])
                raise
            finally:
                sp.run([CTL, "bootout", address], check=True, timeout=30)
                for _ in range(100):
                    if sp.run([CTL, "print", address], capture_output=True).returncode:
                        break
                    time.sleep(0.05)
                else:
                    raise TimeoutError("isolated job not removed")
                (d / "sock").unlink(missing_ok=True)

        def submit(name, compress):
            src = d / name
            src.write_bytes(name.encode() * 200000)
            path = Path(invoke("--add", src))
            assert path.parent == d / "store"
            assert bool(path.stat().st_flags & stat.UF_COMPRESSED) == compress
            assert path.read_bytes() == src.read_bytes()
            invoke("--verify-path", path)
            return path

        with load(old):
            plain = submit("before", False)
            inode = plain.stat().st_ino
        with load(new):
            packed = submit("after", True)
            invoke("--verify-path", plain)
            assert plain.stat().st_ino == inode and not plain.stat().st_flags
        with load(old):
            submit("rolled-back", False)
            invoke("--verify-path", packed)
            assert packed.stat().st_flags & stat.UF_COMPRESSED
        with load(new):
            invoke("--verify-path", packed)
            submit("re-enabled", True)
        assert LIVE.read_bytes() == before
        now = sp.check_output([CTL, "print", "system/" + LABEL], text=True)
        assert re.search(r"\bpid = (\d+)", now)[1] == live_pid
    print(
        "GUI launchd: upstream -> patched -> upstream -> patched, old/new bytes and system daemon intact",
        flush=True,
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("binary", type=Path)
    ap.add_argument("system", type=Path)
    args = ap.parse_args()
    run(args.binary.resolve(strict=True), args.system.resolve(strict=True))
