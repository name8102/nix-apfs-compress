{
  pkgs,
  patch ? ../patches/nix-2.35.6.patch,
}:
let
  components = pkgs.nixVersions.nixComponents_2_35;
  patched = components.overrideScope (
    _final: prev: {
      nix-store = prev.nix-store.overrideAttrs (old: {
        buildInputs = (old.buildInputs or [ ]) ++ [ pkgs.zlib ];
        patches = (old.patches or [ ]) ++ [ patch ];
        patchFlags = [ "-p3" ];
      });
    }
  );
in
assert pkgs.stdenv.hostPlatform.isDarwin;
assert pkgs.lib.versions.majorMinor components.version == "2.35";
patched.nix-everything
