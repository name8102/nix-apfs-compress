"""Exercise a failed replacement on a bounded throwaway APFS image, then retry."""

import errno
import json
import os
import shutil
import subprocess as sp
import sys
import tempfile
from pathlib import Path


def exercise(mount):
    tree = mount / "cache"
    tree.mkdir(mode=0o700)
    source = tree / "data"
    payload = os.urandom(4 << 20) + bytes(8 << 20)
    source.write_bytes(payload)
    source.chmod(0o444)
    before = source.stat()
    filler = mount / "filler"
    chunk = os.urandom(65536)
    with filler.open("wb", buffering=0) as out:
        try:
            for _ in range(2048):
                out.write(chunk)
            raise RuntimeError("bounded fill did not reach ENOSPC")
        except OSError as exc:
            if exc.errno != errno.ENOSPC:
                raise
        # Leave room for staging metadata, but not the 4 MiB incompressible prefix.
        out.truncate(out.tell() - (1 << 20))
    cli = Path(__file__).resolve().parents[1] / "dist/nix-apfs-compress.pyz"
    cmd = [sys.executable, "-I", "-S", cli, "compact", tree, "--min-days", "0", "--apply"]
    attempt = sp.run(cmd, capture_output=True, timeout=30)
    assert attempt.returncode and b"No space left" in attempt.stderr, attempt
    assert source.stat().st_ino == before.st_ino and source.read_bytes() == payload
    filler.unlink()
    result = json.loads(sp.check_output(cmd, timeout=30))
    assert result["profitable"] == 1 and source.read_bytes() == payload, result
    assert list(tree.iterdir()) == [source]
    print("ENOSPC preserved the source; retry compressed and verified it")


if __name__ == "__main__":
    if not __debug__ or os.geteuid() == 0 or sys.platform != "darwin":
        raise SystemExit("run as an unprivileged Darwin user with assertions enabled")
    with tempfile.TemporaryDirectory(dir="/private/tmp") as tmp:
        image = Path(tmp) / "test.sparseimage"
        mount = Path(tmp) / "mnt"
        mount.mkdir()
        sp.run(
            [
                "hdiutil",
                "create",
                "-quiet",
                "-size",
                "128m",
                "-fs",
                "APFS",
                "-type",
                "SPARSE",
                "-volname",
                "APFS-test",
                image,
            ],
            check=True,
        )
        sp.run(
            [
                "hdiutil",
                "attach",
                "-quiet",
                "-owners",
                "on",
                "-nobrowse",
                "-mountpoint",
                mount,
                image,
            ],
            check=True,
        )
        try:
            if (
                mount.stat().st_dev == image.stat().st_dev
                or shutil.disk_usage(mount).total > 128 << 20
            ):
                raise RuntimeError("not on the bounded test volume")
            exercise(mount)
        finally:
            sp.run(["hdiutil", "detach", "-quiet", mount], check=True)
