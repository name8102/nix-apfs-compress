"""Build a deterministic standalone Python zip application with no downloads."""

import hashlib
import os
import zipfile
from pathlib import Path


def build():
    root = Path(__file__).resolve().parent
    output = root / "dist/nix-apfs-compress.pyz"
    output.parent.mkdir(exist_ok=True)
    tmp = output.with_suffix(".tmp")
    with tmp.open("wb") as f:
        f.write(b"#!/usr/bin/env python3\n")
        with zipfile.ZipFile(f, "w") as archive:
            for src in sorted((root / "nix_apfs_compress").glob("*.py")):
                info = zipfile.ZipInfo(src.relative_to(root).as_posix())
                archive.writestr(info, src.read_bytes())
            archive.writestr(
                zipfile.ZipInfo("__main__.py"),
                b"from nix_apfs_compress.cli import main\nraise SystemExit(main())\n",
            )
    tmp.chmod(0o755)
    os.replace(tmp, output)
    print(hashlib.sha256(output.read_bytes()).hexdigest(), output)


if __name__ == "__main__":
    build()
