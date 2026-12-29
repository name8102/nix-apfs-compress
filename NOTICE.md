# Licensing and attribution

Independent original code and documentation are covered by the [MIT license](LICENSE).
This includes APFS Compact, the standalone CLI, APFS codec and Darwin packaging.
The desktop ZIP includes the MIT license inside the app and no Nix binary.

[Nix](https://github.com/NixOS/nix/tree/2.35.6) is by Eelco Dolstra and the
Nix contributors. The upstream source, excerpts and modifications to upstream
files in [the patch](patches/nix-2.35.6.patch) and its [generator](native/patch35.py)
retain Nix's [GNU LGPL 2.1](LICENSES/Nix-LGPL-2.1.txt) terms and attribution.
The MIT license does not replace those terms. Standalone headers embedded by
the generator are also available separately under MIT.

The CLI archive does not ship Nix. To obtain the exact nixpkgs-prepared
source use `nix build .#upstream`; the patch and build recipe are in this
repository. Do not redistribute daemon binaries as MIT-only CLI artifacts.
