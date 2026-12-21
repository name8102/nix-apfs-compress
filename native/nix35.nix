{
  pkgs,
  patch ? ../patches/nix-2.35.6.patch,
}:
let
  components = pkgs.nixVersions.nixComponents_2_35;
  patched = components.overrideScope (
    _final: prev: {
      nix-store = prev.nix-store.overrideAttrs (old: {
        patches = (old.patches or [ ]) ++ [ patch ];
        patchFlags = [ "-p3" ];
      });
    }
  );
in
assert pkgs.stdenv.hostPlatform.isDarwin;
assert components.version == "2.35.6";
patched.nix-everything
