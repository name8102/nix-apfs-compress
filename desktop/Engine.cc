#include "Engine.h"
#include "apfs-nar.hh"
#include <fcntl.h>
#include <copyfile.h>
#include <sys/clonefile.h>
#include "cold.hh"
#include <chrono>
#include <map>
#include <type_traits>
#include <unordered_map>
#include <unordered_set>
#include "Bundle.hh"

namespace nix::apfsNar {
Session *&current()
{
    static thread_local Session *slot = nullptr;
    return slot;
}
}

using namespace cold;
using Stat = struct stat;

struct ACPlan {
    std::unordered_map<std::string, Stat> entries;
    Stat root{};
    bool bundle = false;
    std::unique_ptr<bundle::Pair> verified;
};

ACPlan *ac_plan() { return new ACPlan; }
void ac_release(ACPlan *plan) { delete plan; }

bool ac_busy(const ACPlan *plan, const uint64_t *inodes, int count)
{
    if (count <= 0) return false;
    std::unordered_set<ino_t> open(inodes, inodes + count);
    for (auto &entry : plan->entries) if (open.contains(entry.second.st_ino)) return true;
    return false;
}

namespace {
using Clock = std::chrono::steady_clock;
enum class Mode { inventory, estimate, apply, copy, install };

bool ends(const std::string &s, const char *suffix)
{
    auto n = std::strlen(suffix);
    return s.size() >= n && !::strcasecmp(s.c_str() + s.size() - n, suffix);
}

bool protectedPath(std::string path)
{
    if (path.empty() || path.front() != '/' || path == "/" || path == "/Users" || path == "/Applications"
        || path == "/Library" || path == "/System" || path.starts_with("/System/")
        || path == "/nix" || path.starts_with("/nix/")) return true;
    if (auto *home = ::getenv("HOME"); home && (path == home || path == std::string(home) + "/Library"))
        return true;
    for (;;) {
        if (ends(path, ".app") || ends(path, "/.git") || ends(path, "/CloudStorage")
            || ends(path, "/Mobile Documents") || ends(path, ".photoslibrary")) return true;
        auto slash = path.rfind('/');
        if (slash == std::string::npos || !slash) break;
        path.resize(slash);
    }
    return false;
}

bool ordinary(const Stat &st)
{
    return st.st_uid == ::geteuid() && !(st.st_mode & 0022) && (st.st_mode & S_IWUSR);
}

void identify(int fd, Stat &st, ACReport &r)
{
    struct statfs fs{};
    char path[PATH_MAX];
    check(::fstatfs(fd, &fs), "statfs");
    check(::fstat(fd, &st), "stat");
    check(::fcntl(fd, F_GETPATH, path), "path");
    r.rootID = st.st_ino;
    r.device = st.st_dev;
    r.bundle = ends(path, ".app");
    ::strlcpy(r.mount, fs.f_mntonname, sizeof(r.mount));
    r.canWrite = !::strcmp(fs.f_fstypename, "apfs") && fs.f_bsize == 4096
        && !(fs.f_flags & MNT_RDONLY) && ::strcmp(r.mount, "/nix")
        && ordinary(st) && !protectedPath(path);
}

void mark(ACMarker marker, const Stat &s, int64_t saved)
{
    marker(s.st_ino, s.st_size, s.st_mtimespec.tv_sec, s.st_mtimespec.tv_nsec, s.st_blocks, saved);
}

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

struct Walk {
    Mode mode;
    ACReport &r;
    ACProgress progress;
    ACMarker marker;
    Job &job;
    const ACPlan *plan;
    ACPlan *estimate;
    time_t now, cutoff;
    bool writable;
    Clock::time_point next{};
    std::unordered_set<ino_t> hardlinks;
    std::map<std::string, std::pair<int64_t, int64_t>> groups;

    void file(int dir, const char *name, const Stat &st, const std::string &relative, bool allowed)
    {
        if (st.st_nlink > 1 && !hardlinks.insert(st.st_ino).second) return;
        auto bytes = st.st_blocks * 512;
        ++r.files;
        r.allocated += bytes;
        auto last = std::max({st.st_mtime, st.st_ctime, st.st_birthtime});
        if (last > now - 30 * 86400) r.recentBytes += bytes;
        if (st.st_flags & UF_COMPRESSED) {
            ++r.compressed;
            r.compressedBytes += bytes;
            if (mode == Mode::inventory) mark(marker, st, 0);
            return;
        }
        if (mode == Mode::inventory || st.st_flags || (st.st_mode & 07000)
            || !Writer::accepts(st.st_size) || bytes < st.st_size) return;
        if (st.st_nlink != 1) { ++r.shared; return; }
        if (plan) {
            auto it = plan->entries.find(relative);
            if (it == plan->entries.end()) return;
            const auto &before = it->second;
            if (mode == Mode::apply ? !unchanged(st, before)
                : st.st_size != before.st_size || !sameTime(st.st_mtimespec, before.st_mtimespec)) {
                ++r.skipped;
                return;
            }
        }
        int64_t saving = 0;
        Stat out{};
        if (r.bundle || !r.canWrite) {
            Fd src(::openat(dir, name, O_RDONLY | O_NONBLOCK | O_NOFOLLOW | O_CLOEXEC));
            Stat now{};
            if (src.fd < 0 || ::fstat(src.fd, &now) || !unchanged(st, now)) { ++r.errors; return; }
            if (!copyLabels(src.fd)) { ++r.locked; return; }
            ++r.tested;
            if (mode == Mode::copy || mode == Mode::install) {
                saving = encodeCopy(dir, name, src.fd, st, job.workspace, out, mode == Mode::install);
                if (!saving) ++r.skipped;
            } else {
                Writer writer(-1, *current(), st.st_size);
                writer.readFrom(src.fd, [] {}, [](std::string_view) {});
                if (!writer.finish(false)) return;
                saving = bytes - static_cast<int64_t>(writer.estimatedBytes());
                if (saving * 10 < bytes) return;
            }
        } else {
            if (!allowed || st.st_uid != ::geteuid() || (!writable && (st.st_mode & 0222))
                || (mode == Mode::estimate && last > cutoff)) { ++r.locked; return; }
            auto old = job.saved;
            job.process(dir, name, st, true, Tree::generic);
            saving = job.saved - old;
            if (saving && mode == Mode::apply)
                check(::fstatat(dir, name, &out, AT_SYMLINK_NOFOLLOW), "check replaced file");
        }
        if (saving <= 0) return;
        ++r.candidates;
        r.saving += saving;
        if (last <= now - 90 * 86400) r.coldSaving += saving;
        if (!estimate) mark(marker, out, saving);
        else if (r.canWrite || r.bundle) estimate->entries.emplace(relative, st);
    }

    void visit(int dir, const std::string &prefix, bool allowed)
    {
        std::unique_ptr<DIR, decltype(&closedir)> entries(::fdopendir(::dup(dir)), closedir);
        if (!entries) { ++r.errors; return; }
        while (true) {
            if (Clock::now() >= next) {
                if (!progress(r.files, r.allocated)) throw std::runtime_error("已停止");
                next = Clock::now() + std::chrono::milliseconds(180);
            }
            errno = 0;
            auto e = ::readdir(entries.get());
            if (!e) { if (errno) ++r.errors; break; }
            std::string name(e->d_name);
            if (name == "." || name == ".." || name.starts_with(".apfs-compact-")
                || name.starts_with(".apfs-export-") || name.starts_with(".apfs-exchange-")) continue;
            Stat st{};
            if (::fstatat(dir, name.c_str(), &st, AT_SYMLINK_NOFOLLOW)) { ++r.errors; continue; }
            if (st.st_dev != r.device || (st.st_flags & SF_DATALESS)) { ++r.skipped; continue; }
            auto before = r.allocated, saved = r.saving;
            auto relative = prefix + name;
            bool folder = S_ISDIR(st.st_mode);
            if (folder) {
                if (!r.bundle && (!::strcasecmp(name.c_str(), ".git")
                    || ends(name, ".photoslibrary") || name == "CloudStorage" || name == "Mobile Documents")) {
                    ++r.skipped;
                    continue;
                }
                Fd child(::openat(dir, name.c_str(), O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC));
                Stat actual{};
                if (child.fd < 0 || ::fstat(child.fd, &actual) || !same(st, actual)) { ++r.errors; continue; }
                visit(child.fd, relative + "/", allowed && ordinary(actual) && !ends(name, ".app"));
            } else if (S_ISREG(st.st_mode)) file(dir, name.c_str(), st, relative, allowed);
            if (prefix.empty()) {
                auto &g = groups[folder ? name : ""];
                g.first += r.allocated - before;
                g.second += r.saving - saved;
            }
        }
    }
};

void walk(const char *path, Mode mode, ACPlan *estimate, const ACPlan *plan, int days,
          bool writable, ACReport &r, ACProgress progress, ACGroup group, ACMarker marker)
{
    Fd root(::open(path, O_RDONLY | O_DIRECTORY | O_NOFOLLOW_ANY | O_CLOEXEC));
    check(root.fd, "打开目录（不跟随符号链接）");
    Stat st{};
    identify(root.fd, st, r);
    if (mode == Mode::apply && (!r.canWrite || r.bundle || plan->bundle
        || st.st_dev != plan->root.st_dev || st.st_ino != plan->root.st_ino))
        throw std::runtime_error("目录身份或权限已变化，请重新试压");
    if ((mode == Mode::copy || mode == Mode::install) && (!r.bundle || st.st_dev != plan->root.st_dev || st.st_ino == plan->root.st_ino))
        throw std::runtime_error("副本身份异常");
    if (estimate) {
        estimate->entries.clear();
        estimate->root = st;
        estimate->bundle = r.bundle;
    }
    Session session;
    Index index("");
    Workspace workspace(root.fd);
    Job job{mode == Mode::apply, false, true, false, root.fd, INT64_MAX, 0, 10,
            st.st_dev, index, workspace, true};
    Walk worker{mode, r, progress, marker, job, plan, estimate,
                time(nullptr), days ? time(nullptr) - days * 86400 : INT64_MAX, writable, {}, {}, {}};
    worker.visit(root.fd, "", r.canWrite);
    r.tested += job.tested;
    r.shared += job.shared;
    r.locked += job.protectedFiles;
    r.skipped += job.busy;
    if (group) for (auto &[name, values] : worker.groups)
        group(name.c_str(), values.first, values.second);
}

template<class F>
bool run(ACReport *r, F body)
{
    *r = {};
    try {
        if (!geteuid()) throw std::runtime_error("请使用普通用户运行");
        static const auto enabled = ::setenv("NIX_APFS_NAR", "1", 1);
        check(enabled, "enable APFS encoder");
        body();
        return true;
    } catch (const std::exception &e) {
        ::strlcpy(r->failure, e.what(), sizeof(r->failure));
        return false;
    }
}
}

bool ac_scan(const char *path, ACPlan *plan, int days, bool writable, ACReport *r,
             ACProgress progress, ACGroup group, ACMarker marker)
{
    return run(r, [&] {
        walk(path, plan ? Mode::estimate : Mode::inventory, plan, nullptr, days, writable,
             *r, progress, group, marker);
    });
}

bool ac_apply(const char *path, const ACPlan *plan, const char *newCopy, bool installing,
              ACReport *r, ACProgress progress, ACMarker marker)
{
    return run(r, [&] {
        if (!plan || plan->entries.empty()) throw std::runtime_error("请先完成试压");
        if (installing && !newCopy) throw std::runtime_error("应用替换缺少暂存路径");
        if (newCopy) {
            struct statfs fs{};
            if (::statfs(path, &fs) || ::strcmp(fs.f_fstypename, "apfs") || fs.f_bsize != 4096)
                throw std::runtime_error("导出需要 4 KiB APFS 卷");
            Stat src{};
            if (!plan->bundle || ::lstat(path, &src) || !unchanged(src, plan->root))
                throw std::runtime_error("应用已变化，请重新试压");
            if (installing) {
                std::string parent(path);
                parent.resize(parent.rfind('/'));
                if (src.st_uid != ::geteuid() || (parent != "/Applications" && protectedPath(parent)))
                    throw std::runtime_error("该位置或属主仅支持导出副本");
                check(::clonefile(path, newCopy, CLONE_NOFOLLOW_ANY | CLONE_ACL), "创建同卷应用克隆");
                walk(newCopy, Mode::install, nullptr, plan, 0, true, *r, progress, nullptr, marker);
                return;
            }
            // Materialise the private copy so the OS assigns its own origin
            // consistently. Never forge or remove provenance on either tree.
            std::unique_ptr<std::remove_pointer_t<copyfile_state_t>, decltype(&copyfile_state_free)>
                state(copyfile_state_alloc(), copyfile_state_free);
            uint32_t yes = 1;
            if (!state || copyfile_state_set(state.get(), COPYFILE_STATE_FORBID_CROSS_MOUNT, &yes))
                throw std::runtime_error("无法配置应用复制");
            check(::copyfile(path, newCopy, state.get(),
                  COPYFILE_ALL | COPYFILE_NOFOLLOW | COPYFILE_RECURSIVE | COPYFILE_EXCL),
                  "创建副本（请选择同一 APFS 卷）");
        }
        walk(newCopy ? newCopy : path, newCopy ? Mode::copy : Mode::apply, nullptr, plan,
             0, true, *r, progress, nullptr, marker);
    });
}


bool ac_compare(const char *path, const char *copy, ACPlan *plan, bool preserveRoot, ACReport *r)
{
    auto output = *r;
    ACReport error{};
    auto ok = run(&error, [&] {
        plan->verified.reset();
        auto pair = std::make_unique<bundle::Pair>();
        pair->preserveRoot = preserveRoot;
        pair->compare(path, copy, plan->root, output);
        r->originalContents = preserveRoot ? pair->original.at("/Contents").st.st_ino : 0;
        r->compressedContents = preserveRoot ? pair->candidate.at("/Contents").st.st_ino : 0;
        plan->verified = std::move(pair);
    });
    if (!ok) ::strlcpy(r->failure, error.failure, sizeof(r->failure));
    return ok;
}

bool ac_recheck(const char *path, const char *copy, const ACPlan *plan, ACPosition position, ACReport *r)
{
    return run(r, [&] {
        if (!plan->verified) throw std::runtime_error("未完成应用校验");
        const bool swapped = position == ACExchanged;
        auto &pair = *plan->verified;
        pair.recheck(path, swapped ? pair.candidate : pair.original, pair.original, position != ACBefore);
        pair.recheck(copy, swapped ? pair.original : pair.candidate, pair.candidate, position != ACBefore);
    });
}
