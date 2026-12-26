#!/bin/sh
# No system launchd operation or activation. Run as a normal user on macOS.
set -eu
cd "$(dirname "$0")/.."
test "$(uname -s)" = Darwin
test "$(id -u)" != 0
export PYTHONDONTWRITEBYTECODE=1
out=build/nix35
mkdir -p "$out"
bin=${NIX_APFS_TEST_PACKAGE:-$out/patched}
stock=${NIX_APFS_STOCK:-/run/current-system/sw}
system=
uids=0
bench=0
while [ "$#" -gt 0 ]; do
    case "$1" in
        --binary) bin=$2; shift 2 ;;
        --system) system=$2; shift 2 ;;
        --cross-uid) uids=1; shift ;;
        --bench) bench=1; shift ;;
        *) echo 'usage: sh native/validate35.sh [--binary path] [--system path] [--cross-uid] [--bench]' >&2; exit 2 ;;
    esac
done
test -x "$bin/bin/nix-daemon"
"$bin/bin/nix" --version | grep -Eq '^nix \(Nix\) 2\.35\.'
"$stock/bin/nix" --version | grep -Eq '^nix \(Nix\) 2\.35\.'
python3 -B -c 'import sys; assert sys.version_info >= (3,11) and __debug__'
cc -Wall -Wextra -Werror -O2 native/measure.c -o "$out/measure"
cc -Wall -Wextra -Werror -O2 native/worker-memory.c -o "$out/worker-memory"
for sanitizer in thread address,undefined; do
    c++ -std=c++20 -g -O1 -fsanitize="$sanitizer" -fno-sanitize-recover=all \
        native/check-pool.cc -o "$out/pool-$sanitizer"
    "$out/pool-$sanitizer"
    c++ -std=c++20 -g -O1 -Wall -Wextra -Werror -fsanitize="$sanitizer" -fno-sanitize-recover=all \
        native/check-writer.cc -lcompression -lz -o "$out/writer-$sanitizer"
    "$out/writer-$sanitizer"
done
python3 -B native/test_nix35.py --stock --binary "$stock"
python3 -B native/test_nix35.py --binary "$bin"
python3 -B native/edge35.py "$bin"
python3 -B build.py
NIX_APFS_TEST_PACKAGE="$bin" python3 -B -m unittest discover
python3 -B native/fault35.py "$bin"
if [ -n "$system" ]; then
    python3 -B native/launch35.py "$bin" "$system"
fi
if [ "$uids" = 1 ]; then
    # Only this opt-in case uses the system daemon to build a new test derivation.
    python3 -B native/uids35.py "$bin"
fi
if [ "$bench" = 1 ]; then
    dir=$(mktemp -d "$out/trials.XXXXXXXX")
    echo "Benchmark logs in $dir"
    python3 -B native/cache35.py --binary "$bin" --rounds 6 >"$dir/signed.jsonl"
    python3 -B native/stress35.py "$bin" --rounds 6 >"$dir/stress.jsonl"
    python3 -B native/stress35.py "$bin" --independent --rounds 6 >"$dir/disjoint.jsonl"
    python3 -B native/stream35.py "$bin" >"$dir/stream.jsonl"
    python3 -B native/links35.py "$bin" >"$dir/links.jsonl"
    python3 -B native/read35.py "$bin" >"$dir/read.jsonl"
    python3 -B native/report35.py "$dir/signed.jsonl" "$dir/stress.jsonl" "$dir/disjoint.jsonl"
else
    python3 -B native/cache35.py --binary "$bin" --quick
fi
