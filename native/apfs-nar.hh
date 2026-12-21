#pragma once
#ifdef __APPLE__
#include <algorithm>
#include <array>
#include <cerrno>
#include <compression.h>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <set>
#include <stdexcept>
#include <string_view>
#include <sys/mount.h>
#include <sys/stat.h>
#include <sys/xattr.h>
#include <system_error>
#include <vector>

namespace nix::apfsNar {

// A single TLS slot defined in libutil and shared with libstore. Only the
// synchronous NAR restore and its metadata pass can use this import's inodes.
struct Session;
Session *& current();

inline void check(int rc, const char *what)
{
    if (rc < 0) throw std::system_error(errno, std::generic_category(), what);
}

struct Session {
    Session *previous;
    std::set<std::pair<dev_t, ino_t>> written;
    uint64_t logical = 0, payload = 0, index = 0, blocks = 0;
    bool encoding = true;

    Session() : previous(current())
    {
        auto val = std::getenv("NIX_APFS_NAR");
        current() = val && std::string_view(val) == "1" ? this : nullptr;
    }
    Session(const Session &) = delete;
    Session & operator=(const Session &) = delete;
    ~Session()
    {
        current() = previous;
    }
    void report() const
    {
        if (std::getenv("NIX_APFS_NAR_STATS"))
            std::fprintf(stderr,
                "APFS_NAR files=%zu logical=%llu payload=%llu index=%llu blocks=%llu\n",
                written.size(), (unsigned long long) logical, (unsigned long long) payload,
                (unsigned long long) index, (unsigned long long) blocks);
    }
};

inline bool preserve(const char *path)
{
    auto *s = current();
    if (!s || s->written.empty()) return false;
    struct stat st{};
    check(::lstat(path, &st), "stat restored file");
    if (!S_ISREG(st.st_mode) || !s->written.count({st.st_dev, st.st_ino})) return false;
    if (st.st_flags != UF_COMPRESSED || st.st_nlink != 1)
        throw std::runtime_error("unexpected flags/links on APFS NAR output");
    return true;
}

class Writer {
    static constexpr size_t chunk = 65536;
    int fd;
    Session &session;
    const uint64_t size;
    uint64_t remaining;
    size_t used = 0;
    std::array<unsigned char, chunk> input;
    std::array<unsigned char, chunk * 2> output;
    std::vector<unsigned char> scratch;
    std::vector<uint32_t> offsets;

    void emit()
    {
        size_t n = compression_encode_buffer(output.data(), output.size(),
            input.data(), used, scratch.data(), COMPRESSION_LZFSE);
        if (!n || n > UINT32_MAX - offsets.back())
            throw std::runtime_error("invalid APFS NAR block length");
        check(::fsetxattr(fd, "com.apple.ResourceFork", output.data(), n,
            offsets.back(), 0), "write APFS NAR block");
        offsets.push_back(offsets.back() + static_cast<uint32_t>(n));
        session.payload += n;
        ++session.blocks;
        used = 0;
    }

public:
    static std::unique_ptr<Writer> start(int fd, uint64_t size)
    {
        auto *s = current();
        // Choose the representation before consuming any bytes. Even a worst
        // case 2x expansion must fit the type-12 32-bit offset table.
        if (!s || !s->encoding || size < 16384 || size > 0x7ff00000ULL) return {};
        struct statfs fs{};
        check(::fstatfs(fd,&fs), "APFS NAR volume");
        if (std::strcmp(fs.f_fstypename,"apfs")) return {};
        return std::make_unique<Writer>(fd,*s,size);
    }

    Writer(int file, Session &s, uint64_t length)
        : fd(file), session(s), size(length), remaining(length),
          scratch(compression_encode_scratch_buffer_size(COMPRESSION_LZFSE))
    {
        auto entries = 1 + (size+chunk-1)/chunk;
        offsets.reserve(entries);
        offsets.push_back(static_cast<uint32_t>(entries*4));
    }

    void append(std::string_view data)
    {
        if (data.size() > remaining) throw std::runtime_error("excess NAR contents");
        remaining -= data.size();
        while (!data.empty()) {
            size_t n = std::min(chunk-used,data.size());
            std::memcpy(input.data()+used,data.data(),n);
            used += n;
            data.remove_prefix(n);
            if (used == chunk) emit();
        }
    }

    void finish()
    {
        if (remaining) throw std::runtime_error("short NAR contents");
        if (used) emit();
        // All supported macOS architectures are little endian. Publish the
        // compressed flag last, after both the offset table and header exist.
        const auto bytes = offsets.size()*sizeof(uint32_t);
        if (offsets.front()!=bytes) throw std::runtime_error("APFS NAR index mismatch");
        check(::fsetxattr(fd,"com.apple.ResourceFork",offsets.data(),bytes,0,0),
            "write APFS NAR index");
        struct Header { uint32_t magic, type; uint64_t length; };
        static_assert(sizeof(Header)==16);
        Header h{0x636d7066,12,size};
        check(::fsetxattr(fd,"com.apple.decmpfs",&h,sizeof(h),0,XATTR_CREATE),
            "write APFS NAR header");
        struct stat st{};
        check(::fstat(fd,&st),"stat APFS NAR output");
        if (!S_ISREG(st.st_mode) || st.st_size || st.st_nlink!=1 || st.st_flags)
            throw std::runtime_error("unexpected APFS NAR output");
        check(::fchflags(fd,UF_COMPRESSED),"activate APFS NAR");
        session.written.emplace(st.st_dev, st.st_ino);
        session.index += bytes+sizeof(h);
        session.logical += size;
    }
};
}
#endif
