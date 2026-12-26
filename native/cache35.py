"""Signed, offline closure replay under a disposable physical store root on macOS."""

import argparse
import hashlib
import json
import lzma
import os
import re
import sqlite3
import stat
import subprocess as sp
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from test_nix35 import environment

STOCK = Path(os.environ.get("NIX_APFS_STOCK", "/run/current-system/sw")).resolve()
PROJECT = Path(__file__).resolve().parents[1]
MEASURE = PROJECT / "build/nix35/measure"


def run(cmd, env, *, expect=True, timeout=150):
    r = sp.run(cmd, env=env, capture_output=True, timeout=timeout)
    if expect and r.returncode:
        raise RuntimeError((cmd, r.returncode, r.stderr.decode(errors="replace")[-1200:]))
    return r


def packages():
    result = []
    for program in (
        os.environ.get("NIX_APFS_JQ", f"/etc/profiles/per-user/{Path.home().name}/bin/jq"),
        os.environ.get("NIX_APFS_RG", f"/etc/profiles/per-user/{Path.home().name}/bin/rg"),
        STOCK / "bin/nix",
    ):
        exe = Path(program).resolve(strict=True)
        assert exe.parts[:3] == ("/", "nix", "store")
        result.append(Path(*exe.parts[:4]))
    return result


def env_root(d):
    d.mkdir(exist_ok=True)
    assert str(d).startswith("/private/tmp/") and d.resolve() == d
    env = environment(d)
    env.pop("NIX_STORE_DIR")
    env["NIX_REMOTE"] = "local?root=" + str(d)
    env["NIX_CONFIG"] += "\nmax-jobs = 4\nhttp-connections = 4\nrequire-sigs = true\n"
    return env


def make_cache(d, paths, compression="none", *, source=None):
    assert compression in ("none", "xz")
    env = env_root(d)
    env.pop("NIX_STATE_DIR")
    env["NIX_CONFIG"] += "extra-experimental-features = read-only-local-store\n"
    sk = d / "test-key"
    pk = d / "test-public"
    run([STOCK / "bin/nix-store", "--generate-binary-cache-key", "apfs-check-1", sk, pk], env)
    cache = (d / "cache").as_uri()
    # Use the production Store solely as a source for this disposable file cache.
    run(
        [
            STOCK / "bin/nix",
            "copy",
            "--from",
            "local?read-only=true" if source is None else "local?root=" + str(source),
            "--to",
            cache + "?compression=" + compression + "&secret-key=" + str(sk),
            *paths,
        ],
        env,
    )
    sk.unlink()
    records = {}
    for nar in (d / "cache").glob("*.narinfo"):
        entries = dict(
            line.split(": ", 1) for line in nar.read_text().splitlines() if ": " in line
        )
        assert "Sig: apfs-check-1:" in nar.read_text()
        assert entries["Compression"] == compression and re.fullmatch(
            r"nar/[a-z0-9]+\.nar" + (r"\.xz" if compression == "xz" else ""), entries["URL"]
        )
        opener = lzma.open if compression == "xz" else open
        with opener(d / "cache" / entries["URL"], "rb") as src:
            digest = hashlib.file_digest(src, "sha256").hexdigest()
        records[entries["StorePath"]] = ("sha256:" + digest, int(entries["NarSize"]))
    assert {str(p) for p in paths} <= records.keys()
    return cache, pk.read_text().strip(), records


def initialize(d, public):
    env = env_root(d)
    env["NIX_CONFIG"] += "trusted-public-keys = " + public + "\n"
    run([STOCK / "bin/nix-store", "--init"], env)
    assert (d / "nix/var/nix/db/db.sqlite").exists()
    assert (d / "nix/store").is_dir()
    return env


def registered(d):
    db = d / "nix/var/nix/db/db.sqlite"
    with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as con:
        rows = {
            p: (h, n) for p, h, n in con.execute("SELECT path,hash,narSize FROM ValidPaths")
        }
    con.close()
    return rows


@contextmanager
def daemon(binary, d, env, untrusted=True, report_pid=False):
    log = d / "daemon.log"
    address = d / "sock"
    assert str(address) == env["NIX_DAEMON_SOCKET_PATH"] and env[
        "NIX_REMOTE"
    ] == "local?root=" + str(d)
    with log.open("ab") as f:
        proc = sp.Popen(
            [binary / "bin/nix-daemon"] + (["--force-untrusted"] if untrusted else []),
            env=dict(env, OBJC_DISABLE_INITIALIZE_FORK_SAFETY="YES"),
            stdout=f,
            stderr=f,
        )
    try:
        for _ in range(200):
            if proc.poll() is not None:
                raise RuntimeError("daemon failed")
            if address.is_socket():
                break
            time.sleep(0.025)
        else:
            raise TimeoutError("private socket unavailable")
        client = {k: v for k, v in env.items() if not k.startswith("NIX_APFS")}
        client["NIX_REMOTE"] = "unix://" + str(address)
        info = json.loads(run([STOCK / "bin/nix", "store", "info", "--json"], client).stdout)
        assert info["trusted"] != untrusted and info["version"].startswith("2.35.")
        yield (client, proc.pid) if report_pid else client
    except BaseException:
        print(log.read_text()[-1100:], flush=True)
        raise
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(15)
        address.unlink(missing_ok=True)


def validate(d, env, records, *, tools=True):
    rows = registered(d)
    assert rows == records, (
        len(rows),
        len(records),
        list(rows.keys() - records.keys())[:3],
        list(records.keys() - rows.keys())[:3],
    )
    run([STOCK / "bin/nix", "store", "verify", "--all", "--sigs-needed", "1"], env)
    total = allocated = files = compressed = 0
    for item in rows:
        root = d / item.lstrip("/")
        for path in (root, *root.rglob("*")):
            st = path.lstat()
            if not stat.S_ISREG(st.st_mode):
                continue
            total += st.st_size
            allocated += st.st_blocks * 512
            files += 1
            compressed += int(bool(st.st_flags & stat.UF_COMPRESSED))
    if tools:
        check_tools(d, rows, env)
    return dict(
        files=files,
        compressed=compressed,
        total=total,
        allocated=allocated,
        paths=len(rows),
        hash=hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest(),
    )


def check_tools(d, rows, env):
    for command, args, expected in [
        ("jq", ["-n", "3+4"], b"7"),
        ("rg", ["--version"], b"ripgrep"),
        ("nix", ["--version"], b"nix (Nix) 2.35."),
    ]:
        p = next(
            (
                d / r.lstrip("/") / "bin" / command
                for r in rows
                if (d / r.lstrip("/") / "bin" / command).is_file()
            ),
            None,
        )
        assert p is not None
        assert expected in run([p, *args], env).stdout
        run(["/usr/bin/codesign", "--verify", p], env)


def trial(pkg, paths, d, cache, public, records, width, mode):
    start_env = initialize(d, public)
    env = dict(
        start_env, NIX_APFS_NAR="1" if width else "0", NIX_APFS_NAR_WIDTH=str(width or 1)
    )
    binary = pkg if width else STOCK
    metrics = dict(mode=mode, width=width)
    if mode == "local":
        start = time.monotonic()
        r = run([MEASURE, binary / "bin/nix", "copy", "--from", cache, *paths], env)
        metrics["seconds"] = time.monotonic() - start
        read, write, logical, peak, cpu = re.findall(
            r"IO (\d+) (\d+) (\d+) (\d+) ([\d.]+)", r.stderr.decode()
        )[-1]
        metrics.update(
            read=int(read),
            write=int(write),
            logicalWrites=int(logical),
            peak=int(peak),
            cpu=float(cpu),
        )
    else:
        with daemon(binary, d, env) as remote:
            start = time.monotonic()
            run([STOCK / "bin/nix", "copy", "--from", cache, *paths], remote)
            metrics["seconds"] = time.monotonic() - start
    metrics.update(validate(d, start_env, records))
    assert bool(width) == bool(metrics["compressed"]), metrics
    return metrics


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--quick", action="store_true")
    args = parser.parse_args()
    assert __debug__ and os.geteuid() != 0
    pkg = args.binary.resolve(strict=True)
    with tempfile.TemporaryDirectory(dir="/private/tmp") as tmp:
        d = Path(tmp)
        paths = packages()
        cache, public, records = make_cache(d, paths)
        for i in range(args.rounds):
            groups = [("local", w) for w in (0, 1, 4, 8)] + [("daemon", w) for w in (0, 8)]
            if args.quick:
                groups = [("daemon", 8)]
            for mode, width in groups[i % len(groups) :] + groups[: i % len(groups)]:
                with tempfile.TemporaryDirectory(dir=d) as root:
                    record = trial(pkg, paths, Path(root), cache, public, records, width, mode)
                    record["trial"] = i
                    print(json.dumps(record), flush=True)


if __name__ == "__main__":
    main()
