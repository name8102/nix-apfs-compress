"""Exercise the Darwin daemon exclusively under a disposable Store and socket.

Run with stock clients and a patched daemon. --stock turns off compression
expectations and serves as an upstream control. No system daemon operations.
"""

import argparse
import concurrent.futures
import hashlib
import json
import os
import pwd
import sqlite3
import stat
import subprocess as sp
import tempfile
import threading
import time
from pathlib import Path


def environment(d):
    # Explicit socket, URI, Store, database, and configuration. Do not inherit
    # NIX_* variables, user substituters, credentials or service discovery.
    return dict(
        PATH="/usr/bin:/bin:/usr/sbin:/sbin",
        HOME=str(d),
        TMPDIR=str(d),
        NIX_CONF_DIR=str(d),
        NIX_USER_CONF_FILES="/dev/null",
        NIX_STORE_DIR=str(d / "store"),
        NIX_STATE_DIR=str(d / "state"),
        NIX_LOG_DIR=str(d / "log"),
        NIX_DAEMON_SOCKET_PATH=str(d / "sock"),
        NIX_CONFIG="build-users-group =\ntrusted-users = "
        + pwd.getpwuid(os.getuid()).pw_name
        + "\nsubstituters =\nsandbox = false\nexperimental-features = nix-command flakes daemon-trust-override\n"
        "auto-optimise-store = false\nkeep-outputs = false\nmin-free = 0\nmax-jobs = 4\n",
        NIX_REMOTE="local",
    )


def check(args, d):
    assert d.parent == Path("/private/tmp")
    env = environment(d)
    # Force both sides of addToStoreFromDump, independently of Nix defaults.
    env["NIX_CONFIG"] += "nar-buffer-size = 1048576\n"
    store = d / "store"
    client = Path(args.client).resolve() / "bin"
    daemon = Path(args.binary).resolve() / "bin" / "nix-daemon"
    log = d / "daemon.log"
    daemon_env = dict(
        env,
        NIX_APFS_NAR="0" if args.stock else "1",
        NIX_APFS_NAR_STATS="1",
        OBJC_DISABLE_INITIALIZE_FORK_SAFETY="YES",
    )

    def cli(tool, *params, input=None, check=True, timeout=120):
        cmd = [client / tool, *params]
        r = sp.run(cmd, input=input, capture_output=True, env=env, timeout=timeout)
        if check and r.returncode:
            raise RuntimeError((cmd, r.returncode, r.stderr.decode(errors="replace")[-1800:]))
        return r

    def call(tool, *params, **kwargs):
        return cli(tool, *params, **kwargs).stdout.decode().strip()

    def filecheck(f, expect):
        st = f.lstat()
        assert stat.S_ISREG(st.st_mode)
        assert bool(st.st_flags & stat.UF_COMPRESSED) == (expect and not args.stock), (
            f,
            st.st_flags,
            st.st_blocks,
        )
        assert stat.S_IMODE(st.st_mode) in (0o444, 0o555) and st.st_mtime == 1, (f, st)
        assert st.st_uid == os.getuid()

    def verify(p):
        assert p.parent == store
        call("nix-store", "--verify-path", p)

    def registered(path):
        db = d / "state/db/db.sqlite"
        with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as con:
            ok = con.execute(
                "SELECT count(*) FROM ValidPaths WHERE path=?", (str(path),)
            ).fetchone()[0]
        con.close()
        return bool(ok)

    def build(name, script, extra="", opts=()):
        expression = (
            'derivation {system=builtins.currentSystem;name="'
            + name
            + '";builder="/bin/sh";args=["-ec" '
            + json.dumps(script)
            + "]; "
            + extra
            + " }"
        )
        return [
            Path(x)
            for x in call("nix-build", "--no-out-link", *opts, "-E", expression).splitlines()
        ]

    def start(untrusted=False):
        with log.open("ab") as f:
            proc = sp.Popen(
                [daemon] + (["--force-untrusted"] if untrusted else []),
                env=daemon_env,
                stdout=f,
                stderr=sp.STDOUT,
            )
        try:
            for _ in range(200):
                if proc.poll() is not None:
                    raise RuntimeError("daemon exited")
                if (d / "sock").is_socket():
                    env["NIX_REMOTE"] = "unix://" + str(d / "sock")
                    info = json.loads(call("nix", "store", "info", "--json"))
                    assert info["version"].startswith("2.35.") and info["trusted"] != untrusted, info
                    return proc
                time.sleep(0.025)
            raise TimeoutError("private daemon failed to start")
        except BaseException:
            stop(proc)
            raise

    def stop(proc):
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=15)
        (d / "sock").unlink(missing_ok=True)

    call("nix-store", "--init")
    assert store.exists() and (d / "state/db/db.sqlite").is_file()
    proc = start()
    try:
        # Exercise both the daemon addToStoreFromDump and binary cache paths.
        fixture = d / "apfs-fixture"
        fixture.mkdir()
        (fixture / "dir").mkdir()
        (fixture / "dir/data").write_bytes(b"nix-apfs\x00" * 1000000)
        (fixture / "bin").write_bytes(b"#!/bin/sh\necho success\n#" + b"a" * 131072)
        (fixture / "bin").chmod(0o755)
        (fixture / "random").write_bytes(os.urandom(1048577))
        (fixture / "small").write_bytes(b"hi")
        (fixture / "sym").symlink_to("dir/data")
        p = Path(call("nix-store", "--add", fixture))
        verify(p)

        def check_fixture():
            verify(p)
            for name in ("dir/data", "bin", "random", "small"):
                filecheck(p / name, True)
                assert (p / name).read_bytes() == (fixture / name).read_bytes()
            assert os.readlink(p / "sym") == "dir/data"
            assert sp.check_output([p / "bin"], env=env) == b"success\n"

        check_fixture()
        # Also hit the small buffered NAR branch.
        small = d / "buffered"
        small.write_bytes(b"b" * 8192)
        buffered = Path(call("nix-store", "--add", small))
        filecheck(buffered, True)
        verify(buffered)
        data = cli("nix-store", "--export", p).stdout
        cache = (d / "cache").as_uri() + "?compression=none"
        call("nix", "copy", "--to", cache, p)
        call("nix-store", "--delete", p)
        assert not registered(p)

        def restore():
            call("nix", "copy", "--no-check-sigs", "--from", cache, p)

        restore()
        check_fixture()
        assert cli("nix-store", "--export", p).stdout == data
        print(
            "ok: add buffered/streamed NAR, copy from cache, bytes, modes, symlink, executable",
            flush=True,
        )

        # Repair a deliberately modified file inside this test Store only.
        f = p / "dir/data"
        f.chmod(0o644)
        f.write_bytes(b"broken")
        assert cli("nix-store", "--verify-path", p, check=False).returncode
        call(
            "nix-store",
            "--option",
            "substituters",
            cache,
            "--verify",
            "--check-contents",
            "--repair",
        )
        check_fixture()
        print("ok: cache repair", flush=True)

        script = '''/bin/mkdir -p "$out/sub"
/bin/dd if=/dev/zero of="$out/sub/data" bs=65536 count=64
/bin/dd if=/dev/zero of="$out/sub/exe" bs=65536 count=2
/bin/chmod +x "$out/sub/exe"
/bin/dd if=/dev/zero of="$out/sub/hard" bs=65536 count=3
/bin/ln "$out/sub/hard" "$out/hard2"
/bin/ln -s sub/data "$out/link"
echo tiny > "$out/tiny"
echo "$out" > "$out/self"'''
        (out,) = build("apfs-local", script)
        verify(out)
        filecheck(out / "sub/data", True)
        filecheck(out / "sub/exe", True)
        assert (out / "sub/exe").stat().st_mode & 0o111
        filecheck(out / "sub/hard", False)
        assert os.path.samefile(out / "sub/hard", out / "hard2")
        assert os.readlink(out / "link") == "sub/data"
        assert (out / "self").read_text().strip() == str(out)
        filecheck(out / "tiny", True)
        assert (out / "sub/data").read_bytes() == bytes(4194304)
        assert (out / "sub").stat().st_mtime == 1 and out.stat().st_mtime == 1
        assert build("apfs-local", script, opts=("--check",)) == [out]
        verify(out)
        print(
            "ok: local build, canonical metadata, hard links, self references, --check",
            flush=True,
        )
        (output,) = build("apfs-regular", '/bin/dd if=/dev/zero of="$out" bs=65536 count=4')
        verify(output)
        filecheck(output, True)
        sha = hashlib.sha256(bytes(262144)).hexdigest()
        (fixed,) = build(
            "apfs-fixed",
            '/bin/dd if=/dev/zero of="$out" bs=65536 count=4',
            'outputHashMode="flat"; outputHashAlgo="sha256";outputHash="' + sha + '";',
        )
        filecheck(fixed, True)
        verify(fixed)
        outputs = build(
            "apfs-multi",
            '/bin/mkdir -p "$out" "$dev"\n/bin/dd if=/dev/zero of="$out/data" bs=65536 count=5\n/bin/dd if=/dev/zero of="$dev/data" bs=65536 count=2\necho "$out" > "$dev/ref"',
            'outputs=["out" "dev"];',
        )
        if len(outputs) == 1:
            outputs += list(store.glob("*-apfs-multi-dev"))
        assert len(outputs) == 2
        for res in outputs:
            verify(res)
            filecheck(res / "data", True)
        print("ok: root-file, fixed-output and multi-output derivations", flush=True)

        # Register temporary GC roots only for test objects to be retained.
        for i, x in enumerate([p, out]):
            call("nix-store", "--add-root", d / ("root" + str(i)), "--realise", x)

        def parallel(i):
            (x,) = build(
                "parallel-" + str(i),
                '/bin/mkdir "$out"; /bin/dd if=/dev/zero of="$out/blob" bs=65536 count=128',
            )
            verify(x)
            filecheck(x / "blob", True)
            return x

        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
            start_time = time.monotonic()
            pending = [pool.submit(parallel, i) for i in range(4)]
            # GC only the private Store. A dead-path query overlaps builds.
            call("nix-store", "--gc", "--print-dead")
            parallel_paths = [task.result() for task in pending]
        print(
            "ok: four concurrent build clients",
            round(time.monotonic() - start_time, 3),
            "seconds",
            flush=True,
        )
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            pending = [pool.submit(restore) for _ in range(3)]
            call("nix-store", "--gc")
            for task in pending:
                task.result()
        assert all(not registered(x) for x in parallel_paths)
        check_fixture()
        verify(out)
        print("ok: GC with rooted clients and reclaiming unrooted paths", flush=True)

        # The damage and the collection are confined to the same private
        # Store. Keep both registered objects rooted throughout this race.
        def race(command, *params):
            gate.wait()
            return command(*params)

        def repair():
            return call(
                "nix-store",
                "--option",
                "substituters",
                cache,
                "--verify",
                "--check-contents",
                "--repair",
            )

        for _ in range(3):
            f.chmod(0o644)
            f.write_bytes(b"damaged-in-private-test")
            assert cli("nix-store", "--verify-path", p, check=False).returncode
            assert str(p).startswith(str(store) + "/") and env["NIX_REMOTE"] == "unix://" + str(
                d / "sock"
            )
            gate = threading.Barrier(4, timeout=30)
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                work = [
                    pool.submit(race, call, "nix-store", "--gc"),
                    pool.submit(race, repair),
                    pool.submit(race, restore),
                    pool.submit(race, call, "nix-store", "--add", fixture),
                ]
                for task in work:
                    task.result()
            check_fixture()
            verify(out)
            assert cli("nix-store", "--export", p).stdout == data
        print("ok: 3 races with concurrent repair, add, copy and private GC", flush=True)

        if not args.stock:
            (clone,) = build(
                "apfs-clone",
                f'/bin/mkdir "$out"; /bin/cp -c "{p}/dir/data" "$out/clone"; /bin/ln "$out/clone" "$out/other"; /usr/bin/chflags hidden "$out/clone"',
            )
            copy = clone / "clone"
            assert copy.stat().st_size == (p / "dir/data").stat().st_size, (
                "clone truncated",
                copy.stat().st_size,
            )
            assert copy.stat().st_flags == stat.UF_COMPRESSED and os.path.samefile(
                copy, clone / "other"
            )
            assert copy.read_bytes() == (p / "dir/data").read_bytes()
            verify(clone)
            print("ok: compressed clone plus hard link, ordinary flags cleared", flush=True)

        stop(proc)
        proc = start(True)
        check_fixture()
        (x,) = build("apfs-untrusted", '/bin/dd if=/dev/zero of="$out" bs=65536 count=4')
        filecheck(x, True)
        verify(x)
        print("ok: untrusted connection, daemon restart and verification", flush=True)
        assert "daemon worker" not in log.read_text() or "crashed" not in log.read_text()
        print(
            "verified",
            log.read_text().count("APFS_NAR files="),
            "compressed operations",
            flush=True,
        )
    except BaseException:
        print(log.read_text()[-1500:], flush=True)
        raise
    finally:
        stop(proc)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--client", default=os.environ.get("NIX_APFS_STOCK", "/run/current-system/sw"))
    parser.add_argument("--binary", default="build/nix35/patched")
    parser.add_argument("--stock", action="store_true")
    opts = parser.parse_args()
    assert os.geteuid() != 0 and __debug__
    with tempfile.TemporaryDirectory(dir="/private/tmp") as root:
        check(opts, Path(root))
