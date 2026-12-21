"""Run from build/nar on macOS. Each trial gets a new rooted local Store."""

import hashlib
import json
import os
import random
import re
import shutil
import stat
import subprocess as sp
import sys
import tempfile
import time
from pathlib import Path

binaries = [
    "/nix/store/v2x67wfihfy1366kmi6ccp78k657afya-nodejs-slim-24.20.0/bin/node",
    "/nix/store/k2gwsgaz167hlzxlwgrd9y8awj1ks2c1-git-2.54.0/bin/git",
    "/nix/store/y9mgqlvgyh0ixd0vgyn1y4kjgsn2gw36-lix-2.92.0/bin/nix",
]


def run(pkg, sample, d):
    src = d / "fixture"
    src.mkdir()
    if sample == "real":
        for path in sys.argv[2:] or binaries:
            shutil.copyfile(path, src / Path(path).name)
            (src / Path(path).name).chmod(0o755)
    elif sample == "random":
        (src / "data").write_bytes(random.Random(42).randbytes(8388609))
    else:
        for n in (0, 16383, 16384, 65535, 65536, 65537, 131073, 16777216):
            (src / str(n)).write_bytes(b"x" * n)
    (src / "small").write_bytes(b"hello")
    (src / "link").symlink_to("small")
    files = [p for p in src.iterdir() if not p.is_symlink()]
    total = sum(p.stat().st_size for p in files)

    def call(root, v, tool, *args, data=None, measure=False):
        root.mkdir(exist_ok=True)
        env = dict(
            PATH="/usr/bin:/bin:/usr/sbin:/sbin",
            NIX_CONF_DIR=str(d),
            NIX_USER_CONF_FILES="/dev/null",
            NIX_CONFIG="experimental-features = nix-command\nbuild-users-group =\nsubstituters =\nauto-optimise-store = false",
            HOME=str(d),
            TMPDIR=str(d),
            NIX_REMOTE="local?root=" + str(root),
        )
        if v == "apfs":
            env.update(NIX_APFS_NAR="1", NIX_APFS_NAR_STATS="1")
        exe = Path(pkg + "-" + ("base" if v == "base" else "apfs")).resolve() / "bin" / tool
        cmd = (["./measure"] if measure else []) + [exe, "--store", env["NIX_REMOTE"], *args]
        start = time.monotonic()
        r = sp.run(cmd, input=data, capture_output=True, env=env)
        elapsed = time.monotonic() - start
        err = r.stderr.decode()
        if r.returncode:
            raise RuntimeError((cmd, err))
        if measure:
            read, write, logical, peak, cpu = re.findall(
                r"IO (\d+) (\d+) (\d+) (\d+) ([\d.]+)", err
            )[-1]
            result = dict(
                seconds=elapsed,
                cpu=float(cpu),
                read=int(read),
                write=int(write),
                logicalWrites=int(logical),
                peak=int(peak),
            )
            if v == "apfs":
                result.update(
                    {
                        k: int(n)
                        for k, n in re.findall(
                            r"(\w+)=(\d+)", re.search(r"APFS_NAR .*", err)[0]
                        )
                    }
                )
            return result
        return r.stdout

    origin = d / "source"
    cache = (d / "cache").as_uri() + "?compression=none"
    path = call(origin, "base", "nix-store", "--add", src).decode().strip()
    archive = call(origin, "base", "nix-store", "--export", path)
    call(origin, "base", "nix", "copy", "--to", cache, path)
    if os.getenv("TEST_CORRUPTION") == "1":
        import sqlite3

        root = d / "recovery"
        call(root, "apfs", "nix-store", "--init")
        (nar,) = (d / "cache" / "nar").glob("*.nar")
        good = nar.read_bytes()
        pos = good.index(b"x" * 65536) + 1024
        nar.write_bytes(good[:pos] + b"y" + good[pos + 1 :])
        args = (root, "apfs", "nix", "copy", "--no-check-sigs", "--from", cache, path)
        try:
            call(*args)
        except RuntimeError as exc:
            reason = exc.args[0][1]
            print(reason, file=sys.stderr)
            assert "hash" in reason.lower()
        else:
            raise AssertionError("corrupt import succeeded")
        db = root / "nix/var/nix/db/db.sqlite"
        with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as conn:
            assert not conn.execute("select 1 from ValidPaths where path=?", (path,)).fetchall()
        conn.close()
        nar.write_bytes(good)
        call(*args)
        call(root, "apfs", "nix-store", "--verify-path", path)
        assert call(root, "apfs", "nix-store", "--export", path) == archive
        print(pkg, "corrupt NAR rejected and retry verified")
        return
    for mode in ("cache", "import"):
        for i in range(6) if sample == "real" else [1]:
            variants = ["base", "apfs"][:: 1 if i % 2 else -1]
            if sample == "edges":
                variants.append("off")
            for v in variants:
                with tempfile.TemporaryDirectory(dir=d) as tmp:
                    root = Path(tmp)
                    call(root, v, "nix-store", "--init")
                    if mode == "import":
                        row = call(root, v, "nix-store", "--import", data=archive, measure=True)
                    else:
                        row = call(
                            root,
                            v,
                            "nix",
                            "copy",
                            "--no-check-sigs",
                            "--from",
                            cache,
                            path,
                            measure=True,
                        )
                    call(root, v, "nix-store", "--verify-path", path)
                    assert call(root, v, "nix-store", "--export", path) == archive
                    out = root / path.lstrip("/")
                    assert os.readlink(out / "link") == "small"
                    allocated = 0
                    count = 0
                    for file in files:
                        target = out / file.name
                        st = target.stat()
                        assert target.read_bytes() == file.read_bytes()
                        assert bool(st.st_mode & 0o111) == bool(file.stat().st_mode & 0o111)
                        expected = v == "apfs" and 16384 <= st.st_size <= 0x7FF00000
                        assert bool(st.st_flags & stat.UF_COMPRESSED) == expected
                        allocated += st.st_blocks * 512
                        count += expected
                    if sample == "real" and not sys.argv[2:]:
                        sp.run(["/usr/bin/codesign", "--verify", out / "node"], check=True)
                        assert (
                            sp.check_output([out / "node", "--version"]).strip() == b"v24.20.0"
                        )
                    assert count == row.get("files", 0)
                    row.update(
                        pkg=pkg,
                        sample=sample,
                        mode=mode,
                        variant=v,
                        trial=i,
                        total=total,
                        allocated=allocated,
                        path=path,
                        sha256=hashlib.sha256(archive).hexdigest(),
                        requested=total
                        - row.get("logical", 0)
                        + row.get("payload", 0)
                        + row.get("index", 0),
                    )
                    print(json.dumps(row), flush=True)


for sample in ["edges"] if os.getenv("TEST_CORRUPTION") == "1" else ["edges", "random", "real"]:
    with tempfile.TemporaryDirectory(dir="/private/tmp") as tmp:
        run(sys.argv[1], sample, Path(tmp))
