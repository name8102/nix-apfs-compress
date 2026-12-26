"""Interrupt this test's private importer before and after publication. No host daemon changes."""

import argparse
import os
import signal
import stat
import subprocess as sp
import tempfile
import time
from pathlib import Path

from cache35 import STOCK, daemon, initialize, make_cache, packages, registered, run


def kill_partial(cmd, d, env):
    assert env["NIX_REMOTE"] == "local?root=" + str(d)
    assert d.resolve().is_relative_to("/private/tmp")
    proc = sp.Popen(cmd, env=env, stdout=sp.PIPE, stderr=sp.PIPE)
    try:
        deadline = time.monotonic() + 30
        while proc.poll() is None and time.monotonic() < deadline:
            for target in (d / "nix/store").glob("tmp-*/x/data"):
                try:
                    st = target.stat()
                except FileNotFoundError:
                    continue
                if st.st_blocks > 0 and st.st_size == 0 and not st.st_flags:
                    proc.kill()
                    assert proc.wait(timeout=10) == -signal.SIGKILL
                    assert target.stat().st_size == 0
                    return target
            time.sleep(0.001)
        raise RuntimeError(("failed to catch partial resource fork", proc.poll()))
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.communicate(timeout=10)


def addresses(pkg, work):
    source = work / "source"
    env = initialize(source, "")
    paths = []
    # Different hash algorithms; executable mode and non-aligned payloads
    # require the right NAR framing even when the CA hashes only file data.
    for i, flags in enumerate((["--add"], ["--add-fixed", "sha512"])):
        fixture = work / f"address-{i}"
        fixture.write_bytes((b"ABCDEF" + bytes([i])) * 30001)
        fixture.chmod(0o755)
        path = run([STOCK / "bin/nix-store", *flags, fixture], env).stdout.decode().strip()
        paths.append(Path(path))
    cache, public, records = make_cache(work, paths, source=source)
    good = work / "good"
    env = initialize(good, public)
    env.update(NIX_APFS_NAR="1", NIX_APFS_NAR_TIMING="1")
    cmd = [pkg / "bin/nix", "copy", "--from", cache]
    result = run([*cmd, *paths], env)
    for mode in (b"flat", b"recursive"):
        assert result.stderr.count(b"APFS_TIMING mode=" + mode + b" ") == 1, result.stderr
    assert registered(good) == records
    for path in paths:
        assert (good / path.relative_to("/")).stat().st_flags & stat.UF_COMPRESSED
        run([STOCK / "bin/nix-store", "--verify-path", path], env)

    # Swap payloads AND their NAR hashes. NAR input and readback agree;
    # only the original content addresses can catch the mismatch.
    infos = list((work / "cache").glob("*.narinfo"))
    assert len(infos) == 2
    texts = [info.read_text() for info in infos]
    fields = ("URL:", "FileHash:", "NarHash:", "FileSize:", "NarSize:")
    for info, text, other in zip(infos, texts, reversed(texts), strict=True):
        updates = {line.partition(":")[0]: line for line in other.splitlines()}
        info.write_text(
            "".join(
                (updates[line.partition(":")[0]] if line.startswith(fields) else line) + "\n"
                for line in text.splitlines()
                if not line.startswith("Sig:")
            )
        )
    bad = work / "bad"
    env = initialize(bad, public)
    env["NIX_APFS_NAR"] = "1"
    env["NIX_CONFIG"] += "\nauto-optimise-store = true\n"
    for path in paths:
        result = run([*cmd, path], env, expect=False)
        assert result.returncode and b"ca hash mismatch" in result.stderr, result.stderr
        assert not (bad / path.relative_to("/")).exists() and not registered(bad)
        assert not list((bad / "nix/store/.links").glob("*"))
    print("flat and recursive readback shared; wrong CA rejected independently", flush=True)


def reliability(pkg, work):
    source = work / "source"
    source_env = initialize(source, "")
    fixture = work / "bulk"
    fixture.mkdir()
    (fixture / "anchor").write_bytes(b"readback" * 65536)
    # A large, non-sparse tail for repeatable interruption.
    with (fixture / "data").open("wb") as f:
        for _ in range(64):
            f.write(os.urandom(1024 * 1024))
        f.write(b"!")
    name = run([STOCK / "bin/nix-store", "--add", fixture], source_env).stdout.decode().strip()
    assert name.startswith("/nix/store/") and name.endswith("-bulk")
    cache = (work / "cache").as_uri() + "?compression=none"
    run([STOCK / "bin/nix", "copy", "--to", cache, name], source_env)
    (nar,) = (work / "cache/nar").glob("*.nar")
    d = work / "target"
    env = initialize(d, "")
    env.update(NIX_APFS_NAR="1")
    target = d / name.lstrip("/")
    add = [pkg / "bin/nix", "copy", "--from", cache, name]
    verify = [STOCK / "bin/nix-store", "--verify-path", name]
    repair = [pkg / "bin/nix-store", "--option", "substituters", cache, "--repair-path", name]
    stranded = kill_partial(add, d, env)
    assert not registered(d) and not target.exists()
    run(add, env)
    run(verify, env)
    assert (target / "data").stat().st_flags & stat.UF_COMPRESSED
    original = registered(d)
    assert original == registered(source)
    print("partial import unpublished, retry matched the source", flush=True)
    # Use a disposable gcroot in the test Store and collect only this Store.
    run([STOCK / "bin/nix-store", "--add-root", work / "root", "--realise", name], env)
    run([STOCK / "bin/nix-store", "--gc"], env)
    assert not stranded.exists() and target.exists()
    print("abandoned staging directory reclaimed by isolated GC", flush=True)

    def identity():
        st = (target / "data").stat()
        return st.st_dev, st.st_ino, st.st_size, st.st_flags

    before = identity()
    # Repair even a valid path. Both the interrupted and the corrupt repair
    # must leave the existing path in place, including its original inode.
    kill_partial(repair, d, env)
    assert identity() == before and registered(d) == original
    run(verify, env)
    print("interrupted repair preserved valid target and registration", flush=True)
    with nar.open("r+b") as file:
        file.seek(512 * 1024)
        b = file.read(1)
        file.seek(-1, 1)
        file.write(bytes([b[0] ^ 1]))
    r = run(repair, env, expect=False)
    assert r.returncode and b"hash" in r.stderr.lower(), r.stderr[-600:]
    assert identity() == before and registered(d) == original
    run(verify, env)
    with nar.open("r+b") as file:
        file.seek(512 * 1024)
        file.write(b)
        file.seek(-1024, 2)
        tail = file.read()
        file.truncate(file.tell() - 1024)
    r = run(repair, env, expect=False)
    assert r.returncode and identity() == before and registered(d) == original
    run(verify, env)
    with nar.open("ab") as file:
        file.write(tail)
    run(repair, env)
    run(verify, env)
    assert (
        registered(d) == original
        and (target / "data").read_bytes() == (fixture / "data").read_bytes()
    )
    print(
        "corruption and truncation rejected without replacing a good path, retry passed",
        flush=True,
    )
    stale = set((d / "nix/store").glob("tmp-*/x/data"))
    # The input NAR is untouched. Change an already encoded
    # sibling in this test's own private stage while its tail is arriving.
    before = identity()
    proc = sp.Popen(
        repair, env=dict(env, NIX_APFS_NAR_WIDTH="1"), stdout=sp.PIPE, stderr=sp.PIPE
    )
    changed = False
    try:
        deadline = time.monotonic() + 30
        while proc.poll() is None and time.monotonic() < deadline:
            for part in (d / "nix/store").glob("tmp-*/x/data"):
                if part in stale:
                    continue
                anchor = part.parent / "anchor"
                try:
                    st = part.stat()
                    if (
                        st.st_size
                        or not st.st_blocks
                        or not anchor.stat().st_flags & stat.UF_COMPRESSED
                    ):
                        continue
                    anchor.chmod(0o644)
                    anchor.write_bytes(b"private stage readback test")
                    changed = True
                    break
                except FileNotFoundError:
                    continue
            if changed:
                break
            time.sleep(0.001)
        _, error = proc.communicate(timeout=45)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
    assert changed and proc.returncode and b"APFS readback did not match" in error, error[-700:]
    assert identity() == before and registered(d) == original
    run(verify, env)
    print("damaged stage rejected by independent NAR readback before exchange", flush=True)

    # Delay cleanup on purpose. Interrupt just after the repair became
    # visible and verify both an existing reader and newly opened files.
    original_inode = identity()[1]
    target.chmod(0o755)
    for i in range(1536):
        (target / f"obsolete-{i}").touch()
    target.chmod(0o555)
    assert run(verify, env, expect=False).returncode
    with (target / "data").open("rb") as previous:
        proc = sp.Popen(repair, env=env, stdout=sp.PIPE, stderr=sp.PIPE)
        try:
            deadline = time.monotonic() + 30
            while proc.poll() is None and time.monotonic() < deadline:
                # A delete-before-move would break continuous access here.
                if identity()[1] != original_inode:
                    proc.kill()
                    assert proc.wait(timeout=10) == -signal.SIGKILL
                    break
                time.sleep(0.0003)
            else:
                raise RuntimeError(("missed swap", proc.poll()))
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.communicate(timeout=10)
        assert os.fstat(previous.fileno()).st_ino == original_inode
        assert previous.read(1048576) == (target / "data").read_bytes()[:1048576]
    remnants = list((d / "nix/store").glob("tmp-*-apfs/obsolete-*"))
    assert remnants and registered(d) == original
    assert identity()[1] != original_inode and identity()[3] == stat.UF_COMPRESSED
    assert stat.S_IMODE((target / "data").stat().st_mode) == 0o444
    run(verify, env)
    run([STOCK / "bin/nix-store", "--gc"], env)
    assert not any(p.exists() for p in remnants)
    run(verify, env)
    print(
        "post-swap interruption: existing reader alive, new path valid, old stage reclaimed",
        flush=True,
    )
    # Invalid width must fail before publication, with no raw fallback.
    bad = work / "invalid"
    badenv = initialize(bad, "")
    badenv.update(NIX_APFS_NAR="1", NIX_APFS_NAR_WIDTH="9")
    r = run(add, badenv, expect=False)
    assert r.returncode and b"NIX_APFS_NAR_WIDTH" in r.stderr and not registered(bad)
    print("invalid width rejected before registration", flush=True)


def trust(pkg, d):
    paths = packages()[:1]
    cache, public, records = make_cache(d, paths)
    denied = d / "denied"
    env = initialize(denied, "")
    env["NIX_APFS_NAR"] = "1"
    # The cache uses an ephemeral key and this daemon trusts no external key.
    with daemon(pkg, denied, env) as client:
        result = run(
            [STOCK / "bin/nix", "copy", "--no-check-sigs", "--from", cache, *paths],
            client,
            expect=False,
        )
        assert result.returncode and b"signature" in result.stderr.lower(), result.stderr[-700:]
        assert str(paths[0]) not in registered(denied)
    allowed = d / "allowed"
    env = initialize(allowed, public)
    env["NIX_APFS_NAR"] = "1"
    with daemon(pkg, allowed, env) as client:
        run([STOCK / "bin/nix", "copy", "--from", cache, *paths], client)
    assert registered(allowed) == records
    run([STOCK / "bin/nix", "store", "verify", "--all", "--sigs-needed", "1"], env)
    print("untrusted client cannot override signature check, trusted cache passed", flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("binary", type=Path)
    ap.add_argument("--only", choices=("trust", "reliability", "addresses"))
    args = ap.parse_args()
    assert os.geteuid() != 0 and __debug__
    for fn in [trust, reliability, addresses]:
        if args.only and args.only != fn.__name__:
            continue
        with tempfile.TemporaryDirectory(dir="/private/tmp") as d:
            fn(args.binary.resolve(strict=True), Path(d))
