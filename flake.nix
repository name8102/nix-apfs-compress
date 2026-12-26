{
  description = "Verified APFS compression for Nix and cold development caches";
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/cdaea047fcab9e534ffff5011e32872ec500665d";
  inputs.nix-darwin = {
    url = "github:LnL7/nix-darwin/01dde221faa09bec1d8a34520c7dfba645eacb13";
    inputs.nixpkgs.follows = "nixpkgs";
  };

  outputs =
    {
      self,
      nixpkgs,
      nix-darwin,
    }:
    let
      system = "aarch64-darwin";
      pkgs = import nixpkgs { inherit system; };
      cli = pkgs.callPackage ./native/cli.nix { };
      daemon = import ./native/nix35.nix { inherit pkgs; };
      stock = pkgs.nixVersions.nix_2_35;
      upstream = stock.src;
    in
    {
      darwinModules.default = ./native/darwin.nix;
      packages.${system} = {
        inherit
          cli
          daemon
          stock
          upstream
          ;
        default = cli;
      };
      checks.${system} = {
        inherit cli daemon;
        patch = pkgs.runCommand "check-apfs-nix-patch" { nativeBuildInputs = [ pkgs.python3 ]; } ''
          mkdir native patches
          cp ${./native}/*.hh ${./native}/patch35.py native/
          python3 native/patch35.py ${upstream}
          cmp patches/nix-2.35.6.patch ${./patches/nix-2.35.6.patch}
          touch "$out"
        '';
        module = import ./native/guard35.nix { inherit pkgs nix-darwin; };
      };
      devShells.${system}.default = pkgs.mkShellNoCC {
        packages = with pkgs; [
          python3
          jq
          ripgrep
          ruff
          actionlint
          gitleaks
          nixfmt
          stock
        ];
        NIX_APFS_STOCK = stock;
        NIX_APFS_TEST_PACKAGE = daemon;
        NIX_APFS_JQ = "${pkgs.jq}/bin/jq";
        NIX_APFS_RG = "${pkgs.ripgrep}/bin/rg";
      };
      formatter.${system} = pkgs.nixfmt;
    };
}
