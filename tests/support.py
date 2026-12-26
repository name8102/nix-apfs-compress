from nix_apfs_compress.lab import Lab
from nix_apfs_compress.lab import lab as sandbox


class TestStore(Lab):
    def sample(self, name="sample", size=1200000):
        p = self.tmp / name
        p.mkdir()
        (p / "file").write_bytes((b"abcdef" * (size // 6)))
        (p / "sub").mkdir()
        (p / "sub/link").symlink_to("../file")
        return self.add(p)

    def cache(self, item):
        cache = (self.tmp / "cache").as_uri()
        path = "/nix/store/" + item.name
        self.nix(
            "--extra-experimental-features",
            "nix-command",
            "copy",
            "--to",
            cache,
            path,
            tool="nix",
        )
        return [
            "--repair-path",
            path,
            "--option",
            "substituters",
            cache,
            "--option",
            "require-sigs",
            "false",
        ]


def lab():
    return sandbox(TestStore)
