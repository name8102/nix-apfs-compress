# Test the module's version guard alone, without evaluating a host configuration.
{ pkgs }:
let
  inherit (pkgs) lib;
  official = pkgs.nixVersions.nix_2_35;
  candidate = import ./nix35.nix { inherit pkgs; };
  run =
    packages: selected:
    let
      state =
        (lib.evalModules {
          specialArgs.pkgs = packages;
          modules = [
            ./darwin.nix
            {
              options = {
                nix.package = lib.mkOption { type = lib.types.raw; };
                warnings = lib.mkOption {
                  type = lib.types.listOf lib.types.str;
                  default = [ ];
                };
                launchd.daemons.nix-daemon = {
                  command = lib.mkOption { type = lib.types.str; };
                  serviceConfig.EnvironmentVariables = lib.mkOption {
                    type = lib.types.attrsOf lib.types.str;
                    default = { };
                  };
                };
              };
              config.nix.package = selected;
              config.launchd.daemons.nix-daemon.command = "upstream";
              config.launchd.daemons.nix-daemon.serviceConfig.EnvironmentVariables.OTHER = "kept";
            }
          ];
        }).config;
      job = state.launchd.daemons.nix-daemon;
    in
    {
      inherit (job) command;
      env = job.serviceConfig.EnvironmentVariables;
      warnings = builtins.length state.warnings;
    };
  disabled = {
    command = "upstream";
    env.OTHER = "kept";
    warnings = 1;
  };
  enabled = run pkgs official;
in
assert enabled.command == lib.getExe' candidate "nix-daemon";
assert
  enabled.env == {
    OTHER = "kept";
    NIX_APFS_NAR = "1";
  };
assert enabled.warnings == 0;
assert run pkgs (official // { version = "2.35.7+2"; }) == enabled;
assert run pkgs (official // { version = "2.36.0"; }) == disabled;
assert run pkgs (official // { outPath = "/different"; }) == disabled;
assert run (pkgs // { nixVersions = { }; }) official == disabled;
assert run (pkgs // { stdenv.hostPlatform.isDarwin = false; }) official == disabled;
{
  inherit enabled;
  fallbacks = [
    "version"
    "custom-package"
    "missing-components"
    "non-Darwin"
  ];
}
