#pragma once
#ifdef __APPLE__
#include "apfs-restore.hh"
#include "nix/util/file-system.hh"
#include "nix/util/signals.hh"
#include <fcntl.h>
#include <sys/acl.h>
#include <unistd.h>

namespace nix::apfsNar {

// Only operate on the newly built, UID-checked output while the build still
// holds its path locks. Keep hard links, sparse files and special metadata.
inline bool eligible(const struct stat & st)
{
    return S_ISREG(st.st_mode) && st.st_nlink == 1 && st.st_uid == ::geteuid()
        && !st.st_flags && Writer::accepts(st.st_size)
        && st.st_blocks * 512 >= st.st_size;
}

inline bool hasExtraMetadata(int fd)
{
    // macOS may automatically assign its own provenance attribute to every
    // file. Do not copy or synthesize it. Compare the two fds before rename.
    constexpr char provenance[] = "com.apple.provenance";
    char names[sizeof(provenance)]{};
    auto n = ::flistxattr(fd, names, sizeof(names), 0);
    if (n != 0 && (n != sizeof(provenance) || std::memcmp(names, provenance, sizeof(names)))) return true;
    auto acl = ::acl_get_fd_np(fd, ACL_TYPE_EXTENDED);
    if (!acl) return errno != ENOENT;
    acl_entry_t entry;
    bool present = ::acl_get_entry(acl, ACL_FIRST_ENTRY, &entry) == 0;
    ::acl_free(acl);
    return present;
}

inline bool sameProvenance(int src, int dst)
{
    constexpr auto key = "com.apple.provenance";
    std::array<char, 128> a{}, b{};
    auto n = ::fgetxattr(src, key, a.data(), a.size(), 0, 0);
    if (n < 0) return errno == ENOATTR;
    return n == ::fgetxattr(dst, key, b.data(), b.size(), 0, 0)
        && std::memcmp(a.data(), b.data(), static_cast<size_t>(n)) == 0;
}

inline void compressFile(const std::filesystem::path & path, int stage, const struct stat & prior)
{
    AutoCloseFD dir{::open(path.parent_path().c_str(), O_RDONLY | O_CLOEXEC | O_DIRECTORY | O_NOFOLLOW_ANY)};
    if (!dir) throw SysError("opening APFS output directory");
    const auto name = path.filename();
    AutoCloseFD src{::openat(dir.get(), name.c_str(), O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK)};
    if (!src) throw SysError("opening APFS output file");
    struct stat st{};
    check(::fstat(src.get(), &st), "stat APFS input");
    if (!eligible(st) || prior.st_ino != st.st_ino || prior.st_dev != st.st_dev)
        throw Error("APFS build output changed during compression");
    if (hasExtraMetadata(src.get())) return;

    // The staging directory is a private, GC-locked directory on the store
    // volume. No predictable temporary file is created in a builder's tree.
    AutoCloseFD dst{::openat(stage, "compressed", O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600)};
    if (!dst) throw SysError("creating APFS output file");
    auto writer = sameProvenance(src.get(), dst.get()) ? Writer::start(dst.get(), st.st_size) : nullptr;
    FileKey key;
    if (writer) {
        key.executable = st.st_mode & S_IXUSR;
        key.begin(st.st_size);
        writer->readFrom(src.get(), [] { checkInterrupt(); }, key);
        key.finish();
        key.remember(st);
    }
    if (!writer || (writer->buffered() && key.existing()) || !writer->finish(false)) {
        check(::unlinkat(stage, "compressed", 0), "removing unused APFS output");
        return;
    }
    struct stat newSt{};
    check(::fstat(dst.get(), &newSt), "stat compressed output");
    if (newSt.st_blocks >= st.st_blocks) {
        current()->written.erase({newSt.st_dev, newSt.st_ino});
        check(::unlinkat(stage, "compressed", 0), "removing unprofitable APFS output");
        return;
    }
    key.remember(newSt);
    if (newSt.st_gid != st.st_gid)
        check(::fchown(dst.get(), st.st_uid, st.st_gid), "set APFS output group");
    check(::fchmod(dst.get(), st.st_mode & 0777), "set APFS output mode");
    dst.close();

    struct stat now{}, parent{};
    check(::fstatat(dir.get(), name.c_str(), &now, AT_SYMLINK_NOFOLLOW), "recheck APFS output");
    if (st.st_dev != now.st_dev || st.st_ino != now.st_ino || !eligible(now)
        || st.st_size != now.st_size || st.st_mtimespec.tv_sec != now.st_mtimespec.tv_sec
        || st.st_mtimespec.tv_nsec != now.st_mtimespec.tv_nsec)
        throw Error("APFS output changed before replacement");
    check(::fstat(dir.get(), &parent), "stat APFS parent");
    bool unlock = ::geteuid() && !(parent.st_mode & S_IWUSR);
    if (unlock) check(::fchmod(dir.get(), (parent.st_mode & 0777) | S_IWUSR), "unlock APFS parent");
    int rc = ::renameat(stage, "compressed", dir.get(), name.c_str());
    int saved = errno;
    if (unlock) check(::fchmod(dir.get(), parent.st_mode & 0777), "restore APFS parent mode");
    if (rc < 0) throw SysError(saved, "replacing APFS build output");
}

template<class GetStage>
void compressBuilt(const std::filesystem::path & path, GetStage & getStage)
{
    checkInterrupt();
    struct stat st{};
    check(::lstat(path.c_str(), &st), "stat APFS build output");
    if (S_ISDIR(st.st_mode)) {
        // Do not modify an APFS directory while enumerating it.
        std::vector<std::filesystem::path> children;
        for (const auto & entry : DirectoryIterator{path}) children.push_back(entry.path());
        for (const auto & child : children) compressBuilt(child, getStage);
    } else if (eligible(st)) {
        compressFile(path, getStage(), st);
    }
}
}
#endif
