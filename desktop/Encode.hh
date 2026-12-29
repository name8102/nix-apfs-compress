#pragma once
// Shared by the GUI and the one-shot worker. This writes private clones only.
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
    current()->written.clear();
    Writer writer(fd, *current(), st.st_size);
    Hash input, output;
    writer.readFrom(src, [] {}, [&](std::string_view data) { input(data); });
    if (!writer.finish(false)) return 0;
    std::array<char, 65536> buf;
    for (;;) {
        auto n = ::read(fd, buf.data(), buf.size());
        if (n < 0 && errno == EINTR) continue;
        check(n, "read back application file");
        if (!n) break;
        output({buf.data(), static_cast<size_t>(n)});
    }
    if (input.finish() != output.finish()) throw std::runtime_error("副本内容回读不一致");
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
}
