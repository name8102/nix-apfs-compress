{
  lib,
  stdenv,
  python3,
  zlib,
  sqlite,
}:
stdenv.mkDerivation {
  pname = "nix-apfs-compress";
  version = (builtins.fromTOML (builtins.readFile ../pyproject.toml)).project.version;
  src = lib.fileset.toSource {
    root = ../.;
    fileset = lib.fileset.unions [
      ../build.py
      ../pyproject.toml
      ../nix_apfs_compress
      ./apfs-nar.hh
      ./nix35-pool.hh
      ./backfill.cc
      ./cold.hh
      ./cold-index.hh
    ];
  };

  buildInputs = [
    zlib
    sqlite
  ];
  nativeBuildInputs = [ python3 ];
  buildPhase = "python3 build.py";
  installPhase = ''
    mkdir -p "$out/bin" "$out/libexec"
    cp dist/{apfs-pack,nix-apfs-compress.pyz} "$out/libexec/"
    cat > "$out/bin/nix-apfs-compress" <<SCRIPT
    #!${stdenv.shell}
    exec ${python3}/bin/python3 -I -S "$out/libexec/nix-apfs-compress.pyz" "\$@"
    SCRIPT
    chmod +x "$out/bin/nix-apfs-compress"
  '';
  doInstallCheck = true;
  installCheckPhase = ''
    "$out/bin/nix-apfs-compress" --help
    test -x "$out/libexec/apfs-pack"
  '';
  meta = {
    platforms = lib.platforms.darwin;
    mainProgram = "nix-apfs-compress";
    license = lib.licenses.mit;
  };
}
