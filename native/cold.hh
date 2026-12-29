#pragma once
// Explicit, non-root use outside the Store. Never feed mutable personal
// directories to the Store transaction engine, or follow links out of a tree.
#include <CommonCrypto/CommonDigest.h>
#include <dirent.h>
#include <sys/acl.h>
#include <sys/attr.h>
#include <sys/file.h>
#include <ctime>
#include <iostream>
#include "cold-index.hh"

namespace cold {
using namespace nix::apfsNar;

struct Fd {
    int fd;
    explicit Fd(int fd) : fd(fd) {}
    Fd(const Fd &) = delete;
    ~Fd() { if (fd >= 0) ::close(fd); }
};

inline bool sameTime(timespec a, timespec b)
{
    return a.tv_sec == b.tv_sec && a.tv_nsec == b.tv_nsec;
}

inline bool same(const struct stat &a, const struct stat &b)
{
    return a.st_dev == b.st_dev && a.st_ino == b.st_ino && a.st_mode == b.st_mode
        && a.st_size == b.st_size && a.st_nlink == b.st_nlink && a.st_flags == b.st_flags
        && a.st_uid == b.st_uid && a.st_gid == b.st_gid && sameTime(a.st_mtimespec, b.st_mtimespec);
}

// Counting cloned blocks as freeable can turn a nominal saving into a loss.
inline bool privateBlocks(int fd, uint64_t allocated)
{
    struct attrlist query{};
    query.bitmapcount = ATTR_BIT_MAP_COUNT;
    query.commonattr = ATTR_CMN_RETURNED_ATTRS;
    query.forkattr = ATTR_CMNEXT_PRIVATESIZE;
    struct __attribute__((packed)) { uint32_t size; attribute_set_t got; uint64_t bytes; } result{};
    return !::fgetattrlist(fd, &query, &result, sizeof(result), FSOPT_ATTR_CMN_EXTENDED)
        && result.size == sizeof(result) && (result.got.forkattr & ATTR_CMNEXT_PRIVATESIZE)
        && result.bytes >= allocated;
}

// Do not remove system-assigned labels, even on a new staging inode.
enum class Metadata { simple, acl, macl, extra, error };

inline Metadata metadata(int fd)
{
    auto acl = ::acl_get_fd_np(fd, ACL_TYPE_EXTENDED);
    if (acl) {
        acl_entry_t entry;
        int rc = ::acl_get_entry(acl, ACL_FIRST_ENTRY, &entry);
        int err = errno;
        ::acl_free(acl);
        if (!rc) return Metadata::acl;
        if (err != ENOENT) return Metadata::error;
    } else if (errno != ENOENT) return Metadata::error;
    char names[512];
    auto n = ::flistxattr(fd, names, sizeof(names), 0);
    if (n < 0) return errno == ERANGE ? Metadata::extra : Metadata::error;
    bool extra = false;
    for (ssize_t i = 0; i < n;) {
        auto len = ::strnlen(names+i, n-i);
        if (len == static_cast<size_t>(n-i)) return Metadata::error;
        std::string_view name(names+i, len);
        if (name == "com.apple.macl") return Metadata::macl;
        if (name != "com.apple.provenance") extra = true;
        i += len + 1;
    }
    return extra ? Metadata::extra : Metadata::simple;
}

enum class Origin { same, different, error };

inline Origin provenance(int a, int b)
{
    constexpr auto key = "com.apple.provenance";
    char x[128], y[128];
    auto n = ::fgetxattr(a, key, x, sizeof(x), 0, 0);
    if (n < 0 && errno != ENOATTR) return Origin::error;
    auto m = ::fgetxattr(b, key, y, sizeof(y), 0, 0);
    if (m < 0 && errno != ENOATTR) return Origin::error;
    if (n != m || (n > 0 && std::memcmp(x, y, n))) return Origin::different;
    return Origin::same;
}

struct Hash {
    CC_SHA256_CTX ctx;
    Hash() { CC_SHA256_Init(&ctx); }
    void operator()(std::string_view bytes)
    {
        CC_SHA256_Update(&ctx, bytes.data(), static_cast<CC_LONG>(bytes.size()));
    }
    auto finish()
    {
        std::array<unsigned char, CC_SHA256_DIGEST_LENGTH> bytes;
        CC_SHA256_Final(bytes.data(), &ctx);
        return bytes;
    }
};

inline std::string temporaryName()
{
    return ".apfs-compact-" + std::to_string(::arc4random()) + "-" + std::to_string(::arc4random());
}

// Create one private directory on the selected volume, outside the candidate
// subtrees. Sibling files in existing directories can acquire additional MACLs.
// Never strip a label or treat a labelled source as an ordinary cache file.
struct Workspace {
    int root;
    std::string name;
    Fd dir{-1};

    explicit Workspace(int root) : root(root) {}
    Workspace(const Workspace &) = delete;

    int open()
    {
        if (dir.fd >= 0) return dir.fd;
        name = temporaryName();
        check(::mkdirat(root, name.c_str(), 0700), "create private staging directory");
        dir.fd = ::openat(root, name.c_str(), O_RDONLY | O_DIRECTORY | O_CLOEXEC | O_NOFOLLOW);
        check(dir.fd, "open private staging directory");
        struct stat st{};
        check(::fstat(dir.fd, &st), "stat private staging directory");
        if (st.st_uid != ::geteuid() || (st.st_mode & 0777) != 0700)
            throw std::runtime_error("unsafe staging directory");
        return dir.fd;
    }

    ~Workspace()
    {
        // Never recursively clean up: a failed exchange may retain the original.
        struct stat ours{}, current{};
        if (dir.fd >= 0 && !::fstat(dir.fd, &ours)
            && !::fstatat(root, name.c_str(), &current, AT_SYMLINK_NOFOLLOW)
            && ours.st_ino == current.st_ino && ours.st_dev == current.st_dev)
            ::unlinkat(root, name.c_str(), AT_REMOVEDIR);
    }
};

// Only the two large-file lanes can retain more than one codec batch.
// This is a ceiling, not an eager allocation: pages are touched as filled.
inline constexpr size_t outputLimit = 192u << 20;
inline uint64_t deferredBudget(const struct stat &st, uint64_t percent)
{
    const uint64_t allocated = st.st_blocks * 512;
    if (!allocated) return 0;
    return std::max<uint64_t>(1, std::min(allocated - 1, allocated * (100 - percent) / 100));
}

struct Temp {
    int parent;
    std::string name = temporaryName();
    Fd out;
    bool discard = false;
    Temp(int dir, bool create) : parent(dir), out(create ? ::openat(dir, name.c_str(),
        O_RDWR | O_CREAT | O_EXCL | O_CLOEXEC | O_NOFOLLOW, 0600) : -1)
    {
        if (create) {
            check(out.fd, "create private compressed file");
            discard = true;
        }
    }
    ~Temp() { if (discard) ::unlinkat(parent, name.c_str(), 0); }
};

// Only Cargo's intermediate outputs. In particular, never traverse arbitrary
// build-script OUT_DIR data, bundles, tests or top-level executable products.
enum class Tree { generic, target, profile, build, package, hash, libs, incremental, unit, session };

inline bool artifact(Tree tree, std::string_view name)
{
    if (tree == Tree::generic) return true;
    if (tree == Tree::session)
        return name.ends_with(".o") || name == "dep-graph.bin"
            || name == "query-cache.bin" || name == "work-products.bin";
    if (tree != Tree::libs || !name.starts_with("lib")) return false;
    if (name.ends_with(".rlib")) name.remove_suffix(5);
    else if (name.ends_with(".rmeta")) name.remove_suffix(6);
    else return false;
    return name.size() > 20 && name[name.size()-17] == '-'
        && name.substr(name.size()-16).find_first_not_of("0123456789abcdef") == name.npos;
}

inline std::optional<Tree> subtree(Tree parent, std::string_view name)
{
    switch (parent) {
    case Tree::generic: return Tree::generic;
    case Tree::target:
        if (name == "debug" || name == "release") return Tree::profile;
        break;
    case Tree::profile:
        if (name == "deps") return Tree::libs;
        if (name == "build") return Tree::build;
        if (name == "incremental") return Tree::incremental;
        break;
    case Tree::build: return Tree::package;
    case Tree::package:
        if (name.size() == 16 && name.find_first_not_of("0123456789abcdef") == name.npos)
            return Tree::hash;
        break;
    case Tree::hash:
        if (name == "out") return Tree::libs;
        break;
    case Tree::incremental: return Tree::unit;
    case Tree::unit:
        if (name.starts_with("s-") && !name.ends_with("-working")) return Tree::session;
        break;
    default: break;
    }
    return {};
}

inline bool cargoMarker(int dir)
{
    Fd tag(::openat(dir, "CACHEDIR.TAG", O_RDONLY | O_NONBLOCK | O_CLOEXEC | O_NOFOLLOW));
    struct stat st{};
    if (tag.fd < 0 || ::fstat(tag.fd, &st) || !S_ISREG(st.st_mode)) return false;
    constexpr std::string_view marker = "Signature: 8a477f597d28d172789f06886806bc55";
    char buf[marker.size()];
    return ::read(tag.fd, buf, sizeof buf) == sizeof buf && !std::memcmp(buf, marker.data(), sizeof buf);
}

struct Job {
    bool apply, probe, cache, unlock;
    int root;
    time_t cutoff;
    uint64_t limit, percent;
    dev_t device;
    Index &index;
    Workspace &workspace;
    bool rootWritable;
    bool deferWrites = false;
    uint64_t hits=0, reusedBytes=0, cooling=0;
    uint64_t files=0, tested=0, passed=0, saved=0, checkedBytes=0, shared=0, protectedFiles=0, busy=0, locked=0;

    uint64_t sourceMeta=0, stageMeta=0, macl=0, originMismatch=0, metadataErrors=0, parentMeta=0;
    uint64_t blockedEstimate=0, probes=0;

    bool compatible(int src, int fd)
    {
        auto kind = metadata(fd);
        if (kind != Metadata::simple) {
            ++stageMeta;
            if (kind == Metadata::macl) ++macl;
            if (kind == Metadata::error) ++metadataErrors;
        } else {
            auto match = provenance(src, fd);
            if (match == Origin::same) return true;
            if (match == Origin::different) ++originMismatch;
            else ++metadataErrors;
        }
        ++protectedFiles;
        return false;
    }

    bool canUnlock(int dir, struct stat &parent)
    {
        check(::fstat(dir, &parent), "stat protected directory");
        if (parent.st_uid == ::geteuid() && !(parent.st_mode & 07222)
            && !parent.st_flags && metadata(dir) == Metadata::simple) return true;
        ++parentMeta;
        ++protectedFiles;
        return false;
    }

    bool full() const { return limit && tested >= limit; }

    void process(int dir, const char *name, const struct stat &st, bool writable, Tree tree)
    {
        ++files;
        if (st.st_uid != ::geteuid() || st.st_flags || (st.st_mode & 07000)
            || (!cache && (st.st_mode & 0222))
            || !Writer::accepts(st.st_size) || st.st_blocks * 512 < st.st_size) return;
        if (st.st_mtime > cutoff || (tree != Tree::generic && st.st_ctime > cutoff)) {
            ++cooling;
            return;
        }
        if (st.st_nlink != 1) { ++shared; return; }
        if (!writable) {
            ++locked;
            if ((apply || probe) && (!unlock || dir == root)) return;
            struct stat parent{};
            if (probe && !canUnlock(dir, parent)) return;
        }
        Fd src(::openat(dir, name, O_RDONLY | O_NONBLOCK | O_CLOEXEC | O_NOFOLLOW));
        struct stat now{};
        if (src.fd < 0 || ((apply || probe) && ::flock(src.fd, LOCK_EX | LOCK_NB))
            || ::fstat(src.fd, &now) || !same(st, now)) { ++busy; return; }
        uint64_t allocated = st.st_blocks * 512;
        if (!privateBlocks(src.fd, allocated)) { ++shared; return; }
        auto source = metadata(src.fd);
        if (source != Metadata::simple) {
            if (source == Metadata::error) ++metadataErrors;
            ++sourceMeta;
            ++protectedFiles;
            return;
        }
        auto old = index.lookup(st);
        if (old && (!*old || *old * 100 < allocated * percent)) {
            ++hits;
            reusedBytes += allocated;
            return;
        }
        // A positive memo only describes the codec. The directory and creating
        // process can give today's replacement different labels from yesterday's.
        // Keep support for writable descendants of a read-only root.
        auto budget = apply && deferWrites ? deferredBudget(st, percent) : 0;
        std::optional<Temp> stage;
        auto openStage = [&] {
            stage.emplace(rootWritable ? workspace.open() : dir, true);
            ++probes;
            if (compatible(src.fd, stage->out.fd)) return true;
            blockedEstimate += old.value_or(0);
            return false;
        };
        if ((apply || probe) && !budget && !openStage()) return;
        if (old && !apply) {
            ++hits;
            reusedBytes += allocated;
            ++passed;
            saved += *old;
            return;
        }
        int fd = apply && !budget ? stage->out.fd : -1;
        ++tested;
        checkedBytes += allocated;
        // Reuse the encoder pool across files, not the Store inode bookkeeping.
        current()->written.clear();
        Writer writer(fd, *current(), st.st_size);
        if (budget) writer.deferOutput(budget, outputLimit);
        Hash input;
        writer.readFrom(src.fd, [] {}, [&](std::string_view bytes) { if (apply) input(bytes); });
        if (!writer.finish(false)) {
            if (!budget) index.remember(st, 0);
            return;
        }
        if (budget) {
            if (!openStage()) return;
            fd = stage->out.fd;
            writer.commit(fd, src.fd);
        }
        uint64_t after = writer.estimatedBytes();
        struct stat out{};
        if (apply) {
            check(::fstat(fd, &out), "stat compressed file");
            after = out.st_blocks * 512;
        }
        const uint64_t benefit = after < allocated ? allocated - after : 0;
        if (!apply) index.remember(st, benefit);
        if (!benefit || benefit * 100 < allocated * percent) {
            if (apply) index.remember(st, benefit);
            return;
        }
        if (apply) {
            auto &tmp = *stage;
            if (out.st_gid != st.st_gid)
                check(::fchown(fd, -1, st.st_gid), "preserve group");
            check(::fchmod(fd, st.st_mode & 0777), "preserve mode");
            Hash output;
            std::array<char, 65536> buf;
            for (;;) {
                auto n = ::read(fd, buf.data(), buf.size());
                if (n < 0 && errno == EINTR) continue;
                check(n, "read back compressed file");
                if (!n) break;
                output({buf.data(), static_cast<size_t>(n)});
            }
            if (input.finish() != output.finish()) throw std::runtime_error("APFS readback mismatch");
            struct attrlist attrs{};
            attrs.bitmapcount = ATTR_BIT_MAP_COUNT;
            attrs.commonattr = ATTR_CMN_CRTIME | ATTR_CMN_MODTIME | ATTR_CMN_ACCTIME;
            timespec times[] = {st.st_birthtimespec, st.st_mtimespec, st.st_atimespec};
            check(::fsetattrlist(fd, &attrs, times, sizeof(times), 0), "restore file dates");
            check(::fstat(fd, &out), "verify compressed file");
            if (out.st_mode != st.st_mode || out.st_uid != st.st_uid || out.st_gid != st.st_gid
                || out.st_nlink != 1 || out.st_flags != UF_COMPRESSED || out.st_size != st.st_size
                || !sameTime(out.st_mtimespec, st.st_mtimespec) || !sameTime(out.st_birthtimespec, st.st_birthtimespec))
                throw std::runtime_error("unexpected APFS file metadata");
            check(::fsync(fd), "sync compressed file");
            if (::fstatat(dir, name, &now, AT_SYMLINK_NOFOLLOW) || !same(st, now)
                || !sameTime(st.st_ctimespec, now.st_ctimespec) || !privateBlocks(src.fd, allocated)
                || ::fstatat(tmp.parent, tmp.name.c_str(), &now, AT_SYMLINK_NOFOLLOW) || !same(out, now)) {
                ++busy;
                return;
            }
            if (!compatible(src.fd, fd)) {
                blockedEstimate += benefit;
                return;
            }
            struct stat parent{};
            if (!writable) {
                if (!canUnlock(dir, parent)) return;
                check(::fchmod(dir, (parent.st_mode & 0777) | S_IWUSR), "unlock owned directory");
            }
            const int rc = ::renameatx_np(tmp.parent, tmp.name.c_str(), dir, name, RENAME_SWAP);
            const int savedError = errno;
            // Never unlink a concurrent replacement or an unverified original.
            if (!rc) tmp.discard = false;
            if (!writable)
                check(::fchmod(dir, parent.st_mode & 0777), "restore directory permissions");
            if (rc) throw std::system_error(savedError, std::generic_category(), "swap compressed file");
            if (::fstatat(tmp.parent, tmp.name.c_str(), &now, AT_SYMLINK_NOFOLLOW) || !same(st, now)
                || ::fstatat(dir, name, &now, AT_SYMLINK_NOFOLLOW) || !same(out, now)
                || metadata(fd) != Metadata::simple || provenance(src.fd, fd) != Origin::same)
                throw std::runtime_error("unexpected swap; inspect retained "
                    + (rootWritable ? workspace.name + "/" : "") + tmp.name);
            check(::unlinkat(tmp.parent, tmp.name.c_str(), 0), "retire verified original");
        }
        ++passed;
        saved += allocated - after;
    }

    void visit(int dir, Tree tree)
    {
        struct stat parent{};
        check(::fstat(dir, &parent), "stat directory");
        if (parent.st_dev != device || parent.st_uid != ::geteuid() || (parent.st_mode & 0022))
            { ++protectedFiles; return; }
        // Cargo locks the profile for the duration of a build. Don't create
        // missing locks. Pure in-memory estimates do not take the lock.
        Fd lock(tree == Tree::profile && (apply || probe)
            ? ::openat(dir, ".cargo-lock", O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK) : -1);
        if (tree == Tree::profile && (apply || probe)) {
            struct stat st{};
            if (lock.fd < 0 || ::fstat(lock.fd, &st) || !S_ISREG(st.st_mode)
                || st.st_uid != ::geteuid() || st.st_nlink != 1 || ::flock(lock.fd, LOCK_EX | LOCK_NB))
                { ++busy; return; }
        }
        std::vector<std::string> names;
        std::unique_ptr<DIR, decltype(&closedir)> entries(::fdopendir(::dup(dir)), closedir);
        if (!entries) check(-1, "open directory");
        while (true) {
            errno = 0;
            auto *e = ::readdir(entries.get());
            if (!e) { if (errno) check(-1, "enumerate directory"); break; }
            std::string name(e->d_name);
            if (name == "." || name == ".." || name == ".git" || name.ends_with(".app")
                || name.starts_with(".apfs-compact-")) continue;
            names.emplace_back(std::move(name));
        }
        entries.reset();
        for (auto &name : names) {
            if (full()) break;
            struct stat st{};
            if (::fstatat(dir, name.c_str(), &st, AT_SYMLINK_NOFOLLOW)) { ++busy; continue; }
            if (st.st_dev != device) continue;
            if (S_ISREG(st.st_mode) && artifact(tree, name))
                process(dir, name.c_str(), st, parent.st_mode & S_IWUSR, tree);
            if (S_ISDIR(st.st_mode)) {
                auto next = subtree(tree, name);
                if (!next) continue;
                Fd child(::openat(dir, name.c_str(), O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC));
                if (child.fd >= 0) visit(child.fd, *next);
                else ++busy;
            }
        }
    }
};

inline int run(char **argv)
{
    if (!::geteuid()) throw std::runtime_error("compact must run unprivileged");
    Fd root(::open(argv[2], O_RDONLY | O_DIRECTORY | O_NOFOLLOW_ANY | O_CLOEXEC));
    check(root.fd, "open compact root without symlinks");
    struct statfs fs{};
    struct stat st{};
    check(::fstatfs(root.fd, &fs), "check APFS volume");
    check(::fstat(root.fd, &st), "check compact root");
    if (std::strcmp(fs.f_fstypename,"apfs") || fs.f_bsize != 4096
        || st.st_uid != ::geteuid() || st.st_mode & 0022 || !std::strcmp(fs.f_mntonname, "/nix"))
        throw std::runtime_error("expected an owned, non-shared directory on 4 KiB APFS outside /nix");
    const bool cargo = std::string_view(argv[9]) == "cargo";
    if (cargo && !cargoMarker(root.fd)) throw std::runtime_error("expected Cargo target with CACHEDIR.TAG");
    Index index(argv[10]);
    Workspace workspace(root.fd);
    const std::string_view mode(argv[3]);
    if (mode != "apply" && mode != "probe" && mode != "estimate")
        throw std::runtime_error("unexpected compact mode");
    Job job{mode == "apply", mode == "probe", std::string_view(argv[4]) == "cache",
        std::string_view(argv[8]) == "unlock", root.fd, std::stoll(argv[5]), std::stoull(argv[6]), std::stoull(argv[7]),
        st.st_dev, index, workspace, bool(st.st_mode & S_IWUSR)};
    if ((job.apply || job.probe) && job.unlock && !(st.st_mode & S_IWUSR))
        throw std::runtime_error("select a writable staging root for protected children");
    if (job.percent > 100) throw std::runtime_error("bad minimum saving");
    setenv("NIX_APFS_NAR", "1", 1);
    Session session;
    job.visit(root.fd, cargo ? Tree::target : Tree::generic);
    index.finish();
    std::cout << "{\"mode\":\"" << mode << "\",\"files\":" << job.files
        << ",\"metadata_checked\":" << (job.apply || job.probe ? "true" : "false")
        << ",\"probed\":" << job.probes << ",\"source_metadata\":" << job.sourceMeta
        << ",\"staging_metadata\":" << job.stageMeta << ",\"staging_macl\":" << job.macl
        << ",\"provenance_mismatch\":" << job.originMismatch
        << ",\"metadata_errors\":" << job.metadataErrors << ",\"parent_metadata\":" << job.parentMeta
        << ",\"blocked_estimate_bytes\":" << job.blockedEstimate
        << ",\"hits\":" << job.hits << ",\"reused_bytes\":" << job.reusedBytes << ",\"cooling\":" << job.cooling
        << ",\"tested\":" << job.tested << ",\"tested_bytes\":" << job.checkedBytes
        << ",\"profitable\":" << job.passed << ",\"saved_bytes\":" << job.saved
        << ",\"shared\":" << job.shared << ",\"protected\":" << job.protectedFiles
        << ",\"busy\":" << job.busy << ",\"readonly_parent\":" << job.locked << "}\n";
    return 0;
}
}
