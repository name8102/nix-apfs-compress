"""Boundary, unchanged-content, deduplication and local build recovery cases on Darwin."""

import argparse
import hashlib
import json
import os
import re
import signal
import stat
import subprocess as sp
import tempfile
import time
from pathlib import Path

from cache35 import MEASURE, STOCK, run
from test_nix35 import environment


def check(binary, d):
    assert d.parent == Path("/private/tmp") and d.resolve() == d
    env = environment(d)
    env.update(NIX_APFS_NAR="1", NIX_APFS_NAR_STATS="1")
    env["NIX_CONFIG"] += "fsync-store-paths = true\nnar-buffer-size = 1048576\n"
    store = d / "store"
    cli = binary / "bin/nix-store"
    stock = STOCK / "bin/nix-store"
    run([cli, "--init"], env)
    assert store.is_dir() and (d / "state/db/db.sqlite").is_file()

    def verify(path):
        assert path.parent == store
        run([stock, "--verify-path", path], env)

    def add(src):
        result = Path(run([cli, "--add", src], env).stdout.decode().strip())
        verify(result)
        return result

    noise = d / "incompressible"
    noise.write_bytes(os.urandom(256 * 1024))
    raw = add(noise)
    assert not raw.stat().st_flags & stat.UF_COMPRESSED
    assert raw.stat().st_blocks <= noise.stat().st_blocks
    assert raw.read_bytes() == noise.read_bytes()
    overflow = d / "inline-overflow"
    overflow.write_bytes(os.urandom(5000) + bytes(9000))
    spilled = add(overflow)
    assert spilled.stat().st_flags & stat.UF_COMPRESSED
    assert spilled.stat().st_blocks * 512 == 8192
    assert spilled.read_bytes() == overflow.read_bytes()
    print("buffered noise saved as plain, inline overflow saved in two fork blocks", flush=True)

    random = d / "low-gain"
    random.write_bytes(os.urandom(220 * 1024) + bytes(36 * 1024))
    writes = []
    for trial in range(3):
        r = run([MEASURE, cli, "--add", random], env)
        assert (b"APFS_NAR files=1 " in r.stderr) == (trial == 0), r.stderr[-500:]
        writes.append(int(re.findall(rb"IO \d+ (\d+)", r.stderr)[-1]))
        p = Path(r.stdout.decode().strip())
        verify(p)
        st = p.stat()
        assert st.st_flags & stat.UF_COMPRESSED and p.read_bytes() == random.read_bytes()
        if trial == 0:
            inode = st.st_ino
        assert st.st_ino == inode
    print(
        "low-gain logical/allocated",
        st.st_size,
        st.st_blocks * 512,
        "three adds disk writes",
        writes,
        flush=True,
    )
    flat = Path(run([cli, "--add-fixed", "sha256", random], env).stdout.decode().strip())
    verify(flat)
    assert (
        flat.stat().st_flags & stat.UF_COMPRESSED and flat.read_bytes() == random.read_bytes()
    )
    computed = run(
        [
            stock,
            "--print-fixed-path",
            "sha256",
            hashlib.sha256(random.read_bytes()).hexdigest(),
            random.name,
        ],
        env,
    )
    assert computed.stdout.decode().strip() == str(flat)
    print("flat content address via NAR: compressed, original path and data", flush=True)

    inputs = d / "boundaries"
    inputs.mkdir()
    for size in [
        0,
        1,
        511,
        512,
        4096,
        4097,
        16383,
        16384,
        16385,
        65535,
        65536,
        65537,
        524287,
        524288,
        524289,
        1048577,
    ]:
        (inputs / str(size)).write_bytes(os.urandom(size))
    (inputs / "inline").write_bytes(b"x" * 16383)
    (inputs / "inline-tiny").write_bytes(b"x" * 511)
    p = add(inputs)

    def compare():
        verify(p)
        for f in inputs.iterdir():
            data = p / f.name
            expected = f.name.startswith("inline") or f.name == "1" or int(f.name) > 524288
            assert bool(data.stat().st_flags & stat.UF_COMPRESSED) == expected, f.name
            assert data.read_bytes() == f.read_bytes()

    compare()
    export = run([stock, "--export", p], env).stdout
    run([cli, "--delete", p], env)
    sp.run(
        [cli, "--import"], env=env, input=export, check=True, timeout=60, capture_output=True
    )
    compare()
    assert run([stock, "--export", p], env).stdout == export
    print("inline and fork boundaries, fsync, piped export/import and exact bytes", flush=True)

    cache = (d / "repair-cache").as_uri() + "?compression=none"
    # Legacy --import may discard CA metadata. Sign this cache explicitly.
    sk, pk = d / "repair-key", d / "repair-public"
    run([stock, "--generate-binary-cache-key", "apfs-repair-1", sk, pk], env)
    run([STOCK / "bin/nix", "copy", "--to", cache + "&secret-key=" + str(sk), flat, p], env)
    sk.unlink()
    env["NIX_CONFIG"] += "trusted-public-keys = " + pk.read_text().strip() + "\n"

    def repair(obj):
        run([cli, "--option", "substituters", cache, "--repair-path", obj], env)
        verify(obj)

    with flat.open("rb") as reader:
        original = os.fstat(reader.fileno()).st_ino
        repair(flat)
        assert flat.stat().st_ino != original and reader.read() == flat.read_bytes()
    assert flat.stat().st_flags & stat.UF_COMPRESSED
    flat.unlink()
    repair(flat)
    assert flat.read_bytes() == random.read_bytes()
    renamed = d / "missing"
    p.chmod(0o755)
    p.rename(renamed)
    repair(p)
    compare()
    print("file-root exchange and missing file/directory repair passed", flush=True)

    # Old and new packages can coexist. Explicit optimisation may choose either
    # representation as the surviving hard link; both NARs must stay valid.
    other = d / "identical"
    other.write_bytes(random.read_bytes())
    old = Path(run([stock, "--add", other], env).stdout.decode().strip())
    before = add(random)
    assert not old.stat().st_flags & stat.UF_COMPRESSED
    run([cli, "--optimise"], env)
    verify(old)
    verify(before)
    assert old.samefile(before) and old.read_bytes() == random.read_bytes()
    print("explicit optimise merged identical old/new paths, both reverified", flush=True)

    def build_cmd(name, script):
        return [
            binary / "bin/nix-build",
            "--no-out-link",
            "-E",
            'derivation {system=builtins.currentSystem;name="'
            + name
            + '";builder="/bin/sh";args=["-ec" '
            + json.dumps(script)
            + "];}",
        ]

    # A compressed first copy becomes the canonical .links inode for both
    # NAR imports and later builds. The NAR executable bit is part of its key.
    auto = dict(
        env,
        NIX_CONFIG=env["NIX_CONFIG"].replace(
            "auto-optimise-store = false", "auto-optimise-store = true"
        ),
    )
    first = d / "first-copy"
    first.mkdir()
    for name, size in [
        ("tiny", 45),
        ("plain", 2048),
        ("inline", 8192),
        ("fork", 196608),
        ("full-batch", 524288),
        ("stream", 1048577),
    ]:
        (first / name).write_bytes(b"D" * size)
    second = d / "second-copy"
    second.mkdir()
    for f in first.iterdir():
        (second / f.name).write_bytes(f.read_bytes())
    (second / "exec").write_bytes((first / "tiny").read_bytes())
    (second / "exec").chmod(0o755)
    a, b = [run([cli, "--add", source], auto) for source in (first, second)]
    one, two = [Path(r.stdout.decode().strip()) for r in (a, b)]
    assert b"APFS_LINKS reused=6 linked=0" in a.stderr, a.stderr[-800:]
    assert b"APFS_LINKS reused=2 linked=5" in b.stderr, b.stderr[-800:]
    assert b"APFS_LEAVES visited=6 early=0" in a.stderr, a.stderr[-800:]
    assert b"APFS_LEAVES visited=2 early=5" in b.stderr, b.stderr[-800:]
    # Compare against the stock single-file NAR hashes, not just our own keys.
    for f in second.iterdir():
        digest = run([STOCK / "bin/nix-hash", "--type", "sha256", "--base32", f], env)
        assert (store / ".links" / digest.stdout.decode().strip()).samefile(two / f.name)
    built = Path(
        run(build_cmd("dedup-build", f'/bin/cp -R "{first}" "$out"'), auto)
        .stdout.decode()
        .strip()
    )
    for path in (one, two, built):
        verify(path)
        for f in first.iterdir():
            target = path / f.name
            assert bool(target.stat().st_flags & stat.UF_COMPRESSED) == (f.name != "plain")
            assert target.samefile(one / f.name) and target.read_bytes() == f.read_bytes()
    assert not (two / "exec").samefile(one / "tiny")
    # Nested paths may reuse the same inode more than once. Never modify a
    # shared inode to canonicalise a new import, even if readback fails.
    nested = d / "nested-copy"
    (nested / "lib").mkdir(parents=True)
    (nested / "test.app/Contents").mkdir(parents=True)
    for rel in ("lib/a", "lib/b", "test.app/Contents/data"):
        (nested / rel).write_bytes((first / "inline").read_bytes())
    result = run([cli, "--add", nested], auto)
    assert b"linked=2" in result.stderr, result.stderr[-800:]
    tree = Path(result.stdout.decode().strip())
    verify(tree)
    for name in ("a", "b"):
        assert (tree / "lib" / name).samefile(one / "inline")
    assert not (tree / "test.app/Contents/data").samefile(one / "inline")

    # Finish child directories after their last entry and flush short plain
    # writes before setting timestamps. Do not follow symlinks out of staging.
    outside = d / "untouched"
    outside.write_bytes(b"not a Store file")
    os.utime(outside, (1234, 1234))
    meta = d / "metadata"
    leaf = meta / "a/b"
    (leaf / "empty").mkdir(parents=True)
    (leaf / "zero").touch()
    (leaf / "short").write_bytes(b"m" * 1234)
    (leaf / "program").write_bytes(b"#! /bin/sh\n" * 800)
    (leaf / "program").chmod(0o755)
    (leaf / "reference").symlink_to(outside)
    (leaf / "broken").symlink_to("missing")
    (leaf / "again").write_bytes((first / "inline").read_bytes())
    for i, config in enumerate((env, auto)):
        meta = meta.rename(d / f"metadata-{i}")
        result = run([cli, "--add", meta], config)
        output = Path(result.stdout.decode().strip())
        verify(output)
        if i:
            assert b"APFS_LEAVES visited=5 early=1" in result.stderr, result.stderr[-800:]
            assert (output / "a/b/again").samefile(one / "inline")
        for node in (output, *output.rglob("*")):
            st = node.lstat()
            assert st.st_mtime_ns == 10**9 and st.st_uid == os.geteuid(), node
            if not stat.S_ISLNK(st.st_mode):
                executable = stat.S_ISDIR(st.st_mode) or node.name == "program"
                assert stat.S_IMODE(st.st_mode) == (0o555 if executable else 0o444), node
        assert outside.stat().st_mtime == 1234 and outside.read_bytes() == b"not a Store file"
    print(
        "canonical nested metadata with and without indexing, symlink targets intact",
        flush=True,
    )

    # Substitute a wrong, same-length anchor in this private store, without
    # ever writing to a live inode. No new path may be published.
    bad = d / "bad-anchor"
    bad.mkdir()
    (bad / "copy").write_bytes((first / "inline").read_bytes())
    digest = run([STOCK / "bin/nix-hash", "--type", "sha256", "--base32", bad / "copy"], env)
    anchor = store / ".links" / digest.stdout.decode().strip()
    assert anchor.samefile(one / "inline")
    anchor.unlink()
    try:
        anchor.write_bytes(b"X" * 8192)
        anchor.chmod(0o444)
        os.utime(anchor, (1, 1))
        fail = run([cli, "--add", bad], auto, expect=False)
        assert fail.returncode and b"APFS readback did not match" in fail.stderr, fail.stderr[
            -800:
        ]
        assert not list(store.glob("*-bad-anchor"))
        assert anchor.stat().st_nlink == 1
        verify(one)
    finally:
        anchor.unlink(missing_ok=True)
        os.link(one / "inline", anchor)
    verify(Path(run([cli, "--add", bad], auto).stdout.decode().strip()))
    run([cli, "--delete", two], env)
    verify(one)
    verify(built)
    print(
        "compressed NAR and build share inodes; executable mode and deletion verified",
        flush=True,
    )

    hole = d / "hole"
    hole.touch()
    os.truncate(hole, 5308416)
    assert hole.stat().st_blocks == 0
    script = rf"""
/bin/mkdir "$out"
/bin/dd if=/dev/zero of="$out/data" bs=65536 count=4
/bin/cp -c "{hole}" "$out/sparse"
/bin/cp "$out/data" "$out/tag"
/usr/bin/xattr -w com.example.nix-apfs-test preserved "$out/tag"
/bin/cp "$out/data" "$out/acl"
/bin/chmod +a 'everyone allow read' "$out/acl"
"""
    metadata = Path(run(build_cmd("attributes", script), env).stdout.decode().strip())
    verify(metadata)
    for f in ["tag", "acl", "sparse", "data"]:
        st = (metadata / f).stat()
        assert bool(st.st_flags & stat.UF_COMPRESSED) == (f == "data"), (f, st)
    assert (
        run(
            ["/usr/bin/xattr", "-p", "com.example.nix-apfs-test", metadata / "tag"], env
        ).stdout.strip()
        == b"preserved"
    )
    assert b"everyone allow read" in run(["/bin/ls", "-le", metadata / "acl"], env).stdout
    assert (metadata / "sparse").stat().st_blocks * 512 < (metadata / "sparse").stat().st_size
    print("local output: xattr, ACL and holes retained, regular sibling compressed", flush=True)

    payload = d / "input"
    with payload.open("wb") as out:
        for _ in range(48):
            out.write(os.urandom(1024 * 1024))
    cmd = build_cmd(
        "interrupted",
        f'/bin/mkdir "$out"; /bin/dd if={payload} of="$out/data" bs=65536; '
        '/bin/dd if=/dev/zero of="$out/zeros" bs=65536 count=8',
    )
    child = sp.Popen(cmd, env=env, stdout=sp.PIPE, stderr=sp.PIPE)
    try:
        deadline = time.monotonic() + 60
        while child.poll() is None and time.monotonic() < deadline:
            for f in store.glob("tmp-*/compressed"):
                try:
                    st = f.stat()
                except FileNotFoundError:
                    continue
                if st.st_blocks > 0 and not st.st_size and not st.st_flags:
                    child.kill()
                    assert child.wait(timeout=10) == -signal.SIGKILL
                    stage = f
                    break
            else:
                time.sleep(0.001)
                continue
            break
        else:
            raise AssertionError(("failed to intercept private build", child.poll()))
    finally:
        if child.poll() is None:
            child.kill()
        child.communicate(timeout=15)
    assert stage.exists()
    (incomplete,) = store.glob("*-interrupted")
    assert run([stock, "--check-validity", incomplete], env, expect=False).returncode
    result = Path(run(cmd, env).stdout.decode().strip())
    verify(result)
    assert result == incomplete
    assert not (result / "data").stat().st_flags & stat.UF_COMPRESSED
    assert (result / "zeros").stat().st_flags & stat.UF_COMPRESSED
    with (result / "data").open("rb") as a, payload.open("rb") as b:
        assert (
            hashlib.file_digest(a, "sha256").digest()
            == hashlib.file_digest(b, "sha256").digest()
        )
    run([stock, "--add-root", d / "survivor", "--realise", result], env)
    run([stock, "--gc"], env)
    verify(result)
    assert not stage.exists()
    print(
        "killed local builder during encode, no valid output, retry and isolated GC passed",
        flush=True,
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("binary", type=Path)
    args = ap.parse_args()
    assert __debug__ and os.geteuid() != 0
    with tempfile.TemporaryDirectory(dir="/private/tmp") as root:
        check(args.binary.resolve(strict=True), Path(root))
