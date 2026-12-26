#pragma once
#ifdef __APPLE__
#include "apfs-links.hh"
#include "nix/store/posix-fs-canonicalise.hh"
#include "nix/store/pathlocks.hh"
#include "nix/util/file-system.hh"
#include "nix/util/archive.hh"
#include "nix/util/source-path.hh"
#include <stdio.h>
#include "nix/util/hash.hh"

namespace nix::apfsNar {

// The adapter only exists for a Store NAR import. Keep upstream's parsing,
// case handling, exclusive file creation and dirfd-based path confinement.
struct File final : CreateRegularFileSink
{
    CreateRegularFileSink & plain;
    std::unique_ptr<Writer> writer;
    FileKey key;
    int fd = -1;
    std::optional<std::string> small;
    ~File() override;
    explicit File(CreateRegularFileSink & plain) : plain(plain) {}

    void isExecutable() override { key.executable = true; plain.isExecutable(); }
    void preallocateContents(uint64_t size) override
    {
        auto * out = dynamic_cast<FdSink *>(&plain);
        if (!out) throw Error("unexpected Nix restore sink");
        fd = out->fd;
        key.begin(size);
        writer = Writer::start(fd, size);
        if (!writer && key.sink && size && size <= 4096) small.emplace();
        else if (!writer) plain.preallocateContents(size);
    }
    void operator()(std::string_view data) override
    {
        key(data);
        if (small) small->append(data);
        else if (writer) writer->append(data, true);
        else plain(data);
    }
};

struct Tree final : FileSystemObjectSink
{
    FileSystemObjectSink & sink;
    ~Tree() override;
    explicit Tree(FileSystemObjectSink & sink) : sink(sink) {}

    void createRegularFile(const CanonPath & path, fun<void(CreateRegularFileSink &)> func) override
    {
        sink.createRegularFile(path, [&](CreateRegularFileSink & plain) {
            File file(plain);
            func(file);
            file.key.finish();
            if ((file.small || (file.writer && file.writer->buffered()))
                && file.key.linkInto(sink, path)) return;
            if (file.writer) file.writer->finish();
            if (file.small) plain(*file.small);
            file.key.remember(file.fd);
        });
    }
    void createDirectory(const CanonPath & path) override { sink.createDirectory(path); }
    void createDirectory(const CanonPath & path, DirectoryCreatedCallback func) override
    {
        sink.createDirectory(path, [&](FileSystemObjectSink & child, const CanonPath & rel) {
            Tree tree(child);
            func(tree, rel);
        });
    }
    void createSymlink(const CanonPath & path, const std::string & target) override
    {
        sink.createSymlink(path, target);
    }
};

inline void restore(const std::filesystem::path & path, Source & source, bool sync)
{
    RestoreSink sink{sync};
    sink.dstPath = path;
    Tree tree(sink);
    WallTimer timer(current()->timing ? &current()->restoreNs : nullptr);
    parseDump(tree, source);
    current()->encoding = false;
}

// Swap only after the NAR, CA and metadata checks. The target is a
// registered path protected by Nix's output lock and temporary GC root.
inline bool swapRepair(const std::filesystem::path & stage, const std::filesystem::path & target,
    CanonicalizePathMetadataOptions options)
{
    if (!current() || current()->written.empty()) return false;
    struct stat prior{}, fresh{};
    if (::lstat(target.c_str(), &prior) < 0) {
        if (errno == ENOENT) return false;
        throw SysError("checking APFS repair target %s", PathFmt(target));
    }
    check(::lstat(stage.c_str(), &fresh), "stat APFS repair stage");
    // Missing or structurally invalid targets need Nix's ordinary replacement.
    if ((prior.st_mode & S_IFMT) != (fresh.st_mode & S_IFMT)) return false;
    canonicalisePathMetaData(stage, options);
    if (!S_ISDIR(prior.st_mode)) {
        check(::renamex_np(stage.c_str(), target.c_str(), RENAME_SWAP), "swapping APFS file repair");
        return true;
    }
    // Darwin requires write access to BOTH directories for a cross-parent
    // swap. Move the private, verified directory beside its target first.
    // Hold GC's usual inode locks on both sides: after the exchange the
    // outgoing tree inherits the tmp- name. Never chmod the live tree.
    auto from = openDirectory(stage, FinalSymlink::DontFollow);
    auto to = openDirectory(target, FinalSymlink::DontFollow);
    if (!from || !to || !lockFile(from.get(), ltWrite, false) || !lockFile(to.get(), ltWrite, false))
        throw Error("cannot lock directories for APFS repair of %s", PathFmt(target));
    auto sibling = stage.parent_path();
    sibling += "-apfs";
    check(::fchmod(from.get(), 0700), "preparing APFS repair directory");
    check(::renamex_np(stage.c_str(), sibling.c_str(), RENAME_EXCL), "staging APFS repair directory");
    AutoDelete cleanup(sibling);
    check(::fchmod(from.get(), 0555), "setting APFS repair directory permissions");
    check(::renamex_np(sibling.c_str(), target.c_str(), RENAME_SWAP), "swapping APFS directory repair");
    return true;
}

// A false return leaves the caller responsible for its normal CA pass.
// Never feed the original network bytes to either readback sink.
inline bool verify(const std::filesystem::path & path, const Hash & expected, uint64_t size,
    Sink * ca = nullptr, bool flat = false)
{
    auto * session = current();
    if (!session || (session->written.empty() && !(session->links && !session->links->files.empty()))) return false;
    uint64_t verifyNs = 0, hashNs = 0;
    {
        WallTimer timer(session->timing ? &verifyNs : nullptr);
        HashSink hash{expected.algo};
        auto read = [&](Sink & nar, Sink * address) {
            if (!address) return dumpPath(path, nar);
            TeeSink both{nar, *address};
            if (!flat) return dumpPath(path, both);

            SourcePath file = makeFSSourceAccessor(path);
            auto st = file.lstat();
            if (st.type != SourceAccessor::tRegular)
                throw Error("expected a regular file for flat APFS readback");
            uint64_t length = 0;
            file.readFile(both, [&](uint64_t n) {
                length = n;
                regularStart(nar, st.isExecutable, n);
            });
            regularEnd(nar, length);
        };
        if (session->timing) {
            LambdaSink timedNar([&](std::string_view bytes) {
                WallTimer update(&hashNs);
                hash(bytes);
            });
            LambdaSink timedCA([&](std::string_view bytes) {
                WallTimer update(&hashNs);
                (*ca)(bytes);
            });
            read(timedNar, ca ? &timedCA : nullptr);
        } else read(hash, ca);
        auto result = hash.finish();
        if (result.hash != expected || result.numBytesDigested != size)
            throw Error("APFS readback did not match expected NAR for %s", PathFmt(path));
    }
    if (session->timing)
        std::fprintf(stderr, "APFS_TIMING mode=%s bytes=%llu restore=%llu encode=%llu join=%llu cpu=%llu verify=%llu hash=%llu\n",
            ca ? (flat ? "flat" : "recursive") : "nar", (unsigned long long) size,
            (unsigned long long) session->restoreNs, (unsigned long long) session->encodeNs,
            (unsigned long long) session->joinNs, (unsigned long long) session->codecCpuNs.load(),
            (unsigned long long) verifyNs, (unsigned long long) hashNs);
    if (session->links) session->links->verified = true;
    session->report();
    return true;
}

}
#endif
