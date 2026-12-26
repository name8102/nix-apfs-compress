#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
test "$(uname -sm)" = "Darwin arm64"
actionlint
gitleaks git --redact --log-opts=--all
nixfmt --check flake.nix native/*.nix
ruff check build.py nix_apfs_compress tests native/enospc.py native/cache35.py native/stress35.py native/tree35.py native/report35.py
sh native/validate35.sh
python3 native/stress35.py "$NIX_APFS_TEST_PACKAGE" --independent --clients 8 --rounds 1 --compression none
python3 native/stress35.py "$NIX_APFS_TEST_PACKAGE" --independent --clients 8 --rounds 1 --compression none --timing
