"""Produce the production Nix patch against the nixpkgs Nix 2.35.6 tree."""

import difflib
import sys
from pathlib import Path

repo = Path(__file__).resolve().parents[1]
src = (Path(sys.argv[1]) if len(sys.argv) > 1 else repo / "build/nix35/src") / "src/libstore"
out = []


def diff(file, old, new):
    path = "src/libstore/" + file
    out.extend(
        difflib.unified_diff(
            old.splitlines(True),
            new.splitlines(True),
            fromfile="a/" + path if old else "/dev/null",
            tofile="b/" + path,
        )
    )


def edit(file, *changes):
    original = text = (src / file).read_text()
    for before, after in changes:
        if text.count(before) != 1:
            raise ValueError((file, before, text.count(before)))
        text = text.replace(before, after)
    diff(file, original, text)


writer = (repo / "native/apfs-nar.hh").read_text()
writer = writer.replace(
    "#include <algorithm>", '#include "nix/util/error.hh"\n#include <algorithm>'
)
writer = writer.replace(
    "throw std::system_error(errno, std::generic_category(), what);",
    'throw SysError("%s", what);',
).replace("throw std::runtime_error(", "throw Error(")
writer = writer.replace('"nix35-pool.hh"', '"apfs-pool.hh"')
diff("apfs-nar.hh", "", writer)
for name in ("restore", "output", "pool", "links"):
    diff("apfs-" + name + ".hh", "", (repo / f"native/nix35-{name}.hh").read_text())

edit(
    "meson.build",
    (
        "  link_args : linker_export_flags,",
        "  link_args : linker_export_flags + (host_machine.system() == 'darwin' ? ['-lcompression', '-lz'] : []),",
    ),
)
# Clearing UF_COMPRESSED can expose an empty data fork. This also affects
# files cloned by the builder, including hard links to a compressed clone.
# Run only after Nix's normal ownership check, never on an unrelated inode.
canonical = "posix-fs-canonicalise.cc"
source = (src / canonical).read_text()
flags = source[source.index("#ifdef __APPLE__") : source.index("    auto st = lstat(path);")]
assert "lchflags(path.c_str(), 0)" in flags
mark = "    inodesSeen.insert(Inode(st.st_dev, st.st_ino));"
edit(
    canonical,
    ("namespace nix {", '#include "apfs-nar.hh"\n\nnamespace nix {'),
    (flags, ""),
    (
        mark,
        """#ifdef __APPLE__
    // Do not clear UF_COMPRESSED on regular files: APFS may otherwise
    // expose the empty data fork of an existing compressed clone.
    const auto keep = S_ISREG(st.st_mode) ? st.st_flags & UF_COMPRESSED : 0U;
    if (!apfsNar::preserve(st) && st.st_flags != keep && lchflags(path.c_str(), keep)) {
        if (errno != ENOTSUP)
            throw SysError("clearing flags of path %1%", PathFmt(path));
    }
#endif

"""
        + mark,
    ),
)

primary = "                restorePath(tempPath, wrapperSource, config->getLocalSettings().fsyncStorePaths);"
secondary = (
    "        restorePath(tempPath, bothSource, dumpMethod, localSettings.fsyncStorePaths);"
)
edit(
    "local-store.cc",
    (
        "namespace nix {",
        """#include "apfs-restore.hh"

namespace nix {
#ifdef __APPLE__
apfsNar::File::~File() = default;
apfsNar::Tree::~Tree() = default;

apfsNar::Session *& apfsNar::current()
{
    static thread_local Session * slot = nullptr;
    return slot;
}
#endif""",
    ),
    (
        primary,
        """#ifdef __APPLE__
                apfsNar::Session apfsImport;
                apfsNar::LinkIndex apfsLinks(linksDir, !repair && config->getLocalSettings().autoOptimiseStore);
                if (apfsNar::current())
                    apfsNar::restore(tempPath, wrapperSource, config->getLocalSettings().fsyncStorePaths);
                else
#endif
    """
        + primary,
    ),
    (
        "                if (info.ca) {",
        """#ifdef __APPLE__
                // Git uses a distinct tree representation. Flat and recursive
                // CA imports share their readback with the NAR verifier below.
                if (!info.ca || info.ca->method.getFileIngestionMethod() == FileIngestionMethod::Git)
                    apfsNar::verify(tempPath, info.narHash, info.narSize);
#endif
                if (info.ca) {""",
    ),
    (
        "                            dumpPath(sourcePath, caSink, (FileSerialisationMethod) fim);",
        """#ifdef __APPLE__
                            if (!apfsNar::verify(tempPath, info.narHash, info.narSize, &caSink,
                                    fim == FileIngestionMethod::Flat))
#endif
                                dumpPath(sourcePath, caSink, (FileSerialisationMethod) fim);""",
    ),
    (
        """                /* Delete the path for good measure even if not repairing. */
                deletePath(realPath);

                /* Move the temporary path we restored above. */
                moveFile(tempPath, realPath);""",
        """#ifdef __APPLE__
                if (!repair || !apfsNar::swapRepair(tempPath, realPath,
                        {NIX_WHEN_SUPPORT_ACLS(config->getLocalSettings().ignoredAcls)}))
#endif
                {
                    deletePath(realPath);
                    moveFile(tempPath, realPath);
                }""",
    ),
    (
        "    if (!inMemoryAndDontNeedRestore) {",
        """#ifdef __APPLE__
    apfsNar::Session apfsImport;
    apfsNar::LinkIndex apfsLinks(linksDir, !repair && localSettings.autoOptimiseStore);
    // Stage compressed additions privately and check before replacing a repair target.
    bool apfsArchive = apfsNar::current() && dumpMethod == FileSerialisationMethod::NixArchive;
#endif
    if (!inMemoryAndDontNeedRestore) {""",
    ),
    (
        secondary,
        """#ifdef __APPLE__
        if (apfsArchive)
            apfsNar::restore(tempPath, bothSource, localSettings.fsyncStorePaths);
        else
#endif
    """
        + secondary,
    ),
    (
        """            deletePath(realPath);

            autoGC();

            if (inMemoryAndDontNeedRestore) {""",
        """#ifdef __APPLE__
            // When Nix already has the entire NAR, wait for both validity
            // checks before allocating storage or starting any encoders.
            if (apfsArchive && inMemoryAndDontNeedRestore) {
                StringSource dumpSource{dump};
                std::tie(tempDir, tempDirFd) = createTempDirInStore();
                delTempDir = std::make_unique<AutoDelete>(tempDir);
                tempPath = tempDir / "x";
                apfsNar::restore(tempPath, dumpSource, localSettings.fsyncStorePaths);
                apfsNar::verify(tempPath, dumpHash, size);
                inMemoryAndDontNeedRestore = false;
            }
            bool exchanged = repair && apfsArchive && apfsNar::swapRepair(tempPath, realPath,
                {NIX_WHEN_SUPPORT_ACLS(localSettings.ignoredAcls)});
            if (!exchanged)
#endif
                deletePath(realPath);

            autoGC();

            if (inMemoryAndDontNeedRestore) {""",
    ),
    (
        """                /* Move the temporary path we restored above. */
                moveFile(tempPath, realPath);""",
        """                /* Move the temporary path we restored above. */
#ifdef __APPLE__
                if (!exchanged)
#endif
                    moveFile(tempPath, realPath);""",
    ),
    *[
        (
            call,
            "#ifdef __APPLE__\n"
            + indent + "if (apfsImport.metadataReady)\n"
            + indent + "    canonicaliseTimestampAndPermissions(realPath);\n"
            + indent + "else\n#endif\n    " + call,
        )
        for indent, call in [
            (
                " " * 16,
                "                canonicalisePathMetaData(realPath, {NIX_WHEN_SUPPORT_ACLS(config->getLocalSettings().ignoredAcls)});",
            ),
            (
                " " * 12,
                """            canonicalisePathMetaData(
                realPath, {NIX_WHEN_SUPPORT_ACLS(localSettings.ignoredAcls)}); // FIXME: merge into restorePath""",
            ),
        ]
    ],
    (
        "    auto [dumpHash, size] = hashSink->finish();",
        """    auto [dumpHash, size] = hashSink->finish();
#ifdef __APPLE__
    if (apfsArchive && !inMemoryAndDontNeedRestore) apfsNar::verify(tempPath, dumpHash, size);
#endif""",
    ),
)

edit(
    "unix/build/derivation-builder.cc",
    (
        '#  include "darwin-derivation-builder.hh"',
        '#  include "darwin-derivation-builder.hh"\n#  include "apfs-output.hh"',
    ),
    (
        "\n        /* FIXME: set proper permissions in restorePath() so",
        """
#ifdef __APPLE__
        // The builder has exited, UID validation and all output rewrites
        // are complete, and newInfo describes the original logical bytes.
        apfsNar::Session apfsOutput;
        apfsNar::LinkIndex apfsLinks(store.linksDir, buildMode == bmNormal && localSettings.autoOptimiseStore);
        if (apfsNar::current() && buildMode != bmCheck) {
            AutoCloseFD stageFd;
            AutoDelete cleanup;
            auto getStage = [&]() {
                if (!stageFd) {
                    auto [stage, fd] = store.createTempDirInStore();
                    cleanup = AutoDelete(stage);
                    stageFd = std::move(fd);
                }
                return stageFd.get();
            };
            apfsNar::compressBuilt(actualPath, getStage);
            apfsOutput.encoding = false;
        }
#endif
        /* FIXME: set proper permissions in restorePath() so""",
    ),
    (
        "        /* Calculate where we'll move the output files.",
        """#ifdef __APPLE__
        apfsNar::verify(actualPath, newInfo.narHash, newInfo.narSize);
#endif
        /* Calculate where we'll move the output files.""",
    ),
)
hash_file = "hashPath(makeFSSourceAccessor(path), FileSerialisationMethod::NixArchive, HashAlgorithm::SHA256).hash"
edit(
    "optimise-store.cc",
    ("namespace nix {", '#include "apfs-links.hh"\n\nnamespace nix {'),
    (
        r'    if (std::regex_search(path.string(), std::regex("\\.app/Contents/.+$"))) {',
        r'''    static const std::regex appContents("\\.app/Contents/.+$");
    if (path.native().find(".app/Contents/") != std::string::npos
        && std::regex_search(path.native(), appContents)) {''',
    ),
    (
        "    /* Maybe delete the link, if it has been corrupted. */",
        """#ifdef __APPLE__
    // A verified new file normally has no anchor. Try creating it once;
    // existing anchors, repair and races retain upstream handling.
    if (!repair && apfsNar::current() && apfsNar::current()->metadataReady
        && apfsNar::current()->links && apfsNar::current()->links->verified
        && S_ISREG(st.st_mode) && !::link(path.c_str(), linkPath.c_str())) {
        inodeHash.insert(st.st_ino);
        return;
    }
#endif
    /* Maybe delete the link, if it has been corrupted. */""",
    ),
    (
        """    if (config->getLocalSettings().autoOptimiseStore)
        optimisePath_(nullptr, stats, path, inodeHash, repair);""",
        """    if (config->getLocalSettings().autoOptimiseStore) {
#ifdef __APPLE__
        if (!repair && apfsNar::LinkIndex::visitLeaves(path, [&](const auto & leaf) {
            optimisePath_(nullptr, stats, leaf, inodeHash, repair);
        })) return;
#endif
        optimisePath_(nullptr, stats, path, inodeHash, repair);
    }""",
    ),
    (
        """        std::filesystem::create_hard_link(linkPath, tempLink);
        inodeHash.insert(st.st_ino);""",
        """        std::filesystem::create_hard_link(linkPath, tempLink);
        // Only the anchor inode is indexed. The outgoing inode may still
        // have other references after replacing a shared representation.
        inodeHash.insert(stLink->st_ino);""",
    ),
    (
        "Hash hash = " + hash_file + ";",
        """Hash hash = [&]() {
#ifdef __APPLE__
        if (auto cached = apfsNar::LinkIndex::lookup(st)) return *cached;
#endif
        return """
        + hash_file
        + """;
    }();""",
    ),
)
(repo / "patches/nix-2.35.6.patch").write_text("".join(out))
