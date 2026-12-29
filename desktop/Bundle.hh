#pragma once
// Used only for a whole-bundle exchange. Validate the installed tree against
// the private candidate, not merely against its own code signature.
#include <fts.h>
#include <string>
#include "Workers.hh"

namespace bundle {
using Stat = struct stat;
using Digest = std::array<unsigned char, CC_SHA256_DIGEST_LENGTH>;
struct Entry {
    Stat st;
    Digest labels{}, data{};
};
using Tree = std::map<std::string, Entry>;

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
                && (result.empty() || s.st_dev == result.begin()->second.st.st_dev),
                "存在非本人所有、硬链接或受保护的项目，仅支持导出", entry->fts_path);
        result.emplace(entry->fts_path + path.size(), Entry{s});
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

static Digest labelDigest(const std::string &access, const Attributes &attrs)
{
    cold::Hash hash;
    auto add = [&](const std::string &value) {
        auto size = value.size();
        hash({reinterpret_cast<const char *>(&size), sizeof(size)});
        hash(value);
    };
    add(access);
    for (auto &[key, value] : attrs) { add(key); add(value); }
    return hash.finish();
}

static std::pair<Digest, Digest> compareLabels(const std::string &a, const std::string &b, Stat &staged)
{
    auto expected = acl(a), current = acl(b);
    // Directory clones may omit descendant ACLs even with CLONE_ACL.
    // Restore a missing ACL on the private copy only. Never replace an
    // existing (possibly inherited) ACL, and always compare the readback.
    if (!expected.empty() && current.empty() && !S_ISLNK(staged.st_mode)) {
        cold::Fd fd(::open(b.c_str(), O_RDONLY | O_NONBLOCK | O_NOFOLLOW_ANY | O_CLOEXEC));
        Stat before{};
        require(!::fstat(fd.fd, &before) && cold::same(before, staged), "暂存文件发生变化", b);
        auto value = ::acl_copy_int(expected.data());
        require(value != nullptr, "无法复制 ACL", a);
        auto rc = ::acl_set_fd_np(fd.fd, value, ACL_TYPE_EXTENDED);
        ::acl_free(value);
        require(!rc && !::fstat(fd.fd, &staged) && cold::same(before, staged), "无法保留 ACL", a);
        current = acl(b);
    }
    require(expected == current, "ACL 不一致", a);
    auto before = attributes(a), after = attributes(b);
    auto labels = std::make_pair(labelDigest(expected, before), labelDigest(current, after));
    // macOS may bind its own origin token to a newly created or written
    // inode. Never strip, forge, or accept loss of an existing token.
    constexpr auto origin = "com.apple.provenance";
    if (after.contains(origin) && !after.at(origin).empty()) {
        before.erase(origin);
        after.erase(origin);
    }
    require(before == after, "隔离标记、访问标签或其他扩展属性不一致", a);
    return labels;
}

// Hash the bytes already read for the initial byte-for-byte comparison.
// After exchange, a single side can be checked even if both ctimes moved.
static Digest dataDigest(const std::string &a, const Stat &st, const std::string &b = {}, const Stat *out = nullptr)
{
    cold::Hash hash;
    if (out) require(st.st_size == out->st_size, "文件长度不一致", a);
    if (S_ISLNK(st.st_mode)) {
        std::array<char, PATH_MAX> x{}, y{};
        auto n = ::readlink(a.c_str(), x.data(), x.size());
        require(n >= 0 && n < PATH_MAX && (!out || (::readlink(b.c_str(), y.data(), y.size()) == n && x == y)),
                "符号链接不一致", a);
        hash({x.data(), static_cast<size_t>(n)});
        return hash.finish();
    }
    constexpr auto flags = O_RDONLY | O_NONBLOCK | O_NOFOLLOW_ANY | O_CLOEXEC;
    cold::Fd src(::open(a.c_str(), flags)), dst(out ? ::open(b.c_str(), flags) : -1);
    Stat x{}, y{};
    require(!::fstat(src.fd, &x) && cold::same(x, st)
            && (!out || (!::fstat(dst.fd, &y) && cold::same(y, *out))), "校验时文件发生变化", a);
    std::array<char, 65536> left, right;
    for (off_t pos = 0; pos < st.st_size;) {
        auto n = std::min<ssize_t>(left.size(), st.st_size - pos);
        require(::read(src.fd, left.data(), n) == n
                && (!out || (::read(dst.fd, right.data(), n) == n && !std::memcmp(left.data(), right.data(), n))),
                "应用内容不一致", a);
        hash({left.data(), static_cast<size_t>(n)});
        pos += n;
    }
    return hash.finish();
}

struct Pair {
    Tree original, candidate;
    bool preserveRoot = false;

    explicit Pair(const std::string &path) : original(snapshot(path)) {}

    void compare(const std::string &path, const std::string &copy, const Stat &root, const ACReport &r)
    {
        candidate = snapshot(copy);
        require(cold::same(original.at("").st, root) && original.size() == candidate.size()
                && candidate.at("").st.st_ino == r.rootID && candidate.at("").st.st_dev == r.device
                && r.rootID != root.st_ino && root.st_dev == r.device, "应用已变化", path);
        if (preserveRoot)
            require(original.contains("/Contents") && S_ISDIR(original.at("/Contents").st.st_mode),
                    "无法保留应用根目录的访问标签，仅支持导出", path);
        auto compareEntry = [&](const std::string &suffix, Entry &left, Entry &right) {
            auto &src = left.st;
            auto a = path + suffix, b = copy + suffix;
            auto &dst = right.st;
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
            std::tie(left.labels, right.labels) = compareLabels(a, b, dst);
            if (!S_ISDIR(src.st_mode)) left.data = right.data = dataDigest(a, src, b, &dst);
        };
        // Restore parent permissions first. The two sorted trees then give
        // each worker exclusive access to a matched pair of leaf entries.
        struct Leaf { const std::string &suffix; Entry &left, &right; };
        std::vector<Leaf> files;
        auto it = candidate.begin();
        for (auto &[suffix, left] : original) {
            require(it->first == suffix, "副本文件清单不一致", path + suffix);
            if (preserveRoot)
                require(suffix.empty() || suffix == "/Contents" || suffix.starts_with("/Contents/"),
                        "带访问标签的应用在 Contents 外还有文件，仅支持导出", path + suffix);
            auto &right = (it++)->second;
            if (S_ISDIR(left.st.st_mode)) compareEntry(suffix, left, right);
            else files.push_back({suffix, left, right});
        }
        std::atomic<size_t> next{0};
        appcopy::workers(std::min<size_t>(6, files.size()), [&](size_t, auto &stop) {
            while (!stop) {
                auto i = next.fetch_add(1);
                if (i >= files.size()) break;
                auto &file = files[i];
                compareEntry(file.suffix, file.left, file.right);
            }
        });
    }

    void recheck(const std::string &path, const Tree &expected, const Tree &wrapper, bool afterExchange) const
    {
        for (auto &[suffix, body] : expected) {
            auto file = path + suffix;
            const bool fixed = preserveRoot && suffix.empty();
            const auto &entry = fixed ? wrapper.at("") : body;
            auto st = entry.st;
            Stat now{};
            require(!::lstat(file.c_str(), &now), "校验后无法读取文件", file);
            // Swapping a wrapper's sole child changes the parent mtime.
            if (fixed && afterExchange) st.st_mtimespec = now.st_mtimespec;
            require(cold::same(st, now) && cold::sameTime(st.st_birthtimespec, now.st_birthtimespec),
                    "校验后文件身份、权限、大小或修改时间发生变化", file);
            if (cold::sameTime(st.st_ctimespec, now.st_ctimespec) && !(afterExchange && suffix.empty())) continue;
            // A swap may refresh status times deep inside a signed bundle.
            // Keep the pre-swap guard strict. Never infer integrity from a
            // signature alone: it need not cover all data or security labels.
            require(afterExchange, "交换前文件状态发生变化", file);
            require(labelDigest(acl(file), attributes(file)) == entry.labels, "交换后 ACL 或扩展属性发生变化", file);
            if (!S_ISDIR(st.st_mode))
                require(dataDigest(file, now) == entry.data, "交换后文件内容发生变化", file);
            Stat last{};
            require(!::lstat(file.c_str(), &last) && cold::same(now, last)
                    && cold::sameTime(now.st_ctimespec, last.st_ctimespec), "复核期间文件再次变化", file);
        }
    }
};
}
