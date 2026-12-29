// One confirmed list, no daemon or user-supplied file plans, staging paths or commands.
// This binary does not link the GUI's general directory writer.
#include "Engine.h"
#include "apfs-nar.hh"
#include <fcntl.h>
#include <sys/clonefile.h>
#include "cold.hh"
#include <charconv>
#include <filesystem>
#include <functional>
#include <map>
#include <pwd.h>
#include <signal.h>
#include <spawn.h>
#include <sys/wait.h>
#include <unordered_map>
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

namespace {
using cold::Fd;
using cold::check;
using bundle::Stat;
using bundle::require;
constexpr int directory = O_RDONLY | O_DIRECTORY | O_CLOEXEC | O_NOFOLLOW_ANY;

uint64_t number(std::string_view text)
{
    uint64_t value{};
    auto end = text.data() + text.size();
    auto result = std::from_chars(text.data(), end, value);
    if (result.ec != std::errc() || result.ptr != end || !value) throw std::runtime_error("无效的文件身份");
    return value;
}

void emit(const std::string &line)
{
    if (std::puts(line.c_str()) < 0 || std::fflush(stdout)) throw std::runtime_error("与应用的连接已中断");
}

Stat identity(int fd)
{
    Stat s{};
    check(::fstat(fd, &s), "核实目录");
    return s;
}

bool matches(int fd, const char *path, const Stat &expected)
{
    Stat s{};
    return !::fstatat(fd, path, &s, AT_SYMLINK_NOFOLLOW) && S_ISDIR(s.st_mode)
        && s.st_ino == expected.st_ino && s.st_dev == expected.st_dev && s.st_uid == expected.st_uid;
}

// Only fixed system executables. Do not pass the caller's environment, terminal
// or home directory to a program inspecting another vendor's signed bundle.
pid_t spawn(const char *const *args, int output = -1)
{
    posix_spawn_file_actions_t actions;
    auto checked = [](int rc) {
        if (rc) throw std::system_error(rc, std::generic_category(), "启动系统检查");
    };
    checked(posix_spawn_file_actions_init(&actions));
    struct Destroy {
        posix_spawn_file_actions_t *p;
        ~Destroy() { posix_spawn_file_actions_destroy(p); }
    } destroy{&actions};
    checked(posix_spawn_file_actions_addopen(&actions, 0, "/dev/null", O_RDONLY, 0));
    checked(posix_spawn_file_actions_addopen(&actions, 2, "/dev/null", O_WRONLY, 0));
    checked(posix_spawn_file_actions_adddup2(&actions, output < 0 ? 2 : output, 1));
    const char *env[] = {"PATH=/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL=C", nullptr};
    pid_t pid;
    checked(::posix_spawn(&pid, args[0], &actions, nullptr, const_cast<char **>(args), const_cast<char **>(env)));
    return pid;
}

bool succeeded(pid_t pid)
{
    int status;
    while (::waitpid(pid, &status, 0) < 0) if (errno != EINTR) return false;
    return WIFEXITED(status) && !WEXITSTATUS(status);
}

void verify(const std::string &path, const std::function<void()> &recheck = {})
{
    const char *args[] = {"/usr/bin/codesign", "--verify", "--strict", "--deep", "--all-architectures",
        "-R=anchor apple generic and certificate leaf[field.1.2.840.113635.100.6.1.13] exists", path.c_str(), nullptr};
    auto pid = spawn(args);
    try {
        if (recheck) recheck();
    } catch (...) {
        // The caller may roll back as soon as we throw.
        succeeded(pid);
        throw;
    }
    require(succeeded(pid), "仅支持通过完整签名验证的第三方 Developer ID 应用", path);
}

// Check device/inode pairs across users, not a substring of a displayed path.
// Exclude only this worker's pinned wrapper. No path names are collected.
void idle(const std::string &path, const bundle::Tree &source)
{
    std::unordered_map<ino_t, const Stat *> items;
    for (auto &[_, entry] : source) items.emplace(entry.st.st_ino, &entry.st);
    auto dev = source.at("").st.st_dev;
    int descriptors[2];
    check(::pipe(descriptors), "创建占用检查管道");
    Fd reader(descriptors[0]), writer(descriptors[1]);
    check(::fcntl(reader.fd, F_SETFD, FD_CLOEXEC), "占用检查管道");
    auto exclude = "^" + std::to_string(::getpid());
    const char *args[] = {"/usr/sbin/lsof", "-nP", "-FfaDi", "-p", exclude.c_str(), nullptr};
    auto pid = spawn(args, writer.fd);
    ::close(writer.fd);
    writer.fd = -1;
    std::unique_ptr<FILE, decltype(&::fclose)> input(::fdopen(reader.fd, "r"), ::fclose);
    if (!input) throw std::runtime_error("无法读取占用检查结果");
    reader.fd = -1;
    bool seen = false, busy = false, sameDevice = false;
    pid_t process = 0;
    bool mapped = false, readOnly = false;
    pid_t blocker = 0;
    char line[128];
    while (::fgets(line, sizeof(line), input.get())) {
        if (*line == 'p') process = ::atoi(line + 1);
        if (*line == 'f') {
            sameDevice = readOnly = false;
            mapped = std::string_view(line) == "ftxt\n";
        }
        if (*line == 'a') {
            readOnly = line[1] == 'r';
            if (line[1] == 'w' || line[1] == 'u') mapped = false;
        }
        if (*line == 'D') sameDevice = ::strtoul(line + 1, nullptr, 0) == static_cast<uint32_t>(dev);
        if (*line == 'i' && sameDevice) {
            seen = true;
            auto item = items.find(::strtoull(line + 1, nullptr, 10));
            if (!busy && item != items.end() && !passiveUse(process, path, *item->second, mapped, readOnly)) {
                busy = true;
                blocker = process;
            }
        }
    }
    if (!succeeded(pid) || !seen || ::ferror(input.get())) throw std::runtime_error("无法核实系统中的应用占用");
    if (busy) throw std::runtime_error("进程 " + std::to_string(blocker) + " 正在使用应用或无法确认只读，请退出后重试。");
}

void validate(const std::string &path, const bundle::Tree &tree, gid_t group)
{
    require(tree.contains("/Contents") && S_ISDIR(tree.at("/Contents").st.st_mode), "应用结构不受支持", path);
    for (auto &[suffix, entry] : tree) {
        auto &s = entry.st;
        require(suffix.empty() || suffix == "/Contents" || suffix.starts_with("/Contents/"),
                "应用在 Contents 之外含有文件", path + suffix);
        require(s.st_gid == group && (S_ISLNK(s.st_mode) || !(s.st_mode & S_IWOTH))
                && bundle::acl(path + suffix).empty(), "包含其他属组、开放写权限或特殊 ACL", path + suffix);
    }
}

struct Stage {
    std::string path;
    bool discard = true;
    Stage() {
        char temp[] = "/private/var/tmp/.apfs-exchange-XXXXXXXX";
        if (!::mkdtemp(temp)) throw std::system_error(errno, std::generic_category(), "创建私有暂存目录");
        path = temp;
    }
    ~Stage() {
        if (discard) {
            std::error_code ec;
            std::filesystem::remove_all(path, ec);
        }
    }
};

struct Marker { Stat st; int64_t saving; };
struct AppManagementDenied {};
struct NoSavings {};
struct AlreadyCompressed {};
struct RecoveryRequired : std::runtime_error { using std::runtime_error::runtime_error; };

std::vector<Marker> compress(const std::string &copy, int root)
{
    std::vector<appcopy::File> files;
    for (auto &[suffix, entry] : bundle::snapshot(copy)) {
        auto &st = entry.st;
        if (!S_ISREG(st.st_mode) || st.st_flags || (st.st_mode & 07000)
            || !cold::Writer::accepts(st.st_size) || st.st_blocks * 512 < st.st_size) continue;
        files.push_back({suffix.substr(1), st});
    }
    size_t next = 500;
    appcopy::compress(root, files, true, [&](size_t count, int64_t) {
        if (count < next) return;
        emit("P 正在制作压缩副本 · 已处理 " + std::to_string(count) + " 个文件");
        next = count + 500;
    });
    std::vector<Marker> result;
    for (auto &file : files)
        if (file.saving) result.push_back({file.st, file.saving});
    if (result.empty()) throw NoSavings{};
    return result;
}

void journal(int dir, const std::string &source, const Stat &a, const Stat &b, const Stat &original, const Stat &candidate)
{
    Fd file(::openat(dir, "exchange.txt", O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600));
    check(file.fd, "创建交换记录");
    check(::dprintf(file.fd, "%s\n%u\n%llu %llu\n%llu %llu\n", source.c_str(), unsigned(a.st_dev),
                    a.st_ino, b.st_ino, original.st_ino, candidate.st_ino), "写入交换记录");
    check(::fsync(file.fd), "保存交换记录");
}

void validateName(const std::string &name)
{
    require(name.size() > 4 && name.size() <= NAME_MAX && name.front() != '.' && name.ends_with(".app")
            && name.find('/') == std::string::npos && std::none_of(name.begin(), name.end(),
               [](unsigned char c) { return c < 32 || c == 127; }), "无效的应用名称", "");
}

void replace(const std::string &apps, const std::string &name, const std::string &trash,
             uid_t owner, dev_t device, ino_t rootID, ino_t contentsID, bool batch)
{
    validateName(name);
    auto source = apps + "/" + name;
    Fd applications(::open(apps.c_str(), directory));
    Fd root(::openat(applications.fd, name.c_str(), directory));
    check(root.fd, "打开应用");
    const auto a = identity(root.fd);
    auto contents = [](int fd) {
        Stat s{};
        check(::fstatat(fd, "Contents", &s, AT_SYMLINK_NOFOLLOW), "核实 Contents");
        return s;
    };
    auto original = contents(root.fd);
    struct statfs fs{};
    check(::fstatfs(root.fd, &fs), "核实文件系统");
    require(!std::strcmp(fs.f_fstypename, "apfs") && fs.f_bsize == 4096 && !(fs.f_flags & MNT_RDONLY)
            && a.st_uid == ::geteuid() && a.st_gid == ::getegid() && a.st_dev == device && a.st_ino == rootID
            && S_ISDIR(original.st_mode) && original.st_ino == contentsID && original.st_dev == device,
            "应用身份、属主或卷不符合要求", source);
    check(::flock(root.fd, LOCK_EX | LOCK_NB), "另有操作正在处理此应用");

    // We only need a destination for an exclusive rename, not a listing of
    // the user's Trash. Never follow a link or open an existing item in it.
    Fd bin(::open(trash.c_str(), O_SEARCH | O_NOFOLLOW_ANY | O_CLOEXEC));
    check(bin.fd, "无法使用当前用户的废纸篓");
    auto trashRoot = identity(bin.fd);
    require(trashRoot.st_uid == owner && !(trashRoot.st_mode & 0077) && trashRoot.st_dev == device,
            "废纸篓的属主、权限或卷不符合要求", trash);

    emit("P 检查签名、权限和占用");
    // Bind validation, comparison and both exchange guards to one snapshot.
    bundle::Pair pair(source);
    if (batch && std::any_of(pair.original.begin(), pair.original.end(), [](const auto &entry) {
        const auto &st = entry.second.st;
        return S_ISREG(st.st_mode) && (st.st_flags & UF_COMPRESSED);
    })) throw AlreadyCompressed{};
    validate(source, pair.original, a.st_gid);
    verify(source);
    idle(source, pair.original);
    require(matches(applications.fd, name.c_str(), a) && matches(root.fd, "Contents", original),
            "应用已更换", source);
    Stage work;
    auto copy = work.path + "/" + name;
    Fd stage(::open(work.path.c_str(), directory));
    auto staging = identity(stage.fd);
    require(staging.st_uid == ::geteuid() && !(staging.st_mode & 0077) && staging.st_dev == device,
            "暂存目录不符合要求", work.path);
    emit("P 制作同卷私有副本");
    check(::fclonefileat(root.fd, stage.fd, name.c_str(), CLONE_ACL | CLONE_NOFOLLOW_ANY), "创建应用克隆");
    Fd candidate(::openat(stage.fd, name.c_str(), directory));
    const auto b = identity(candidate.fd), compressed = contents(candidate.fd);
    auto records = compress(copy, candidate.fd);
    emit("P 比对全部内容、属主、权限和安全标签");
    ACReport report{};
    report.device = device;
    report.rootID = b.st_ino;
    pair.preserveRoot = true;
    pair.compare(source, copy, a, report);
    auto aligned = [&](bool swapped) {
        return matches(applications.fd, name.c_str(), a) && matches(stage.fd, name.c_str(), b)
            && matches(root.fd, "Contents", swapped ? compressed : original)
            && matches(candidate.fd, "Contents", swapped ? original : compressed);
    };
    auto recheck = [&](bool swapped, bool exchanged) {
        pair.recheck(source, swapped ? pair.candidate : pair.original, pair.original, exchanged);
        pair.recheck(copy, swapped ? pair.original : pair.candidate, pair.candidate, exchanged);
    };
    auto swap = [&] { return ::renameatx_np(root.fd, "Contents", candidate.fd, "Contents", RENAME_SWAP); };
    journal(stage.fd, source, a, b, original, compressed);
    emit("S " + work.path + " " + std::to_string(b.st_ino) + " " + std::to_string(compressed.st_ino));
    for (const auto &[st, saving] : records)
        check(std::printf("M %llu %lld %ld %ld %lld %lld\n", st.st_ino, st.st_size,
              st.st_mtimespec.tv_sec, st.st_mtimespec.tv_nsec, st.st_blocks, saving), "传送压缩记录");

    idle(source, pair.original);
    emit("P 交换 Contents 并复核签名");
    recheck(false, false);
    require(aligned(false), "交换前应用身份不一致", source);
    if (swap()) {
        if (errno == EPERM) throw AppManagementDenied{};
        check(-1, "替换应用");
    }
    work.discard = false;
    std::string dest = name;
    try {
        require(aligned(true), "交换后身份异常", source);
        verify(source, [&] { recheck(true, true); });
        require(aligned(true) && matches(AT_FDCWD, trash.c_str(), trashRoot), "应用或废纸篓已更换", source);
        if (::renameatx_np(stage.fd, name.c_str(), bin.fd, dest.c_str(), RENAME_EXCL)) {
            if (errno != EEXIST) check(-1, "原件移入废纸篓");
            dest = "APFS-" + work.path.substr(work.path.size() - 8) + "-" + name;
            check(::renameatx_np(stage.fd, name.c_str(), bin.fd, dest.c_str(), RENAME_EXCL), "原件移入废纸篓");
        }
    } catch (const std::exception &e) {
        auto keep = "无法确认是否已恢复，请保留原安装及暂存目录 " + work.path + "。" + e.what();
        if (!aligned(true) || swap() || !aligned(false)) throw RecoveryRequired(keep);
        try {
            verify(source);
            recheck(false, true);
            work.discard = true;
        } catch (...) { throw RecoveryRequired(keep); }
        throw std::runtime_error(std::string("原应用已恢复。") + e.what());
    }
    // Commit point. Never roll back from a user-controlled location.
    work.discard = true;
    emit("T " + trash + "/" + dest);
}
struct Target {
    std::string name;
    dev_t device;
    ino_t root, contents;
};

std::vector<Target> targets(int argc, char **argv, bool batch)
{
    if (argc < 6 || (argc - 2) % 4 || argc > 2 + 512 * 4 || (!batch && argc != 6))
        throw std::runtime_error("无效的授权清单");
    std::vector<Target> list;
    std::set<std::pair<dev_t, ino_t>> roots;
    for (int i = 2; i < argc; i += 4) {
        validateName(argv[i]);
        auto dev = number(argv[i + 1]);
        auto root = number(argv[i + 2]);
        if (dev > INT32_MAX || !roots.emplace(dev, root).second)
            throw std::runtime_error("重复或无效的应用身份");
        list.push_back({argv[i], dev_t(dev), root, number(argv[i + 3])});
    }
    return list;
}

void report(const std::exception &error, bool fatal = false)
{
    std::string reason(error.what());
    for (char &c : reason) if (c == '\n' || c == '\r') c = ' ';
    emit((fatal ? "F " : "E ") + reason);
}

// The authenticated argv fixes all authority. stdin can only advance to a
// later 1-based entry or end the session. Never start the next app eagerly.
template<class Operation>
void serve(const std::vector<Target> &list, Operation operation)
{
    emit("R");
    size_t last = 0;
    char command[16];
    while (last < list.size() && std::fgets(command, sizeof(command), stdin)) {
        std::string_view line(command);
        if (!line.ends_with('\n')) return;
        auto index = number(line.substr(0, line.size()-1));
        if (index <= last || index > list.size()) return;
        last = index;
        bool halt = false;
        try {
            operation(list[index - 1]);
        } catch (const NoSavings &) {
            emit("N");
        } catch (const AlreadyCompressed &) {
            emit("K");
        } catch (const AppManagementDenied &) {
            emit("A");
            halt = true;
        } catch (const RecoveryRequired &e) {
            report(e, true);
            halt = true;
        } catch (const std::exception &e) {
            report(e);
        }
        // The per-item Stage destructor has run. Only now can the GUI
        // distinguish an interrupted exchange from an ordinary rejection.
        emit("D " + std::to_string(index));
        if (halt) return;
    }
}
}

int main(int argc, char **argv)
{
    try {
        ::signal(SIGPIPE, SIG_IGN);
        ::umask(0077);
        check(::chdir("/"), "切换工作目录");
        if (argc < 2 || ::getuid() || ::geteuid() || ::getegid() || !::getenv("SUDO_UID"))
            throw std::runtime_error("只能通过一次性管理员授权运行");
        auto uid = number(::getenv("SUDO_UID"));
        auto user = uid < UINT32_MAX ? ::getpwuid(uid) : nullptr;
        if (!user || !user->pw_dir || !std::string_view(user->pw_dir).starts_with("/Users/"))
            throw std::runtime_error("无法核实本地用户");
        std::string trash = std::string(user->pw_dir) + "/.Trash";
        check(::setenv("NIX_APFS_NAR", "1", 1), "启用压缩");
        bool batch = std::string_view(argv[1]) == "batch";
        if (!batch && std::string_view(argv[1]) != "single") return 1;
        auto list = targets(argc, argv, batch);
        serve(list, [&](const Target &app) {
            replace("/Applications", app.name, trash, uid, app.device, app.root, app.contents, batch);
        });
        return 0;
    } catch (const std::exception &) {
        return 1;
    }
}
