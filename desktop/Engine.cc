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
#include "BundleUse.hh"
#include "Encode.hh"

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

bool ac_passive(int pid, const char *app, const char *file, uint32_t device, uint64_t inode, bool mapped, bool readOnly)
{
    Stat st{};
    return !::lstat(file, &st) && static_cast<uint32_t>(st.st_dev) == device && st.st_ino == inode
        && passiveUse(pid, app, st, mapped, readOnly);
}

bool ac_busy(const ACPlan *plan, const uint64_t *inodes, int count)
{
    if (count <= 0) return false;
    std::unordered_set<ino_t> open(inodes, inodes + count);
    for (auto &entry : plan->entries) if (open.contains(entry.second.st_ino)) return true;
    return false;
}

namespace {
using namespace appcopy;
using Clock = std::chrono::steady_clock;
enum class Mode { inventory, prepare, apply, copy, install };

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

struct Walk {
    Mode mode;
    ACReport &r;
    ACProgress progress;
    ACMarker marker;
    Job &job;
    const ACPlan *plan;
    ACPlan *prepare;
    time_t now, cutoff;
    bool writable;
    int64_t blockSize;
    Clock::time_point next{};
    std::unordered_set<ino_t> hardlinks;
    std::map<std::string, std::pair<int64_t, int64_t>> groups;

    std::vector<appcopy::File> files;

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
            // Only compressed data forks contribute. Rounding each file
            // independently avoids counting sparse files and tail slack.
            auto plain = (st.st_size / blockSize + (st.st_size % blockSize != 0)) * blockSize;
            r.saving += std::max<int64_t>(0, plain - bytes);
            if (mode == Mode::inventory && marker) mark(marker, st, 0);
            return;
        }
        if (mode == Mode::inventory || st.st_flags || (st.st_mode & 07000)
            || !Writer::accepts(st.st_size) || bytes < st.st_size) return;
        if (st.st_nlink != 1) { ++r.shared; return; }
        if (prepare) {
            // Snapshot eligibility, not an encoding estimate. Read and encode
            // only during the verified write; the plan can only shrink.
            if (!r.bundle && (!allowed || st.st_uid != ::geteuid()
                || (!writable && (st.st_mode & 0222)) || last > cutoff)) return;
            prepare->entries.emplace(relative, st);
            ++r.candidates;
            return;
        }
        auto it = plan->entries.find(relative);
        if (it == plan->entries.end()) return;
        const auto &before = it->second;
        if (mode == Mode::apply ? !unchanged(st, before)
            : st.st_size != before.st_size || !sameTime(st.st_mtimespec, before.st_mtimespec)) {
            ++r.skipped;
            return;
        }
        if (r.bundle) {
            files.push_back({relative, st});
            return;
        }
        if (!allowed || st.st_uid != ::geteuid()) return;
        auto old = job.saved;
        job.process(dir, name, st, true, Tree::generic);
        if (job.saved > old) {
            Stat out{};
            check(::fstatat(dir, name, &out, AT_SYMLINK_NOFOLLOW), "check replaced file");
            mark(marker, out, job.saved - old);
        }
    }

    void visit(int dir, const std::string &prefix, bool allowed)
    {
        std::unique_ptr<DIR, decltype(&closedir)> entries(::fdopendir(::dup(dir)), closedir);
        if (!entries) { ++r.errors; return; }
        while (true) {
            if (mode != Mode::copy && mode != Mode::install && Clock::now() >= next) {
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

void walk(const char *path, Mode mode, ACPlan *prepare, const ACPlan *plan, int days,
          bool writable, ACReport &r, ACProgress progress, ACGroup group, ACMarker marker)
{
    Fd root(::open(path, O_RDONLY | O_DIRECTORY | O_NOFOLLOW_ANY | O_CLOEXEC));
    check(root.fd, "打开目录（不跟随符号链接）");
    Stat st{};
    identify(root.fd, st, r);
    if (mode == Mode::apply && (!r.canWrite || r.bundle || plan->bundle
        || st.st_dev != plan->root.st_dev || st.st_ino != plan->root.st_ino))
        throw std::runtime_error("目录身份或权限已变化，请刷新后重试");
    if ((mode == Mode::copy || mode == Mode::install) && (!r.bundle || st.st_dev != plan->root.st_dev || st.st_ino == plan->root.st_ino))
        throw std::runtime_error("副本身份异常");
    if (prepare) {
        prepare->entries.clear();
        prepare->root = st;
        prepare->bundle = r.bundle;
    }
    Session session;
    Index index("");
    Workspace workspace(root.fd);
    Job job{mode == Mode::apply, false, true, false, root.fd, INT64_MAX, 0, 10,
            st.st_dev, index, workspace, true, true};
    struct statfs fs{};
    check(::fstatfs(root.fd, &fs), "statfs");
    Walk worker{mode, r, progress, marker, job, plan, prepare,
                time(nullptr), days ? time(nullptr) - days * 86400 : INT64_MAX, writable, std::max<int64_t>(1, fs.f_bsize), {}, {}, {}, {}};
    worker.visit(root.fd, "", r.canWrite);
    if (mode == Mode::copy || mode == Mode::install) {
        appcopy::compress(root.fd, worker.files, mode == Mode::install, [&](size_t done, int64_t bytes) {
            if (Clock::now() < worker.next && done < worker.files.size()) return;
            if (!progress(done, bytes)) throw std::runtime_error("已停止");
            worker.next = Clock::now() + std::chrono::milliseconds(180);
        });
        for (auto &file : worker.files)
            if (file.saving) mark(marker, file.st, file.saving);
    }
    r.shared += job.shared;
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
        walk(path, plan ? Mode::prepare : Mode::inventory, plan, nullptr, days, writable,
             *r, progress, group, marker);
    });
}

bool ac_apply(const char *path, const ACPlan *plan, const char *newCopy, bool installing,
              ACReport *r, ACProgress progress, ACMarker marker)
{
    return run(r, [&] {
        if (!plan || plan->entries.empty()) throw std::runtime_error("没有符合条件的文件");
        if (installing && !newCopy) throw std::runtime_error("应用替换缺少暂存路径");
        if (newCopy) {
            struct statfs fs{};
            if (::statfs(path, &fs) || ::strcmp(fs.f_fstypename, "apfs") || fs.f_bsize != 4096)
                throw std::runtime_error("导出需要 4 KiB APFS 卷");
            Stat src{};
            if (!plan->bundle || ::lstat(path, &src) || !unchanged(src, plan->root))
                throw std::runtime_error("应用已变化，请刷新后重试");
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
        auto pair = std::make_unique<bundle::Pair>(path);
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
