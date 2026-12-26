{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.services.nix-apfs-compress;
  supported =
    config.nix.enable
    && pkgs.stdenv.hostPlatform.isDarwin
    && lib.versions.majorMinor config.nix.package.version == "2.35"
    && pkgs.nixVersions ? nixComponents_2_35
    && pkgs.nixVersions ? nix_2_35
    && config.nix.package.outPath == pkgs.nixVersions.nix_2_35.outPath;
  daemon = import ./nix35.nix { inherit pkgs; };
in
{
  options.services.nix-apfs-compress = {
    enable = lib.mkEnableOption "verified APFS compression for the nix-darwin Nix daemon";
    autoOptimise = lib.mkEnableOption "Nix hard-link deduplication for newly registered Store paths";
  };
  config = lib.mkIf cfg.enable {
    environment.systemPackages = [ (pkgs.callPackage ./cli.nix { }) ];
    warnings =
      lib.optional (!supported)
        "APFS daemon compression disabled: select pkgs.nixVersions.nix_2_35 from supported nixpkgs. The standalone CLI remains available.";
    nix.settings.auto-optimise-store = lib.mkIf (supported && cfg.autoOptimise) true;
    launchd.daemons.nix-daemon = lib.mkIf supported {
      command = lib.mkForce (lib.getExe' daemon "nix-daemon");
      serviceConfig.EnvironmentVariables = {
        NIX_APFS_NAR = "1";
        NIX_APFS_RELINK = "1";
      };
    };
  };
}
