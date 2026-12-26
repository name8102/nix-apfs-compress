"""Offline paired builds in disposable Cargo targets, never in a real project."""

import hashlib
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from pathlib import Path

cli = Path(__file__).resolve().parents[1] / "dist/nix-apfs-compress.pyz"
manifest = """[package]
name="cold-demo"
edition="2021"
version="0.1.0"
[dependencies]
serde_json="1"
syn={version="2",features=["full"]}
regex="1"
rayon="1"
toml="0.9"
[profile.dev]
incremental=true
debug="line-tables-only"
"""
main = """use rayon::prelude::*;
fn main() {
    let tree=syn::parse_file(include_str!("main.rs")).unwrap();
    let x:toml::Table=toml::from_str(include_str!("../Cargo.toml")).unwrap();
    let p=regex::Regex::new("cold").unwrap();
    assert!(p.is_match(&serde_json::to_string(&x).unwrap()));
    println!("{}", (1..100usize).into_par_iter().sum::<usize>() + tree.items.len() + EDIT);
}
"""


def trial(root, rounds):
    src = root / "src/main.rs"
    src.parent.mkdir()
    src.write_text(main.replace("EDIT", "0"))
    (root / "Cargo.toml").write_text(manifest)
    env = dict(os.environ, RUSTC_WRAPPER="", CARGO_INCREMENTAL="1")
    subprocess.run(["cargo", "generate-lockfile", "--offline"], cwd=root, env=env, check=True)
    targets = ["ordinary", "compressed"]
    times = defaultdict(list)

    def cargo(target, *args):
        subprocess.run(
            ["cargo", *args, "--offline", "--locked", "-q", "--target-dir", target],
            cwd=root,
            env=env,
            check=True,
        )

    def build(target, label, edit):
        start = time.perf_counter()
        cargo(target, "build")
        times[label, target].append(time.perf_counter() - start)
        binary = root / target / "debug/cold-demo"
        assert int(subprocess.check_output([binary])) == 4952 + edit

    for target in targets:
        build(target, "fresh", 0)
    tree = root / targets[1]

    def inventory():
        files = {}
        for p in tree.rglob("*"):
            if p.is_file():
                with p.open("rb") as f:
                    files[p] = (hashlib.file_digest(f, "sha256").digest(), p.stat().st_mtime_ns)
        return files

    before = inventory()
    cmd = [sys.executable, cli, "compact", tree, "--profile", "cargo", "--min-days", "0"]
    start = time.perf_counter()
    result = json.loads(subprocess.check_output([*cmd, "--apply"]))
    print(json.dumps(dict(result, seconds=time.perf_counter() - start)), flush=True)
    assert result["saved_bytes"] and not result["busy"] and before == inventory()
    for i in range(rounds):
        order = targets if i % 2 == 0 else targets[::-1]
        for target in order:
            build(target, "noop", i)
        src.write_text(main.replace("EDIT", str(i + 1)))
        for target in order:
            build(target, "edit", i + 1)
        for target in order:
            cargo(target, "clean", "-p", "cold-demo")
            build(target, "rebuild-package", i + 1)
    for (label, target), values in times.items():
        print(
            json.dumps(
                dict(
                    label=label, target=target, median=statistics.median(values), seconds=values
                )
            )
        )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir="/private/tmp") as work:
        trial(Path(work), 10)
