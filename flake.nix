{
  description = "SkyportBot: Skyport Minigames Discord bot";

  # Pinned for discord.py 2.6.4.
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/da6dc0e7b26060f2f71ce3ef7088fb56ee44fa36";

  outputs =
    { self, nixpkgs }:
    let
      system = "x86_64-linux";
      pkgs = nixpkgs.legacyPackages.${system};
      py = pkgs.python3Packages;
      skyport-bot = py.buildPythonApplication {
        pname = "skyport-bot";
        version = "0.1.0";
        pyproject = true;
        src = ./.;
        build-system = [ py.setuptools ];
        dependencies = [ py.discordpy ];
        nativeCheckInputs = [ py.pytestCheckHook ];
        meta.mainProgram = "skyport-bot";
      };
    in
    {
      packages.${system}.default = skyport-bot;
      checks.${system}.default = skyport-bot;
      devShells.${system}.default = pkgs.mkShell {
        packages = [
          (pkgs.python3.withPackages (ps: [
            ps.discordpy
            ps.pytest
          ]))
        ];
      };
    };
}
