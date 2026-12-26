"""Cross-UID Darwin check. The transient daemon runs inside a local Nix test derivation.

No account creation, sudo, shared database, trusted-user override or launchd job.
The only ordinary build products are a test derivation and its small report.
"""

import argparse
import json
import os
import pwd
import re
import stat
import subprocess as sp
import tempfile
import time
from pathlib import Path

from cache35 import STOCK, run
from test_nix35 import environment

SCRIPT = r"""
set -eu
test "$(/usr/bin/id -u)" != 0
test "$(/usr/bin/id -u)" != "$caller"
base=$PWD/lab
/bin/mkdir -m 700 "$base"
export PATH=/usr/bin:/bin
export HOME=$base TMPDIR=$base NIX_CONF_DIR=$base NIX_USER_CONF_FILES=/dev/null
export NIX_REMOTE="local?root=$base" NIX_STATE_DIR="$base/state" NIX_LOG_DIR="$base/log"
export NIX_DAEMON_SOCKET_PATH="$probeSocket"
export NIX_CONFIG="build-users-group =
allowed-users = $peer
trusted-users = root
substituters =
min-free = 0
sandbox = false
experimental-features = nix-command"
export NIX_APFS_NAR=1 OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES
"$subject/bin/nix-store" --init
test -f "$base/nix/var/nix/db/db.sqlite"
"$subject/bin/nix-daemon" >"$base/logfile" 2>&1 &
pid=$!
finish() {
  kill "$pid" 2>/dev/null || :
  wait "$pid" || :
  /bin/cat "$base/logfile" >&2
}
trap finish EXIT
for i in {1..600}; do
  if ! kill -0 "$pid" 2>/dev/null; then exit 31; fi
  if test -f "$probeDone"; then break; fi
  /bin/sleep 0.05
done
test -f "$probeDone"
echo "$(/usr/bin/id -u)" >"$out"
for name in first second;do
  set -- "$base"/nix/store/*-nix-apfs-$name
  test "$#" -eq 1
  test -f "$1"
  /usr/bin/stat -f '%u %f %z %Lp' "$1" >>"$out"
done
"$subject/bin/nix-store" --verify --check-contents
"""


def trial(binary):
    assert __debug__ and os.getuid() != 0
    peer = pwd.getpwuid(os.getuid()).pw_name
    assert re.fullmatch(r"[a-zA-Z0-9_-]+", peer)
    with tempfile.TemporaryDirectory(dir="/private/tmp") as td:
        d = Path(td)
        ipc = d / "ipc"
        ipc.mkdir()
        ipc.chmod(0o1733)
        d.chmod(0o711)
        address = ipc / "socket"
        completion = d / "complete"
        expr = """derivation {
          name = "nix-apfs-uid-test";
          system = builtins.currentSystem;
          builder = "/bin/bash";
          preferLocalBuild = true;
          allowSubstitutes = false;
          subject = builtins.storePath %s;
          caller = %s;
          peer = %s;
          probeSocket = %s;
          probeDone = %s;
          args = ["-c" %s];
        }""" % tuple(
            json.dumps(str(x)) for x in [binary, os.getuid(), peer, address, completion, SCRIPT]
        )
        # Only Nix's normal build request uses the host daemon. Probe payloads
        # are sent to the private daemon hosted by the non-root build account.
        cmd = [
            STOCK / "bin/nix-build",
            "--no-out-link",
            "--option",
            "builders",
            "",
            "--option",
            "substitute",
            "false",
            "-E",
            expr,
        ]
        with sp.Popen(cmd, stdout=sp.PIPE, stderr=sp.PIPE, text=True) as build:
            try:
                for _ in range(900):
                    if address.is_socket() or build.poll() is not None:
                        break
                    time.sleep(0.05)
                if not address.is_socket():
                    raise RuntimeError("test daemon unavailable")
                server = address.stat().st_uid
                assert server not in (0, os.getuid())
                env = environment(d)
                env.pop("NIX_STORE_DIR")
                env["NIX_DAEMON_SOCKET_PATH"] = str(address)
                env["NIX_REMOTE"] = "unix://" + str(address)
                info = json.loads(
                    run([STOCK / "bin/nix", "store", "info", "--json"], env).stdout
                )
                assert not info["trusted"] and info["version"].startswith("2.35.")
                for name in ("first", "second"):
                    file = d / ("nix-apfs-" + name)
                    file.write_bytes((b"nix-apfs" + os.urandom(8)) * 65536)
                    path = (
                        run([STOCK / "bin/nix-store", "--add", file], env)
                        .stdout.decode()
                        .strip()
                    )
                    assert re.fullmatch(r"/nix/store/[0-9a-z]{32}-nix-apfs-" + name, path)
                    assert not Path(path).exists()
            finally:
                completion.touch()
                out, err = build.communicate(timeout=55)
                if build.returncode:
                    print(err[-1100:], flush=True)
            assert build.returncode == 0
            uid, *records = Path(out.strip()).read_text().splitlines()
            assert int(uid) == server and len(records) == 2
            for record in records:
                owner, flags, size, mode = (int(x) for x in record.split())
                assert (
                    owner == server
                    and flags == stat.UF_COMPRESSED
                    and mode == 444
                    and size == 1048576
                ), record
            print(
                "cross-UID untrusted client",
                os.getuid(),
                "daemon",
                server,
                "verified 2 private files",
                records,
            )


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("binary", type=Path)
    args = ap.parse_args()
    trial(args.binary.resolve(strict=True))
