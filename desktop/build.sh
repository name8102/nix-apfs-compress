#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
export MACOSX_DEPLOYMENT_TARGET=14.0
out="$PWD/build/desktop"
mkdir -p "$out"
flags=(-std=c++20 -O2 -fblocks -Wall -Wextra -Werror -I native)
/usr/bin/clang++ "${flags[@]}" -c desktop/Engine.cc -o "$out/Engine.o"
/usr/bin/clang++ "${flags[@]}" -fobjc-arc -c desktop/Activity.mm -o "$out/Activity.o"
swift=(-swift-version 5 -O -import-objc-header desktop/Engine.h desktop/Service.swift desktop/Discovery.swift desktop/Replacement.swift
       "$out/Engine.o" "$out/Activity.o" -lc++ -lcompression -lz -lsqlite3 -framework CoreServices)
if [[ "${1:-}" == test ]]; then
    /usr/bin/swiftc "${swift[@]}" desktop/Tests/Smoke.swift -o "$out/test"
    exec "$out/test"
fi
app="$out/APFS Compact.app"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources"
/usr/bin/swiftc "${swift[@]}" desktop/Browser.swift desktop/App.swift -o "$app/Contents/MacOS/APFSCompact"
cp desktop/Info.plist "$app/Contents/Info.plist"
/usr/bin/swift desktop/Icon.swift "$out/AppIcon.iconset"
/usr/bin/iconutil -c icns "$out/AppIcon.iconset" -o "$app/Contents/Resources/AppIcon.icns"
/usr/bin/codesign --force --sign - "$app"
/usr/bin/codesign --verify --strict --deep "$app"
echo "$app"
