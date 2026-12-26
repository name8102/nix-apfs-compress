"""Generate self-contained patches against unmodified upstream release trees."""

import difflib
from pathlib import Path

root = Path(__file__).resolve().parents[1]
writer = (root / "native/apfs-nar.hh").read_text()


def generate(release):
    lix = release.startswith("lix")
    src = root / "build/nar" / release
    prefix = "lix" if lix else "src"
    out = []

    def patch(name, old, new):
        path = prefix + "/" + name
        out.extend(
            difflib.unified_diff(
                old.splitlines(True),
                new.splitlines(True),
                fromfile="a/" + path if old else "/dev/null",
                tofile="b/" + path,
            )
        )

    def edit(name, *repls):
        old = (src / prefix / name).read_text()
        new = old
        for before, after in repls:
            if new.count(before) != 1 and not (
                "canonicalisePathMetaData(realPath" in before and new.count(before) == 2
            ):
                raise ValueError((name, before, new.count(before)))
            new = new.replace(before, after, 1)
        patch(name, old, new)

    patch("libutil/nix35-pool.hh", "", (root / "native/nix35-pool.hh").read_text())
    patch("libutil/apfs-nar.hh", "", writer)
    define = (
        "namespace nix {\n",
        """#include "apfs-nar.hh"

namespace nix {
#ifdef __APPLE__
apfsNar::Session *& apfsNar::current()
{
    static thread_local Session *slot = nullptr;
    return slot;
}
#endif
""",
    )
    if lix:
        edit(
            "libutil/archive.cc",
            define,
            (
                "        AutoCloseFD fd;\n",
                """        AutoCloseFD fd;
#ifdef __APPLE__
        std::unique_ptr<apfsNar::Writer> compressed;
#endif
""",
            ),
            (
                "            maybePreallocateContents(size);",
                """#ifdef __APPLE__
            compressed = apfsNar::Writer::start(this->fd.get(), size);
            if (compressed) return;
#endif
            maybePreallocateContents(size);""",
            ),
            (
                "            fd.close();",
                """#ifdef __APPLE__
            if (compressed) compressed->finish();
#endif
            fd.close();""",
            ),
            (
                "            writeFull(fd.get(), data);",
                """#ifdef __APPLE__
            if (compressed) return compressed->append(data);
#endif
            writeFull(fd.get(), data);""",
            ),
        )
        edit(
            "libutil/meson.build",
            (
                "  libutil_settings_headers,\n  dependencies : [",
                "  libutil_settings_headers,\n  link_args : host_machine.system() == 'darwin' ? ['-lcompression', '-lz'] : [],\n  dependencies : [",
            ),
        )
    else:
        edit(
            "libutil/fs-sink.cc",
            define,
            (
                "    AutoCloseFD fd;",
                """    AutoCloseFD fd;
#ifdef __APPLE__
    std::unique_ptr<apfsNar::Writer> compressed;
#endif""",
            ),
            (
                "    func(crf);\n}\n\nvoid RestoreRegularFile::isExecutable",
                """    func(crf);
#ifdef __APPLE__
    if (crf.compressed) crf.compressed->finish();
#endif
}

void RestoreRegularFile::isExecutable""",
            ),
            (
                "    if (!restoreSinkSettings.preallocateContents)",
                """#ifdef __APPLE__
    compressed = apfsNar::Writer::start(fd.get(), len);
    if (compressed) return;
#endif
    if (!restoreSinkSettings.preallocateContents)""",
            ),
            (
                "    writeFull(fd.get(), data);",
                """#ifdef __APPLE__
    if (compressed) return compressed->append(data);
#endif
    writeFull(fd.get(), data);""",
            ),
        )
        edit(
            "libutil/meson.build",
            (
                "link_args: linker_export_flags,",
                "link_args: linker_export_flags + (host_machine.system() == 'darwin' ? ['-lcompression', '-lz'] : []),",
            ),
        )
    inc = ("namespace nix {\n", '#include "../libutil/apfs-nar.hh"\n\nnamespace nix {\n')
    preserve = (
        "if (lchflags(path.c_str(), 0))",
        "if (!apfsNar::preserve(path.c_str()) && lchflags(path.c_str(), 0))",
    )
    if not lix:
        edit("libstore/posix-fs-canonicalise.cc", inc, preserve)
    indent = " " * (12 if lix else 16)
    restore = indent + (
        "restorePath(realPath, wrapperSource);"
        if lix
        else "restorePath(realPath, wrapperSource, settings.fsyncStorePaths);"
    )
    canonical = indent + (
        "canonicalisePathMetaData(realPath, {});"
        if lix
        else "canonicalisePathMetaData(realPath);"
    )
    check = (
        "HashSink readback(HashType::SHA256);\n    readback << dumpPath(realPath);"
        if lix
        else "HashSink readback(HashAlgorithm::SHA256);\n    dumpPath(realPath, readback);"
    )
    verify = (
        """if (!apfsImport.written.empty()) {
    """
        + check
        + """
    if (readback.finish() != hashResult)
        throw Error("APFS readback did not match the imported NAR");
}
apfsImport.report();"""
    )
    edit(
        "libstore/local-store.cc",
        inc,
        *([preserve] if lix else []),
        (
            restore,
            "#ifdef __APPLE__\n"
            + indent
            + "apfsNar::Session apfsImport;\n#endif\n"
            + restore
            + "\n#ifdef __APPLE__\n"
            + indent
            + "apfsImport.encoding = false;\n#endif",
        ),
        (
            canonical + "\n",
            canonical
            + "\n#ifdef __APPLE__\n"
            + "\n".join(indent + line for line in verify.splitlines())
            + "\n#endif\n",
        ),
    )
    (root / "patches" / (release + ".patch")).write_text("".join(out))


for release in ("lix-2.92.0", "nix-2.28.5"):
    generate(release)
