#pragma once
// Shared by the GUI and the one-shot worker. This writes private clones only.
#include "Workers.hh"

namespace appcopy {
using namespace cold;
using Stat = struct stat;

bool unchanged(const Stat &a, const Stat &b)
{
    return same(a, b) && sameTime(a.st_ctimespec, b.st_ctimespec);
}

// In the disposable app copy, build a second private inode so that labels
// already present on the file aren't lost by a fresh open(O_CREAT). Never
// truncate the installed file or even a file named by the caller.
bool copyLabels(int fd)
{
    char names[512];
    auto n = ::flistxattr(fd, names, sizeof(names), 0);
    if (n < 0) return false;
    for (ssize_t i = 0; i < n;) {
        std::string_view key(names + i);
        if (key != "com.apple.quarantine" && key != "com.apple.provenance") return false;
        i += key.size() + 1;
    }
    auto m = metadata(fd);
    return m == Metadata::simple || m == Metadata::extra;
}

bool quarantineMatches(int a, int b)
{
    char x[4096], y[4096];
    constexpr auto key = "com.apple.quarantine";
    auto n = ::fgetxattr(a, key, x, sizeof(x), 0, 0);
    if (n < 0 && errno != ENOATTR) return false;
    auto m = ::fgetxattr(b, key, y, sizeof(y), 0, 0);
    return n == m && (n < 0 ? errno == ENOATTR : !std::memcmp(x, y, n));
}

int64_t encodeCopy(int dir, const char *name, int src, const Stat &st, Workspace &work, Stat &out, bool installing)
{
    current()->written.clear();
    Writer writer(-1, *current(), st.st_size);
    writer.deferOutput(deferredBudget(st, 10), outputLimit);
    Hash input;
    writer.readFrom(src, [] {}, [&](std::string_view data) { if (!installing) input(data); });
    if (!writer.finish(false)) return 0;

    int stage = work.open();
    Temp tmp(stage, false);
    if (::fclonefileat(src, stage, tmp.name.c_str(), CLONE_ACL | CLONE_NOOWNERCOPY)) return 0;
    tmp.discard = true;
    int fd = tmp.out.fd = ::openat(stage, tmp.name.c_str(), O_RDWR | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0 || ::fstat(fd, &out) || !S_ISREG(out.st_mode) || out.st_nlink != 1
        || out.st_ino == st.st_ino || out.st_flags || out.st_uid != geteuid()) return 0;
    // A replacement clone can acquire a new system origin on creation.
    // Require that exact origin during encoding, then audit both full trees.
    constexpr auto key = "com.apple.provenance";
    char origin[128], after[128];
    auto length = ::fgetxattr(fd, key, origin, sizeof(origin), 0, 0);
    if (length < 0 && errno != ENOATTR) return 0;
    check(::ftruncate(fd, 0), "prepare private clone");
    writer.commit(fd, src);
    // Installation always compares the decompressed bytes with the original
    // in Pair::compare. Only standalone exports need a separate readback.
    if (!installing) {
        Hash output;
        std::array<char, 65536> buf;
        for (;;) {
            auto n = ::read(fd, buf.data(), buf.size());
            if (n < 0 && errno == EINTR) continue;
            check(n, "read back application file");
            if (!n) break;
            output({buf.data(), static_cast<size_t>(n)});
        }
        if (input.finish() != output.finish()) throw std::runtime_error("副本内容回读不一致");
    }
    struct attrlist attrs{};
    attrs.bitmapcount = ATTR_BIT_MAP_COUNT;
    attrs.commonattr = ATTR_CMN_CRTIME | ATTR_CMN_MODTIME | ATTR_CMN_ACCTIME;
    timespec times[] = {st.st_birthtimespec, st.st_mtimespec, st.st_atimespec};
    check(::fsetattrlist(fd, &attrs, times, sizeof(times), 0), "restore dates");
    check(::fstat(fd, &out), "verify clone");
    auto saving = (st.st_blocks - out.st_blocks) * 512;
    if (saving <= 0 || saving * 10 < st.st_blocks * 512 || out.st_flags != UF_COMPRESSED
        || out.st_size != st.st_size || out.st_mode != st.st_mode || out.st_gid != st.st_gid
        || out.st_uid != st.st_uid || !sameTime(out.st_mtimespec, st.st_mtimespec)
        || !sameTime(out.st_birthtimespec, st.st_birthtimespec) || !copyLabels(fd)
        || (!installing && provenance(src, fd) != Origin::same) || !quarantineMatches(src, fd)) return 0;
    if (::fgetxattr(fd, key, after, sizeof(after), 0, 0) != length
        || (length < 0 ? errno != ENOATTR : std::memcmp(origin, after, length) != 0)) return 0;
    Stat now{};
    if (::fstatat(dir, name, &now, AT_SYMLINK_NOFOLLOW) || !unchanged(st, now))
        throw std::runtime_error("副本在处理时发生变化");
    check(::renameat(stage, tmp.name.c_str(), dir, name), "publish compressed clone");
    tmp.discard = false;
    return saving;
}

struct File {
    std::string path;
    Stat st;
    int64_t saving = 0;
};

template<class Progress>
void compress(int root, std::vector<File> &files, bool installing, Progress progress)
{
    // Large files already use up to eight parallel 64 KiB encoders. Limit
    // those streams separately so small files can run alongside them without
    // multiplying the block pool by the number of file workers.
    std::sort(files.begin(), files.end(), [](auto &a, auto &b) { return a.st.st_size > b.st.st_size; });
    const size_t large = std::count_if(files.begin(), files.end(), [](auto &file) { return file.st.st_size > 65536; });
    const auto cores = std::thread::hardware_concurrency();
    const size_t streams = std::min<size_t>(cores > 8 ? 2 : 1, large);
    std::atomic<size_t> big{0}, small{large}, done{0};
    std::atomic<int64_t> bytes{0};
    const size_t limit = std::clamp(cores, 1u, 8u);
    workers(std::min(limit, streams + files.size() - large), [&](size_t slot, auto &stop) {
        Session session;
        Workspace work(root);
        while (!stop) {
            auto i = slot < streams ? big.fetch_add(1) : large;
            if (i >= large) i = small.fetch_add(1);
            if (i >= files.size()) break;
            if (!slot) progress(done.load(), bytes.load());
            auto &file = files[i];
            auto slash = file.path.rfind('/');
            auto dir = slash == std::string::npos ? "." : file.path.substr(0, slash);
            Fd parent(::openat(root, dir.c_str(), O_RDONLY | O_DIRECTORY | O_CLOEXEC | O_NOFOLLOW_ANY));
            check(parent.fd, "打开私有副本目录");
            auto name = file.path.c_str() + (slash == std::string::npos ? 0 : slash + 1);
            Fd src(::openat(parent.fd, name, O_RDONLY | O_NONBLOCK | O_NOFOLLOW | O_CLOEXEC));
            check(src.fd, "打开私有副本文件");
            Stat now{};
            if (::fstat(src.fd, &now) || !unchanged(file.st, now))
                throw std::runtime_error("暂存文件发生变化：" + file.path);
            auto allocated = file.st.st_blocks * 512;
            if (copyLabels(src.fd)) {
                Stat out{};
                file.saving = encodeCopy(parent.fd, name, src.fd, file.st, work, out, installing);
                if (file.saving) file.st = out;
            }
            bytes += allocated;
            ++done;
        }
    });
    progress(done.load(), bytes.load());
}
}
