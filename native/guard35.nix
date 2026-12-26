# Exercise the real module both ways; the stock client must never change.
{ pkgs, nix-darwin }:
let
  inherit (pkgs) lib;
  official = pkgs.nixVersions.nix_2_35;
  cli = pkgs.callPackage ./cli.nix { };
  daemon = import ./nix35.nix { inherit pkgs; };
  host =
    enable: autoOptimise: selected:
    (nix-darwin.lib.darwinSystem {
      modules = [
        ./darwin.nix
        {
          nixpkgs.pkgs = pkgs;
          system.stateVersion = 6;
          nix.package = selected;
          services.nix-apfs-compress = { inherit enable autoOptimise; };
          launchd.daemons.nix-daemon.serviceConfig.EnvironmentVariables.OTHER = "kept";
        }
      ];
    }).config;
  off = host false true official;
  active = host true true official;
  custom = host true true (
    official.overrideAttrs (old: {
      pname = "custom-nix";
    })
  );
  unsupported = host true true (official // { version = "2.36.0"; });
  revision = host true false (official // { version = "2.35.7+2"; });
  plain = host true false official;
  job = c: c.launchd.daemons.nix-daemon;
  stock =
    c:
    !((job c).serviceConfig.EnvironmentVariables ? NIX_APFS_NAR)
    && !((job c).serviceConfig.EnvironmentVariables ? NIX_APFS_RELINK)
    && !(c.nix.settings.auto-optimise-store or false);
  installed = c: builtins.any (x: x.outPath == cli.outPath) c.environment.systemPackages;
in
assert stock off && !installed off;
assert stock unsupported && installed unsupported;
assert stock custom;
assert installed active;
assert (job revision).command == (job active).command;
assert (job off).command == (job unsupported).command;
assert (job custom).command != (job active).command;
assert active.nix.package.outPath == official.outPath;
assert active.nix.settings.auto-optimise-store;
assert !(plain.nix.settings.auto-optimise-store or false);
assert (job active).command == lib.getExe' daemon "nix-daemon";
assert (job active).serviceConfig.EnvironmentVariables.OTHER == "kept";
assert (job active).serviceConfig.EnvironmentVariables.NIX_APFS_NAR == "1";
assert (job active).serviceConfig.EnvironmentVariables.NIX_APFS_RELINK == "1";
pkgs.runCommand "darwin-module-check" { nativeBuildInputs = [ pkgs.python3 ]; } ''
  python3 - <<'PYTHON'
  import plistlib
  from pathlib import Path
  def job(system):
      return plistlib.loads((Path(system) / "Library/LaunchDaemons/org.nixos.nix-daemon.plist").read_bytes())
  before = job("${off.system.build.toplevel}")
  after = job("${active.system.build.toplevel}")
  assert "${official}/bin/nix-daemon" in before["ProgramArguments"][-1], before["ProgramArguments"]
  assert "${daemon}/bin/nix-daemon" in after["ProgramArguments"][-1]
  for key in ("NIX_APFS_NAR", "NIX_APFS_RELINK"):
      assert key not in before["EnvironmentVariables"]
      assert after["EnvironmentVariables"].pop(key) == "1"
  after["ProgramArguments"] = before["ProgramArguments"]
  assert before == after
  PYTHON
  touch "$out"
''
