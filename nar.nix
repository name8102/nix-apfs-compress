{ pkgs ? import <nixpkgs> {}, base ? ./build/nar, patched ? false }:
let
  opts = { enableDocumentation=false; withAWS=false; };
  mk = name: version: package: (package.override opts).overrideAttrs (old: {
    inherit version;
    src = base + "/${name}-${version}";
    nativeBuildInputs = if name == "lix" then builtins.filter (d: !(pkgs.lib.hasPrefix "git-" (d.name or ""))) old.nativeBuildInputs else old.nativeBuildInputs;
    postPatch = (old.postPatch or "") + pkgs.lib.optionalString (name == "lix") ''
      sed -i -e '/^        \.maxdepth = 20,/d' -e 's/^        \.cols =/        .term = { .cols =/' -e 's/^        \.vmargin = 0,/        .vmargin = 0 }, .maxdepth = 20,/' lix/libcmd/markdown.cc
    '';
    patches = pkgs.lib.optional patched (./patches + "/${name}-${version}.patch");
    doCheck = false;
    doInstallCheck = false;
    mesonFlags = builtins.filter (f: !(pkgs.lib.hasPrefix "-Ddtrace" f || pkgs.lib.hasPrefix "-Dunit-tests" f || pkgs.lib.hasPrefix "-Denable-tests" f)) old.mesonFlags
       ++ (if name=="lix" then [ "-Denable-tests=false" ] else [ "-Dunit-tests=false" ]);
    ninjaFlags = [];
    mesonBuildType = "release";
    NIX_LDFLAGS = "";
  });
in {
  lix = mk "lix" "2.92.0" pkgs.lixPackageSets.lix_2_93.lix;
  nix = mk "nix" "2.28.5" pkgs.nixVersions.nix_2_28;
}
