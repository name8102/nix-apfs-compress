# Only the daemon needs to encode. Clients and the installer profile stay upstream.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  supported =
    pkgs.stdenv.hostPlatform.isDarwin
    && lib.versions.majorMinor config.nix.package.version == "2.35"
    && pkgs.nixVersions ? nixComponents_2_35
    && pkgs.nixVersions ? nix_2_35
    && config.nix.package.outPath == pkgs.nixVersions.nix_2_35.outPath;
  daemon = import ./nix35.nix { inherit pkgs; };
in
{
  warnings =
    lib.optional (!supported)
      "APFS encoding is disabled for this Nix version. Rebase and test the Store patch before enabling it again.";
  launchd.daemons.nix-daemon = lib.mkIf supported {
    command = lib.mkForce (lib.getExe' daemon "nix-daemon");
    serviceConfig.EnvironmentVariables = {
      NIX_APFS_NAR = "1";
      NIX_APFS_RELINK = "1";
    };
  };
}
