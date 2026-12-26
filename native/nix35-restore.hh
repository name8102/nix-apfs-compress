#pragma once
#ifdef __APPLE__
#include "apfs-links.hh"
#include "nix/store/posix-fs-canonicalise.hh"
#include "nix/store/pathlocks.hh"
#include "nix/util/file-system.hh"
#include "nix/util/archive.hh"
#include "nix/util/source-path.hh"
#include <stdio.h>
#include <sys/attr.h>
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

// The fd still names our exclusive, private object. Combine mode and
// timestamp in one metadata update, then validate the resulting inode.
// Any unsupported case keeps Nix's full canonicalisation pass.
inline struct stat finishMetadata(int fd, bool directory, bool executable, bool root = false)
{
    auto & ready = current()->metadataReady;
    // Darwin requires a writable directory for a cross-parent rename.
    // Only the root moves. Seal it at its final name or before repair swap.
    const uint32_t mode = root ? 0700 : (directory || executable ? 0555 : 0444);
    if (ready) {
        struct attrlist attrs{};
        attrs.bitmapcount = ATTR_BIT_MAP_COUNT;
        attrs.commonattr = ATTR_CMN_MODTIME | ATTR_CMN_ACCESSMASK;
        struct { struct timespec modified; uint32_t access; } values{{1, 0}, mode};
        if (::fsetattrlist(fd, &attrs, &values, sizeof(values), 0)) ready = false;
    }
    struct stat st{};
    check(::fstat(fd, &st), "stat restored APFS object");
    if (ready) {
        if (directory ? !S_ISDIR(st.st_mode) : !S_ISREG(st.st_mode) || st.st_nlink != 1)
            throw Error("unexpected APFS staging inode");
        const auto flags = preserve(st) ? UF_COMPRESSED : 0U;
        if (st.st_flags != flags || st.st_uid != ::geteuid()
            || (st.st_mode & 07777) != mode || st.st_mtime != 1 || st.st_mtimespec.tv_nsec)
            ready = false;
    }
    return st;
}

struct Tree final : FileSystemObjectSink
{
    FileSystemObjectSink & sink;
    ~Tree() override;
    std::string prefix;
    explicit Tree(FileSystemObjectSink & sink, std::string prefix = {})
        : sink(sink), prefix(std::move(prefix)) {}

    void createRegularFile(const CanonPath & path, fun<void(CreateRegularFileSink &)> func) override
    {
        sink.createRegularFile(path, [&](CreateRegularFileSink & plain) {
            File file(plain);
            func(file);
            file.key.finish();
            // A successful early link already names a canonical anchor.
            // Never flush or change metadata on its discarded placeholder.
            if ((file.small || (file.writer && file.writer->buffered()))
                && !prefix.starts_with("Contents/") && file.key.linkInto(sink, path)) return;
            if (file.writer) file.writer->finish();
            if (file.small) plain(*file.small);
            if (current()->metadataReady || file.key.hash) {
                // RestoreSink normally flushes after this callback. A later
                // buffered write would invalidate the canonical timestamp.
                dynamic_cast<FdSink &>(plain).flush();
                file.key.remember(finishMetadata(file.fd, false, file.key.executable));
            }
            if (current()->links) current()->links->enqueue(prefix, path);
        });
    }
    void createDirectory(const CanonPath & path) override
    {
        current()->metadataReady = false;
        sink.createDirectory(path);
    }
    void createDirectory(const CanonPath & path, DirectoryCreatedCallback func) override
    {
        sink.createDirectory(path, [&](FileSystemObjectSink & child, const CanonPath & rel) {
            std::string next;
            if (current()->links && current()->links->queued && !path.isRoot())
                next = prefix + std::string(path.rel()) + "/";
            Tree tree(child, std::move(next));
            func(tree, rel);
            // Child creation changes the directory mtime, so finish last.
            if (current()->metadataReady) {
                auto & dst = dynamic_cast<RestoreSink &>(child);
                finishMetadata(dst.dirFd.get(), true, true, path.isRoot());
            }
        });
    }
    void createSymlink(const CanonPath & path, const std::string & target) override
    {
        sink.createSymlink(path, target);
        if (current()->links) current()->links->enqueue(prefix, path);
        if (!current()->metadataReady) return;
        auto & dst = dynamic_cast<RestoreSink &>(sink);
        struct stat st{};
        const struct timespec times[2] = {{0, UTIME_OMIT}, {1, 0}};
        if (path.isRoot() || !path.parent()->isRoot() || !dst.dirFd
            || ::utimensat(dst.dirFd.get(), path.rel_c_str(), times, AT_SYMLINK_NOFOLLOW)
            || ::fstatat(dst.dirFd.get(), path.rel_c_str(), &st, AT_SYMLINK_NOFOLLOW)
            || !S_ISLNK(st.st_mode) || st.st_flags || st.st_uid != ::geteuid() || st.st_mtime != 1)
            current()->metadataReady = false;
    }
};

inline void restore(const std::filesystem::path & path, Source & source, bool sync)
{
    RestoreSink sink{sync};
    sink.dstPath = path;
    Tree tree(sink);
    struct statfs fs{};
    current()->apfsStage = !::statfs(path.parent_path().c_str(), &fs)
        && !std::strcmp(fs.f_fstypename, "apfs");
#if !NIX_SUPPORT_ACL
    current()->metadataReady = current()->apfsStage;
    if (current()->links) current()->links->queued = current()->metadataReady;
#endif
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
    if (!current()->metadataReady) canonicalisePathMetaData(stage, options);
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
