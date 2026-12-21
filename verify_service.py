"""Read-only launchd health check for the currently installed release."""

from __future__ import annotations

import hashlib
import json
import plistlib
import re
import stat
import subprocess
import sys
import time
from pathlib import Path

from lix_apfs.service import APP, BASE, INTERVAL, LABEL, PLIST, STATUS, definition


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def main():
    check(sys.platform == "darwin", "Requires macOS")
    for path in (BASE, APP, PLIST, STATUS):
        s = path.lstat()
        expected = stat.S_ISDIR if path == BASE else stat.S_ISREG
        check(
            expected(s.st_mode) and s.st_uid == 0 and s.st_gid == 0 and not s.st_mode & 0o022,
            f"Unexpected type, owner or permissions: {path}",
        )
    check(
        plistlib.loads(PLIST.read_bytes()) == plistlib.loads(definition()),
        "Unexpected job definition",
    )
    sha = hashlib.sha256(APP.read_bytes()).hexdigest()
    bundle = Path(__file__).resolve().parent / "dist/lix-apfs.pyz"
    if bundle.exists():
        check(
            hashlib.sha256(bundle.read_bytes()).hexdigest() == sha,
            "Installed and built digests differ",
        )
    result = subprocess.run(
        ["/bin/launchctl", "print", "system/" + LABEL], capture_output=True, text=True
    )
    check(result.returncode == 0, "Service is not loaded")
    info = result.stdout
    check(
        re.search(r"last exit code = 0\b", info), "Last launchd run did not exit successfully"
    )
    report = json.loads(STATUS.read_text())
    age = round(time.time() - report["time"])
    check(report["status"] == "ok", "Unhealthy job: " + str(report))
    check(-10 <= age <= INTERVAL * 3, "Status is stale. Check after the next scheduled run.")
    check(
        report.get("protected", 0) > 0 and report.get("baseline_id", 0) > 0, "Missing baseline"
    )
    print(json.dumps(dict(label=LABEL, sha256=sha, age_seconds=age, **report), sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        sys.exit(f"Health check failed: {exc}")
