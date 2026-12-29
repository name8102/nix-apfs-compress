#pragma once
// Used only for a whole-bundle exchange. Validate the installed tree against
// the private candidate, not merely against its own code signature.
#include <fts.h>
#include <string>

namespace bundle {
using Stat = struct stat;
using Tree = std::map<std::string, Stat>;

static void require(bool ok, const std::string &reason, const std::string &path)
{
    if (!ok) throw std::runtime_error(reason + "：" + path);
}

static Tree snapshot(const std::string &path)
{
    char *roots[] = {const_cast<char *>(path.c_str()), nullptr};
    std::unique_ptr<FTS, decltype(&fts_close)> tree(
        ::fts_open(roots, FTS_NOCHDIR | FTS_PHYSICAL | FTS_XDEV, nullptr), fts_close);
    require(bool(tree), "无法读取应用", path);
    Tree result;
    for (;;) {
        errno = 0;
        auto entry = ::fts_read(tree.get());
        if (!entry) {
            require(!errno && !result.empty(), "无法完成清点", path);
            return result;
        }
        if (entry->fts_info == FTS_DP) continue;
        require(entry->fts_info == FTS_D || entry->fts_info == FTS_F || entry->fts_info == FTS_SL,
                "无法核实特殊文件", entry->fts_path);
        auto &s = *entry->fts_statp;
        require(s.st_uid == ::geteuid() && !(s.st_mode & (S_ISUID | S_ISGID))
                && !(s.st_flags & (SF_DATALESS | UF_IMMUTABLE | SF_IMMUTABLE))
                && (S_ISDIR(s.st_mode) || s.st_nlink == 1)
                && (result.empty() || s.st_dev == result.begin()->second.st_dev),
                "存在非本人所有、硬链接或受保护的项目，仅支持导出", entry->fts_path);
        result.emplace(entry->fts_path + path.size(), s);
    }
}

static std::string acl(const std::string &path)
{
    auto a = ::acl_get_link_np(path.c_str(), ACL_TYPE_EXTENDED);
    if (!a) {
        require(errno == ENOENT, "无法读取 ACL", path);
        return {};
    }
    auto n = ::acl_size(a);
    std::string data(n > 0 ? n : 0, 0);
    bool ok = n >= 0 && (!n || ::acl_copy_ext(data.data(), a, n) == n);
    ::acl_free(a);
    require(ok, "无法比对 ACL", path);
    return data;
}

using Attributes = std::map<std::string, std::string>;

static Attributes attributes(const std::string &path)
{
    char names[8192];
    auto n = ::listxattr(path.c_str(), names, sizeof(names), XATTR_NOFOLLOW);
    require(n >= 0, "无法读取扩展属性", path);
    Attributes result;
    for (ssize_t i = 0; i < n;) {
        auto key = names + i;
        i += std::strlen(key) + 1;
        auto size = ::getxattr(path.c_str(), key, nullptr, 0, 0, XATTR_NOFOLLOW);
        require(size >= 0 && size <= (1 << 20), "无法核实扩展属性", path);
        std::string value(size, 0);
        require(::getxattr(path.c_str(), key, value.data(), size, 0, XATTR_NOFOLLOW) == size,
                "扩展属性发生变化", path);
        result.emplace(key, std::move(value));
    }
    return result;
}

static void compareLabels(const std::string &a, const std::string &b, Stat *staged = nullptr)
{
    auto expected = acl(a), current = acl(b);
    // Directory clones may omit descendant ACLs even with CLONE_ACL.
    // Restore a missing ACL on the private copy only. Never replace an
    // existing (possibly inherited) ACL, and always compare the readback.
    if (staged && !expected.empty() && current.empty() && !S_ISLNK(staged->st_mode)) {
        cold::Fd fd(::open(b.c_str(), O_RDONLY | O_NONBLOCK | O_NOFOLLOW_ANY | O_CLOEXEC));
        Stat before{};
        require(!::fstat(fd.fd, &before) && cold::same(before, *staged), "暂存文件发生变化", b);
        auto value = ::acl_copy_int(expected.data());
        require(value != nullptr, "无法复制 ACL", a);
        auto rc = ::acl_set_fd_np(fd.fd, value, ACL_TYPE_EXTENDED);
        ::acl_free(value);
        require(!rc && !::fstat(fd.fd, staged) && cold::same(before, *staged), "无法保留 ACL", a);
        current = acl(b);
    }
    require(expected == current, "ACL 不一致", a);
    auto before = attributes(a), after = attributes(b);
    // macOS may bind its own origin token to a newly created or written
    // inode. Never strip, forge, or accept loss of an existing token.
    constexpr auto origin = "com.apple.provenance";
    if (after.contains(origin) && !after.at(origin).empty()) {
        before.erase(origin);
        after.erase(origin);
    }
    require(before == after, "隔离标记、访问标签或其他扩展属性不一致", a);
}

static void compareData(const std::string &a, const std::string &b, const Stat &st, const Stat &out)
{
    require(st.st_size == out.st_size, "文件长度不一致", a);
    if (S_ISLNK(st.st_mode)) {
        std::array<char, PATH_MAX> x{}, y{};
        auto n = ::readlink(a.c_str(), x.data(), x.size());
        require(n >= 0 && n < PATH_MAX && ::readlink(b.c_str(), y.data(), y.size()) == n && x == y,
                "符号链接不一致", a);
        return;
    }
    constexpr auto flags = O_RDONLY | O_NONBLOCK | O_NOFOLLOW_ANY | O_CLOEXEC;
    cold::Fd src(::open(a.c_str(), flags)), dst(::open(b.c_str(), flags));
    Stat x{}, y{};
    require(!::fstat(src.fd, &x) && !::fstat(dst.fd, &y)
            && cold::same(x, st) && cold::same(y, out), "校验时文件发生变化", a);
    std::array<char, 65536> left, right;
    for (off_t pos = 0; pos < st.st_size;) {
        auto n = std::min<ssize_t>(left.size(), st.st_size - pos);
        require(::read(src.fd, left.data(), n) == n && ::read(dst.fd, right.data(), n) == n
                && !std::memcmp(left.data(), right.data(), n), "应用内容不一致", a);
        pos += n;
    }
}

struct Pair {
    Tree original, candidate;

    void compare(const std::string &path, const std::string &copy, const Stat &root, const ACReport &r)
    {
        original = snapshot(path);
        candidate = snapshot(copy);
        require(cold::same(original.at(""), root) && original.size() == candidate.size()
                && candidate.at("").st_ino == r.rootID && candidate.at("").st_dev == r.device
                && r.rootID != root.st_ino && root.st_dev == r.device, "应用已变化", path);
        for (auto &[suffix, src] : original) {
            auto a = path + suffix, b = copy + suffix;
            require(candidate.contains(suffix), "副本缺少文件", a);
            auto &dst = candidate.at(suffix);
            require(src.st_mode == dst.st_mode && src.st_uid == dst.st_uid && src.st_ino != dst.st_ino
                    && (src.st_flags == dst.st_flags || (S_ISREG(src.st_mode)
                        && dst.st_flags == (src.st_flags | UF_COMPRESSED))), "权限或文件标志不一致", a);
            // clonefile inherits the staging parent's group. Fix only a
            // private, single-owner copy, never the installed object.
            if (src.st_gid != dst.st_gid) {
                auto old = dst;
                require(!::lchown(b.c_str(), -1, src.st_gid) && !::lstat(b.c_str(), &dst)
                        && dst.st_ino == old.st_ino && dst.st_dev == old.st_dev && dst.st_gid == src.st_gid
                        && dst.st_uid == src.st_uid && dst.st_mode == src.st_mode && dst.st_flags == old.st_flags,
                        "无法保留所属组", a);
            }
            compareLabels(a, b, &dst);
            if (!S_ISDIR(src.st_mode)) compareData(a, b, src, dst);
        }
    }

    // A swap changes the root's ctime. For every descendant, also check
    // ctime to catch in-place writes with a restored modification date.
    static void recheck(const std::string &path, const Tree &expected, bool swapped)
    {
        for (auto &[suffix, st] : expected) {
            Stat now{};
            require(!::lstat((path + suffix).c_str(), &now) && cold::same(st, now)
                    && ((swapped && suffix.empty()) || cold::sameTime(st.st_ctimespec, now.st_ctimespec)),
                    "校验后应用发生变化", path + suffix);
        }
    }
};
}
