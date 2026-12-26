#!/bin/sh
# Local-only candidate. Build from the same immutable tree as the source tarball.
set -eu
cd "$(dirname "$0")/.."
test "$(uname -sm)" = "Darwin arm64"
test "$(id -u)" != 0
test -z "$(git status --porcelain)" || { echo "Commit or stash changes first" >&2; exit 1; }
revision=$(git rev-parse HEAD)
tmp=$(mktemp -d /private/tmp/nix-apfs-release.XXXXXXXX)
trap 'rm -rf "$tmp"' EXIT
export COPYFILE_DISABLE=1
printf '%s\n' "$revision" > "$tmp/REVISION"
version=$(python3 -I -S -c 'import tomllib; print(tomllib.load(open("pyproject.toml","rb"))["project"]["version"])')
name=nix-apfs-compress-$version
mkdir "$tmp/source" "$tmp/cli" "$tmp/artifacts"
archive() {
    git -c tar.umask=0022 archive --format=tar.gz --prefix="$name/" --add-file="$tmp/REVISION" "$@"
}
source="$tmp/source/$name"
archive -o "$tmp/artifacts/$name-source.tar.gz" "$revision"
tar -C "$tmp/source" -xzf "$tmp/artifacts/$name-source.tar.gz"
(
    cd "$source"
    nix flake check --offline --no-update-lock-file
    CXX=/usr/bin/clang++ python3 -I -S build.py
)
archive -o "$tmp/artifacts/$name-arm64-darwin.tar.gz" \
    --add-file="$source/dist/apfs-pack" --add-file="$source/dist/nix-apfs-compress.pyz" \
    "$revision" LICENSE LICENSES NOTICE.md README.md README.zh-CN.md CHANGELOG.md SECURITY.md CONTRIBUTING.md docs
tar -C "$tmp/cli" -xzf "$tmp/artifacts/$name-arm64-darwin.tar.gz"
(
    cd "$tmp/cli/$name"
    cmp REVISION "$source/REVISION"
    /usr/bin/codesign --verify --strict apfs-pack
    /usr/bin/otool -L apfs-pack > "$tmp/deps"
    awk 'NR > 1 && $1 !~ /^\/(usr\/lib|System\/Library)\// { exit 1 } END { if (NR < 2) exit 1 }' "$tmp/deps"
    test "$(python3 -I -S nix-apfs-compress.pyz --version)" = "nix-apfs-compress $version"
    python3 -I -S nix-apfs-compress.pyz doctor
    # Exercise helper discovery from the extracted pyz, not the checkout.
    python3 -I -S - <<'PY'
import os, stat, subprocess, sys, tempfile
from pathlib import Path

with tempfile.TemporaryDirectory(dir="/private/tmp") as root:
    fixture = Path(root) / "cold"
    data = b"nix-apfs-compress test " * 4096
    fixture.write_bytes(data)
    fixture.chmod(0o444)
    os.utime(fixture, (1, 1))
    subprocess.run([sys.executable, "-I", "-S", "nix-apfs-compress.pyz",
                    "compact", root, "--apply"], check=True)
    st = fixture.stat()
    if not (st.st_flags & stat.UF_COMPRESSED and st.st_mtime == 1
            and stat.S_IMODE(st.st_mode) == 0o444 and fixture.read_bytes() == data):
        raise SystemExit("extracted CLI failed the APFS round trip")
PY
)
(
    cd "$tmp/artifacts"
    shasum -a 256 "$name-arm64-darwin.tar.gz" "$name-source.tar.gz" > SHA256SUMS
    shasum -a 256 -c SHA256SUMS
)
# Never collect archives from a previous revision or unrelated files in dist/.
out="dist/release/$revision"
mkdir -p dist/release
if test -e "$out"; then
    diff -qr "$tmp/artifacts" "$out"
else
    mv "$tmp/artifacts" "$out"
fi
echo "Verified candidate: $out"
