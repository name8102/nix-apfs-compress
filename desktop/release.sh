#!/bin/bash
# Build only the portable desktop app. Never publish the local admin build.
set -euo pipefail
cd "$(dirname "$0")/.."
[[ "$(uname -sm)" == "Darwin arm64" && "$(id -u)" != 0 ]]
[[ -z "$(git status --porcelain)" ]] || { echo "Commit or stash changes first" >&2; exit 1; }
revision=$(git rev-parse HEAD)
out="$PWD/dist/desktop/$revision"
[[ ! -e "$out" ]] || { echo "Already packaged: $out" >&2; exit 1; }
tmp=$(mktemp -d /private/tmp/apfs-compact.XXXXXXXX)
trap 'rm -rf "$tmp"' EXIT
mkdir "$tmp"/{source,config,artifacts,check}
git archive "$revision" | tar -C "$tmp/source" -xf -

# An empty configuration prevents a personal signing pin from entering the build.
export XDG_CONFIG_HOME="$tmp/config"
cd "$tmp/source"
info=desktop/Info.plist
version=$(/usr/bin/plutil -extract CFBundleShortVersionString raw "$info")
minimum=$(/usr/bin/plutil -extract LSMinimumSystemVersion raw "$info")
/usr/bin/plutil -insert ACSourceRevision -string "$revision" "$info"
desktop/build.sh

zip="APFS-Compact-$version-arm64.zip"
/usr/bin/ditto -c -k --norsrc --keepParent "build/desktop/APFS Compact.app" "$tmp/artifacts/$zip"
/usr/bin/ditto -x -k "$tmp/artifacts/$zip" "$tmp/check"
app="$tmp/check/APFS Compact.app"
plist="$app/Contents/Info.plist"
exe="$app/Contents/MacOS/APFSCompact"
/usr/bin/codesign --verify --deep --strict --all-architectures \
    -R='identifier "io.github.name8102.APFSCompact"' "$app"
/usr/bin/codesign -dv "$app" 2>&1 | grep -Fx 'Signature=adhoc'
[[ "$(/usr/bin/plutil -extract ACSourceRevision raw "$plist")" == "$revision" ]]
if /usr/bin/plutil -extract ACAdminTool raw "$plist" >/dev/null 2>&1; then
    echo "Unexpected local worker reference" >&2
    exit 1
fi
[[ "$(find "$app" -type f -perm -111)" == "$exe" ]]
cmp LICENSE "$app/Contents/Resources/LICENSE.txt"
[[ "$(/usr/bin/lipo -archs "$exe")" == arm64 ]]
[[ "$(/usr/bin/otool -l "$exe" | awk '$1 == "minos" {print $2}')" == "$minimum" ]]
/usr/bin/otool -L "$exe" | awk 'NR > 1 && $1 !~ /^\/(usr\/lib|System\/Library)\// {exit 1} END {if (NR < 2) exit 1}'
cd "$tmp/artifacts"
/usr/bin/shasum -a 256 "$zip" > SHA256SUMS
/usr/bin/shasum -a 256 -c SHA256SUMS
mkdir -p "$(dirname "$out")"
mv "$tmp/artifacts" "$out"
echo "APFS Compact $version (macOS $minimum+, arm64): $out"
