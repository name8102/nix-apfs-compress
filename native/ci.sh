#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
test "$(uname -sm)" = "Darwin arm64"
actionlint
gitleaks git --redact --log-opts=--all
nixfmt --check flake.nix native/*.nix
ruff check build.py nix_apfs_compress tests native/enospc.py
sh native/validate35.sh
