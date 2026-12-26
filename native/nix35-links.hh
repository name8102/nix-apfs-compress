#pragma once
#ifdef __APPLE__
#include "apfs-nar.hh"
#include "nix/util/archive.hh"
#include "nix/util/hash.hh"
#include "nix/util/file-system.hh"
#include <fcntl.h>
#include <map>

namespace nix::apfsNar {

// Never share a hash across imports. Only publish this index to the optimiser
// after independent NAR readback has verified the actual staged bytes.
struct LinkIndex {
    struct Entry { uint64_t size; bool executable; Hash hash; };
    std::map<std::pair<dev_t, ino_t>, Entry> files;
    const std::filesystem::path & directory;
    bool verified = false;
    size_t hits = 0, linked = 0;

    // Only leaves needing optimisation, relative to the eventual Store root.
    // Never create .links entries until both content checks have succeeded.
    bool queued = false;
    std::string leaves;

    void enqueue(std::string_view prefix, const CanonPath & name)
    {
        if (!queued) return;
        // NAR names have no NUL, slash, "." or "..". Bound extra memory
        // for deeply nested inputs and fall back to the upstream walk.
        if (name.isRoot() || !name.parent()->isRoot()
            || leaves.size() + prefix.size() + name.rel().size() + 1 > 8 * 1024 * 1024) {
            queued = false;
            leaves.clear();
            return;
        }
        leaves.append(prefix).append(name.rel()).push_back('\0');
    }

    template<class Visit>
    static bool visitLeaves(const std::filesystem::path & root, Visit visit)
    {
        auto * index = current() ? current()->links : nullptr;
        if (!index || !index->verified || !index->queued || !current()->metadataReady) return false;
        auto & names = index->leaves;
        size_t count = 0;
        for (size_t pos = 0; pos < names.size();) {
            const char * name = names.c_str() + pos;
            visit(root / name);
            pos += std::strlen(name) + 1;
            ++count;
        }
        if (std::getenv("NIX_APFS_NAR_STATS"))
            std::fprintf(stderr, "APFS_LEAVES visited=%zu early=%zu\n", count, index->linked);
        return true;
    }

    LinkIndex(const std::filesystem::path & dir, bool enabled) : directory(dir)
    {
        if (enabled && current()) current()->links = this;
    }
    ~LinkIndex()
    {
        if (!current() || current()->links != this) return;
        current()->links = nullptr;
        if (std::getenv("NIX_APFS_NAR_STATS"))
            std::fprintf(stderr,"APFS_LINKS reused=%zu linked=%zu\n", hits, linked);
    }

    static std::optional<Hash> lookup(const struct stat & st)
    {
        auto * index = current() ? current()->links : nullptr;
        if (!index || !index->verified || !S_ISREG(st.st_mode)) return {};
        auto it = index->files.find({st.st_dev, st.st_ino});
        if (it == index->files.end() || it->second.size != uint64_t(st.st_size)
            || it->second.executable != bool(st.st_mode & S_IXUSR)) return {};
        ++index->hits;
        return it->second.hash;
    }
};

// The flat CA sink sees only payload; the NAR and optimiser also hash
// the actual executable bit, length, padding and framing.
inline void regularStart(Sink & sink, bool executable, uint64_t size)
{
    sink << narVersionMagic1 << "(" << "type" << "regular";
    if (executable) sink << "executable" << "";
    sink << "contents" << size;
}

inline void regularEnd(Sink & sink, uint64_t size)
{
    writePadding(size, sink);
    sink << ")";
}

struct FileKey {
    std::optional<HashSink> sink;
    std::optional<Hash> hash;
    bool executable = false;
    uint64_t size = 0;

    void begin(uint64_t length)
    {
        if (!current() || !current()->links) return;
        size = length;
        sink.emplace(HashAlgorithm::SHA256);
        regularStart(*sink, executable, length);
    }
    void operator()(std::string_view data)
    {
        if (sink) (*sink)(data);
    }
    void finish()
    {
        if (!sink) return;
        regularEnd(*sink, size);
        hash = sink->finish().hash;
    }
    void remember(const struct stat & st)
    {
        if (hash)
            current()->links->files.insert_or_assign({st.st_dev, st.st_ino},
                LinkIndex::Entry{size, executable, *hash});
    }

    std::filesystem::path anchor() const
    {
        return current()->links->directory / hash->to_string(HashFormat::Nix32, false);
    }

    // Only reuse canonical store files. The subsequent Nix metadata pass
    // must have nothing to change on an inode shared with a live path.
    bool canonical(const struct stat & st) const
    {
        return S_ISREG(st.st_mode) && uint64_t(st.st_size) == size
            && (st.st_mode & 07777) == (executable ? 0555 : 0444)
            && st.st_uid == ::geteuid() && st.st_mtime == 1 && !(st.st_flags & ~UF_COMPRESSED);
    }

    bool existing() const
    {
        struct stat st{};
        return hash && !::lstat(anchor().c_str(), &st) && canonical(st);
    }

    // Keep RestoreSink's exclusive creation and dirfd confinement. Its open
    // fd still refers to the empty placeholder, never to the shared file.
    bool linkInto(FileSystemObjectSink & parent, const CanonPath & path)
    {
        auto * dst = dynamic_cast<RestoreSink *>(&parent);
        if (!hash || !dst || !dst->dirFd || path.isRoot() || !path.parent()->isRoot()
            || dst->dstPath.string().find(".app/Contents") != std::string::npos) return false;
#if NIX_SUPPORT_ACL
        return false; // Canonicalisation may strip extended attributes.
#else
        const auto tmp = ".apfs-link-" + std::to_string(::arc4random()) + "-" + std::to_string(::arc4random());
        int fd = dst->dirFd.get();
        // Inspect the actual link, not a racy pre-GC snapshot of the anchor.
        if (::linkat(AT_FDCWD, anchor().c_str(), fd, tmp.c_str(), 0)) return false;
        struct stat st{};
        if (::fstatat(fd, tmp.c_str(), &st, AT_SYMLINK_NOFOLLOW) || !canonical(st)
            || ::renameat(fd, tmp.c_str(), fd, path.rel_c_str())) {
            check(::unlinkat(fd, tmp.c_str(), 0), "remove unused APFS link");
            return false;
        }
        remember(st);
        ++current()->links->linked;
        return true;
#endif
    }
};
}
#endif
