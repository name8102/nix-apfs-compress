// Only edit the private clone in a worker slot. The coordinator validates
// metadata and the complete NAR before publishing it under the Store locks.
#include "apfs-nar.hh"
#include <filesystem>
#include <fcntl.h>
#include <string>
#include "cold.hh"

namespace fs = std::filesystem;
namespace nix::apfsNar {
Session *& current()
{
    static thread_local Session *slot = nullptr;
    return slot;
}
}
using namespace nix::apfsNar;

struct File {
    int fd;
    explicit File(const fs::path &path, int flags)
        : fd(::open(path.c_str(), flags | O_NOFOLLOW_ANY | O_CLOEXEC | O_NONBLOCK, 0600))
    {
        check(fd, "open private APFS file");
    }
    File(const File &) = delete;
    ~File() { if (fd >= 0) ::close(fd); }
    void finish() {
        const int tmp = fd;
        fd = -1;
        check(::close(tmp), "close APFS candidate");
    }
};

struct Backfill {
    uint64_t minimum, percent;
    uint64_t inlined = 0, forked = 0;
    static constexpr auto tmp = "encoding";

    void visit(const fs::path &path)
    {
        struct stat st{};
        check(::lstat(path.c_str(), &st), "stat private clone");
        if (S_ISDIR(st.st_mode)) {
            std::vector<fs::path> children;
            for (auto &e : fs::directory_iterator(path)) children.push_back(e.path());
            for (auto &child : children) visit(child);
            return;
        }
        if (!S_ISREG(st.st_mode) || st.st_flags || st.st_nlink != 1 ||
            st.st_uid != geteuid() || st.st_blocks * 512 < st.st_size ||
            uint64_t(st.st_size) < minimum || !Writer::accepts(st.st_size)) return;

        File src(path, O_RDONLY);
        File dst(tmp, O_WRONLY | O_CREAT | O_EXCL);
        auto writer = Writer::start(dst.fd, st.st_size);
        if (!writer || !writer->fromFile(src.fd, [] {})) {
            check(::unlink(tmp), "discard unprofitable encoding");
            return;
        }
        check(::fchown(dst.fd, st.st_uid, st.st_gid), "restore owner");
        check(::fchmod(dst.fd, st.st_mode & 0777), "restore mode");
        dst.finish();
        struct stat out{};
        check(::lstat(tmp, &out), "stat encoded file");
        if (out.st_size != st.st_size || out.st_flags != UF_COMPRESSED)
            throw std::runtime_error("unexpected encoded file");
        if (out.st_blocks >= st.st_blocks ||
            uint64_t(st.st_blocks - out.st_blocks) * 100 < uint64_t(st.st_blocks) * percent) {
            check(::unlink(tmp), "discard unprofitable encoding");
            return;
        }

        const auto parent = path.parent_path();
        struct stat dir{};
        if (!parent.empty()) {
            check(::lstat(parent.c_str(), &dir), "stat parent");
            if (!(dir.st_mode & S_IWUSR))
                check(::chmod(parent.c_str(), (dir.st_mode & 0777) | S_IWUSR), "unlock clone");
        }
        check(::rename(tmp, path.c_str()), "replace cloned file");
        if (!parent.empty() && !(dir.st_mode & S_IWUSR))
            check(::chmod(parent.c_str(), dir.st_mode & 0777), "restore parent");
        if (writer->usedFork()) ++forked;
        else ++inlined;
    }
};

int main(int argc, char **argv)
try {
    if (argc == 12 && std::string_view(argv[1]) == "compact") return cold::run(argv);
    if (argc != 4) throw std::runtime_error("expected worker directory, minimum size and percent");
    File work(argv[1], O_RDONLY | O_DIRECTORY);
    struct stat st{};
    check(::fstat(work.fd, &st), "stat worker directory");
    if (st.st_uid != geteuid() || (st.st_mode & 0077)) throw std::runtime_error("unsafe workspace");
    check(::fchdir(work.fd), "enter worker directory");
    Backfill job{std::stoull(argv[2]), std::stoull(argv[3])};
    if (job.percent > 100) throw std::runtime_error("invalid savings threshold");
    setenv("NIX_APFS_NAR", "1", 1);
    // Six outer slots share the CPU. Only large files need a helper thread.
    setenv("NIX_APFS_NAR_WIDTH", "2", 1);
    Session session;
    job.visit("candidate");
    std::printf("%llu %llu\n", job.inlined, job.forked);
    return 0;
} catch (const std::exception &e) {
    std::fprintf(stderr, "%s\n", e.what());
    return 1;
}
