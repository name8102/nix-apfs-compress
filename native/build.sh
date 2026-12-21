#!/bin/sh
# From any directory. Supply a compatible nixpkgs via NIX_PATH.
set -eu
cd "$(dirname "$0")/.."
mkdir -p build/nar
cd build/nar
build_pair() {
    package=$1 repo=$2 release=$3 sha=$4
    if ! test -f "$release.tgz"; then
        curl -fLsS "https://codeload.github.com/$repo/tar.gz/refs/tags/$release" -o "$release.tgz.part"
        mv "$release.tgz.part" "$release.tgz"
    fi
    echo "$sha  $release.tgz" | shasum -a 256 -c -
    if ! test -d "$package-$release"; then
        tar xzf "$release.tgz"
    fi
    for variant in base apfs; do
        flag=false
        if test "$variant" = apfs; then flag=true; fi
        nix-build ../../nar.nix -A "$package" --arg patched "$flag" \
            --option builders "" --option cores 6 -o "$package-$variant"
    done
}
build_pair lix lix-project/lix 2.92.0 5f54212f2e837b8c1d61a336059356c0da93c1ef33b98956d1d17a3ff804f9bd
build_pair nix NixOS/nix 2.28.5 e8e7adc0e15839fb0765a6725d7b0fe2ccdd835e06ffa3d1e1b1ddd2804a71e6
clang -O2 ../../native/measure.c -o measure
