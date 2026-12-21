"""Deploy the checked zipapp with a native macOS authorization prompt or local sudo."""

from __future__ import annotations

import argparse
import hashlib
import os
import shlex
import subprocess
import sys
from pathlib import Path

PYTHON = "/Library/Developer/CommandLineTools/usr/bin/python3"
# This short bootstrap runs as root before importing any application code. It copies
# exactly the digest approved by the caller into a new, private root directory.
BOOTSTRAP = """
import hashlib,os,stat,subprocess,sys,tempfile
os.umask(0o077)
path,expected=sys.argv[1:]
with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as f:
    if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):raise SystemExit("not a regular artifact")
    payload=f.read(2**20)
if hashlib.sha256(payload).hexdigest()!=expected:raise SystemExit("bundle changed")
with tempfile.TemporaryDirectory(prefix='lix-apfs-install-',dir='/private/tmp') as root:
    target=os.path.join(root,'installer.pyz')
    with open(target,'xb') as dest:dest.write(payload)
    os.chdir('/')
    status=subprocess.run([sys.executable,'-I','-S','-B',target,'admin-install']).returncode
    sys.exit(status)
"""
PROMPT = """on run argv
  with timeout of 600 seconds
    return do shell script (item 1 of argv) with administrator privileges with prompt "Install lix-apfs for new Lix packages only. Verify on a private store first, then register the system LaunchDaemon."
  end timeout
end run"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sha256", required=True, help="verified build.py output")
    ap.add_argument("--mode", choices=["preflight", "dialog", "sudo"], default="preflight")
    args = ap.parse_args()
    if sys.platform != "darwin" or os.geteuid() == 0:
        raise SystemExit("Run as a normal Mac user")
    bundle = Path(__file__).resolve().parent / "dist/lix-apfs.pyz"
    digest = hashlib.sha256(bundle.read_bytes()).hexdigest()
    if digest != args.sha256:
        raise SystemExit("Unexpected application digest")
    subprocess.run([PYTHON, "-I", "-S", "-B", bundle, "preflight"], check=True)
    if args.mode == "preflight":
        print("Preflight OK", digest)
        return
    command = [
        "/usr/bin/env",
        "-i",
        "PATH=/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME=/var/root",
        PYTHON,
        "-I",
        "-S",
        "-B",
        "-c",
        BOOTSTRAP,
        str(bundle),
        digest,
    ]
    if args.mode == "dialog":
        cmd = ["/usr/bin/osascript", "-e", PROMPT, shlex.join(command)]
    else:
        cmd = ["/usr/bin/sudo", "--", *command]
    sys.exit(subprocess.call(cmd))


if __name__ == "__main__":
    main()
