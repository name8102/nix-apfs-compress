"""Build the native encoder and deterministic Python coordinator offline."""

import hashlib
import os
import subprocess
import tomllib
import zipfile
from pathlib import Path


def build():
    root = Path(__file__).resolve().parent
    output = root / "dist/nix-apfs-compress.pyz"
    output.parent.mkdir(exist_ok=True)
    helper = output.with_name("apfs-pack")
    subprocess.run(
        [
            os.environ.get("CXX", "c++"),
            "-std=c++20",
            "-O3",
            "-Wall",
            "-Wextra",
            "-Werror",
            root / "native/backfill.cc",
            "-lcompression",
            "-lz",
            "-lsqlite3",
            "-o",
            helper.with_suffix(".tmp"),
        ],
        check=True,
    )
    os.replace(helper.with_suffix(".tmp"), helper)
    tmp = output.with_suffix(".tmp")
    with tmp.open("wb") as f:
        f.write(b"#!/usr/bin/env python3\n")
        with zipfile.ZipFile(f, "w") as archive:
            version = tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]
            archive.writestr(
                zipfile.ZipInfo("nix_apfs_compress/_version.py"), f"VERSION = {version!r}\n"
            )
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
