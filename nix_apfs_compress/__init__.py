"""Verified APFS compression for existing Nix store paths."""

try:
    from ._version import VERSION
except ModuleNotFoundError:
    import tomllib
    from pathlib import Path

    VERSION = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())[
        "project"
    ]["version"]
