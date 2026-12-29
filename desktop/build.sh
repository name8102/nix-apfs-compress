#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
MACOSX_DEPLOYMENT_TARGET=$(/usr/bin/plutil -extract LSMinimumSystemVersion raw desktop/Info.plist)
export MACOSX_DEPLOYMENT_TARGET
pin="${XDG_CONFIG_HOME:-$HOME/.config}/apfs-compact/macos-signing.sha1"
identity=-
if [[ "${1:-}" != test && ( -e "$pin" || -L "$pin" ) ]]; then
    identity=$(cat "$pin")
    if [[ ! "$identity" =~ ^[a-fA-F0-9]{40}$ ]]; then
        echo "Expected a code signing certificate fingerprint in $pin" >&2
        exit 1
    fi
fi

sign() {
    local target="$1" id="$2" requirement="identifier \"$2\""
    if [[ "$identity" != - ]]; then
        requirement+=" and certificate leaf = H\"$identity\""
    fi
    /usr/bin/codesign --force --identifier "$id" --options runtime --timestamp=none --sign "$identity" "$target"
    /usr/bin/codesign --verify --deep --strict --all-architectures -R="$requirement" "$target"
}

out="$PWD/build/desktop"
mkdir -p "$out"
flags=(-std=c++20 -O2 -fblocks -Wall -Wextra -Werror -I native)
once="$out/once/apfs-compact-once"
mkdir -p "$out/once"
/usr/bin/clang++ "${flags[@]}" desktop/Admin.cc -lcompression -lz -o "$once"
/usr/bin/clang++ "${flags[@]}" -c desktop/AdminLaunch.cc -o "$out/AdminLaunch.o"
/usr/bin/clang++ "${flags[@]}" -c desktop/Engine.cc -o "$out/Engine.o"
/usr/bin/clang++ "${flags[@]}" -fobjc-arc -c desktop/Activity.mm -o "$out/Activity.o"
# Unlike clang, swiftc otherwise picks the host OS even with the environment variable set.
swift=(-target "$(uname -m)-apple-macosx$MACOSX_DEPLOYMENT_TARGET" -swift-version 5 -O -import-objc-header desktop/Engine.h
       desktop/Service.swift desktop/Signature.swift desktop/Batch.swift desktop/Discovery.swift desktop/Replacement.swift desktop/Admin.swift
       desktop/Browser.swift desktop/Statistics.swift desktop/App.swift
       "$out/Engine.o" "$out/Activity.o" "$out/AdminLaunch.o" -lc++ -lcompression -lz -lsqlite3 -framework CoreServices)
if [[ "${1:-}" == test ]]; then
    if "$once" single Fixture.app 1 2 3 >/dev/null; then
        echo "The worker must reject an unprivileged invocation" >&2
        exit 1
    fi
    /usr/bin/clang++ "${flags[@]}" desktop/Tests/Session.cc -lcompression -lz -o "$out/test-session"
    "$out/test-session"
    /usr/bin/clang -O2 -Wall -Wextra -Werror desktop/Tests/Fixture.c -o "$out/fixture"
    /usr/bin/swiftc "${swift[@]}" -D TESTING desktop/Tests/{Smoke,Layout}.swift -o "$out/test"
    exec "$out/test" "$out/fixture"
fi
sign "$once" io.github.name8102.APFSCompact.once
app="$out/APFS Compact.app"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources"
cp LICENSE "$app/Contents/Resources/LICENSE.txt"
/usr/bin/swiftc "${swift[@]}" -o "$app/Contents/MacOS/APFSCompact"
info="$app/Contents/Info.plist"
cp desktop/Info.plist "$info"
hash=$(/usr/bin/shasum -a 256 "$once" | cut -d' ' -f1)
/usr/bin/plutil -insert ACAdminSHA256 -string "$hash" "$info"
if [[ "${1:-}" == admin ]]; then
    store=$(nix store add-path --name apfs-compact-once "$out/once")
    root="$HOME/Library/Application Support/APFS Compact/Tools"
    mkdir -p "$root"
    nix build --out-link "$root/once" "$store"
    cmp "$once" "$store/apfs-compact-once"
    /usr/bin/plutil -insert ACAdminTool -string "$store/apfs-compact-once" "$info"
fi
/usr/bin/swift desktop/Icon.swift "$out/AppIcon.iconset"
/usr/bin/iconutil -c icns "$out/AppIcon.iconset" -o "$app/Contents/Resources/AppIcon.icns"
sign "$app" io.github.name8102.APFSCompact
echo "$app"
