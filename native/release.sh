#!/bin/sh
# Build a local candidate. No remote changes, signing credentials or publication.
set -eu
cd "$(dirname "$0")/.."
test "$(uname -sm)" = "Darwin arm64"
test "$(id -u)" != 0
test -z "$(git status --porcelain)" || { echo "Commit or stash changes first" >&2; exit 1; }
version=$(python3 -c 'import tomllib; print(tomllib.load(open("pyproject.toml","rb"))["project"]["version"])')
name=nix-apfs-compress-$version
out=dist/release
mkdir -p "$out"
tmp=$(mktemp -d dist/package.XXXXXXXX)
trap 'rm -rf "$tmp"' EXIT
export COPYFILE_DISABLE=1
CXX=/usr/bin/clang++ python3 build.py
/usr/bin/codesign --verify --strict dist/apfs-pack
/usr/bin/otool -L dist/apfs-pack | awk 'NR > 1 && $1 !~ /^\/(usr\/lib|System\/Library)\// { exit 1 }'
test "$(python3 -I -S dist/nix-apfs-compress.pyz --version)" = "nix-apfs-compress $version"
mkdir "$tmp/$name"
cp -R LICENSE LICENSES NOTICE.md README.md README.zh-CN.md CHANGELOG.md SECURITY.md docs \
  dist/apfs-pack dist/nix-apfs-compress.pyz "$tmp/$name/"
git rev-parse HEAD > "$tmp/$name/REVISION"
tar -C "$tmp" -czf "$out/$name-arm64-darwin.tar.gz" "$name"
git archive --prefix="$name/" -o "$out/$name-source.tar.gz" HEAD
cd "$out"
shasum -a 256 "$name-arm64-darwin.tar.gz" "$name-source.tar.gz" > SHA256SUMS
shasum -a 256 -c SHA256SUMS
