#pragma once
#ifdef __APPLE__
#include <algorithm>
#include <array>
#include <atomic>
#include <ctime>
#include <cerrno>
#include <compression.h>
#include <zlib.h>
#include "nix35-pool.hh"
#include <unistd.h>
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
struct LinkIndex;
struct Session;
Session *& current();

inline void check(int rc, const char *what)
{
    if (rc < 0) throw std::system_error(errno, std::generic_category(), what);
}

struct Session {
    LinkIndex *links = nullptr;
    Session *previous;
    std::set<std::pair<dev_t, ino_t>> written;
    uint64_t logical = 0, payload = 0, index = 0, blocks = 0;
    BatchPool pool;
    const bool timing = std::getenv("NIX_APFS_NAR_TIMING") != nullptr;
    uint64_t restoreNs = 0, encodeNs = 0, joinNs = 0;
    std::atomic<uint64_t> codecCpuNs{0};

    static uint64_t threadCpu() noexcept
    {
        struct timespec ts{};
        ::clock_gettime(CLOCK_THREAD_CPUTIME_ID, &ts);
        return uint64_t(ts.tv_sec) * 1000000000 + ts.tv_nsec;
    }
    bool encoding = true;
    // Only a private RestoreSink tree has one known volume and no builder-owned files.
    bool apfsStage = false, metadataReady = false;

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

inline bool preserve(const struct stat & st)
{
    auto *s = current();
    if (!s || s->written.empty()) return false;
    if (!S_ISREG(st.st_mode) || !s->written.count({st.st_dev, st.st_ino})) return false;
    if (st.st_flags != UF_COMPRESSED || st.st_nlink != 1)
        throw std::runtime_error("unexpected flags/links on APFS NAR output");
    return true;
}

class Writer {
    static constexpr size_t chunk = 65536;
    static constexpr size_t forkThreshold = 16384;
    struct Header { uint32_t magic, type; uint64_t length; };
    static_assert(sizeof(Header) == 16);
    // A negative fd is a sizing pass unless the caller requests deferred
    // output. Store callers always use start() with a live APFS fd.
    int fd;
    uint64_t predicted = 0;
    Session &session;
    const uint64_t size;
    uint64_t remaining;
    size_t used = 0, scheduled = 0;
    uint64_t batchStart = 0;
    static constexpr size_t maxWidth = 8;
    static size_t batchWidth(uint64_t length)
    {
        size_t width = maxWidth;
        if (auto value = std::getenv("NIX_APFS_NAR_WIDTH")) {
            if (value[0] < '1' || value[0] > '8' || value[1])
                throw std::runtime_error("NIX_APFS_NAR_WIDTH must be 1..8");
            width = static_cast<size_t>(value[0] - '0');
        }
        return std::min(width, static_cast<size_t>((length + chunk - 1) / chunk));
    }

    const size_t width;
    const size_t scratchBytes;
    std::unique_ptr<unsigned char[]> input, output, scratch;
    std::array<size_t, maxWidth> lengths{};
    std::vector<uint32_t> offsets;
    uint64_t budget = 0;
    size_t capacity = 0;
    size_t inlineBytes = 0;
    bool prepared = false;
    std::unique_ptr<unsigned char[]> retained;

    // No exception, allocation, fd access or TLS lookup on encoder threads.
    static void encode(void *context, size_t i) noexcept
    {
        auto &w = *static_cast<Writer *>(context);
        const auto start = w.session.timing ? Session::threadCpu() : 0;
        w.lengths[i] = compression_encode_buffer(
            w.output.get() + i * chunk * 2, chunk * 2,
            w.input.get() + i * chunk, std::min<uint64_t>(chunk, w.size - w.batchStart - i * chunk),
            w.scratch.get() + i * w.scratchBytes, COMPRESSION_LZFSE);
        if (w.session.timing)
            w.session.codecCpuNs.fetch_add(Session::threadCpu() - start, std::memory_order_relaxed);
    }

    bool emit(bool encoded = false)
    {
        const size_t count = (used + chunk - 1) / chunk;
        if (!encoded) {
            WallTimer timer(session.timing ? &session.encodeNs : nullptr);
            if (count == 1) encode(this, 0);
            else session.pool.apply(count, this, encode, session.timing ? &session.joinNs : nullptr);
            scheduled = 0;
        }

        // BatchPool completes before return. Pack in order and submit one
        // resource-fork write. The packed prefix cannot overlap a later slot.
        const auto start = offsets.back();
        size_t packed = 0;
        for (size_t i = 0; i < count; ++i) {
            const auto n = lengths[i];
            if (!n || n > UINT32_MAX - offsets.back())
                throw std::runtime_error("invalid APFS NAR block length");
            if ((fd >= 0 || budget) && i) std::memmove(output.get() + packed, output.get() + i * chunk * 2, n);
            packed += n;
            offsets.push_back(offsets.back() + static_cast<uint32_t>(n));
        }
        // Only a complete first batch still has the entire original. Require
        // at least one 4 KiB block saved including the resource-fork index.
        if (buffered() && offsets.back() > ((size - 1) & ~uint64_t(4095))) return false;
        if (fd >= 0)
            check(::fsetxattr(fd, "com.apple.ResourceFork", output.get(), packed,
                start, 0), "write APFS NAR batch");
        else if (budget && size > width * chunk) {
            // Single-batch files already fit in output. Beyond the RAM
            // ceiling, continue counting without spilling a partial file.
            if (offsets.back() > capacity) retained.reset();
            else {
                if (!retained) retained.reset(new unsigned char[capacity]);
                std::memcpy(retained.get() + (start - offsets.front()), output.get(), packed);
            }
        }
        session.payload += packed;
        session.blocks += count;
        batchStart += used;
        used = 0;
        return true;
    }

    bool plain(bool writePlain)
    {
        if (!buffered()) throw std::runtime_error("incomplete APFS fallback");
        if (writePlain) {
            size_t pos = 0;
            while (pos < used) {
                auto rc = ::write(fd, input.get() + pos, used - pos);
                if (rc < 0 && errno == EINTR) continue;
                check(rc, "write uncompressed APFS file");
                if (!rc) throw std::runtime_error("short APFS fallback write");
                pos += rc;
            }
        }
        return false;
    }

public:
    static bool accepts(uint64_t n)
    {
        // On 4 KiB APFS an inline attribute over 128 B costs a whole block.
        return (n && n < 512) || (n > 4096 && n <= 0x7ff00000ULL);
    }

    static std::unique_ptr<Writer> start(int fd, uint64_t size)
    {
        auto *s = current();
        // Choose the representation before consuming any bytes. Even a worst
        // case 2x expansion must fit the type-12 32-bit offset table.
        if (!s || !s->encoding || !accepts(size)) return {};
        if (!s->apfsStage) {
            struct statfs fs{};
            check(::fstatfs(fd,&fs), "APFS NAR volume");
            if (std::strcmp(fs.f_fstypename,"apfs")) return {};
        }
        return std::make_unique<Writer>(fd,*s,size);
    }

    Writer(int file, Session &s, uint64_t length)
        : fd(file), session(s), size(length), remaining(length),
          width(batchWidth(length)),
          scratchBytes((compression_encode_scratch_buffer_size(COMPRESSION_LZFSE) + 63) & ~size_t(63)),
          input(new unsigned char[width * chunk]),
          output(new unsigned char[width * chunk * 2]),
          scratch(new unsigned char[width * scratchBytes])
    {
        auto entries = 1 + (size+chunk-1)/chunk;
        offsets.reserve(entries);
        offsets.push_back(static_cast<uint32_t>(entries*4));
    }

    ~Writer()
    {
        // Input errors can unwind the parser while helpers still own slots.
        if (scheduled) session.pool.wait();
    }

    void append(std::string_view data, bool streaming = false)
    {
        if (data.size() > remaining) throw std::runtime_error("excess NAR contents");
        remaining -= data.size();
        while (!data.empty()) {
            size_t n = std::min(width*chunk-used,data.size());
            std::memcpy(input.get()+used,data.data(),n);
            used += n;
            data.remove_prefix(n);
            if (used == width*chunk && (remaining || !data.empty())) emit();
            else if (streaming && remaining && size > width * chunk && used / chunk > scheduled) {
                // Large, non-bufferable NARs cannot link early. Encode full
                // slots while the client decompresses the rest of this batch.
                scheduled = used / chunk;
                WallTimer timer(session.timing ? &session.encodeNs : nullptr);
                session.pool.submit(scheduled, this, encode);
            }
        }
    }

    bool buffered() const { return used == size; }

    // Delay creation of a private output inode, not encoding. Even a tiny
    // inline result may use zero blocks, so the limit must be nonzero.
    void deferOutput(uint64_t limit, size_t ramLimit)
    {
        if (fd >= 0 || remaining != size || !limit || !ramLimit)
            throw std::runtime_error("invalid deferred APFS output budget");
        budget = limit;
        capacity = std::min<uint64_t>(limit, ramLimit);
    }

    uint64_t estimatedBytes() const { return predicted; }
    bool usedFork() const { return offsets.size() > 1; }

    bool finish(bool writePlain = true)
    {
        if (remaining) throw std::runtime_error("short NAR contents");
        const bool tiny = size < 512;
        const bool small = size < forkThreshold;
        size_t n = 0;
        auto *payload = output.get() + sizeof(Header);
        if (tiny) {
            uLongf bytes = 128 - sizeof(Header);
            WallTimer timer(session.timing ? &session.encodeNs : nullptr);
            const auto start = session.timing ? Session::threadCpu() : 0;
            const int rc = ::compress2(payload, &bytes, input.get(), used, 6);
            if (session.timing)
                session.codecCpuNs.fetch_add(Session::threadCpu() - start, std::memory_order_relaxed);
            if (rc == Z_BUF_ERROR) return plain(writePlain);
            if (rc != Z_OK) throw std::runtime_error("APFS inline zlib encoding failed");
            n = bytes;
        } else if (small) {
            WallTimer timer(session.timing ? &session.encodeNs : nullptr);
            // A single LZFSE stream works in both type 11 and type 12.
            // Encode once at full capacity, then choose the container.
            encode(this, 0);
            n = lengths[0];
            if (!n) throw std::runtime_error("APFS inline LZFSE encoding failed");
        }
        if (small && n <= 3802 - sizeof(Header)) {
            inlineBytes = n;
            predicted = sizeof(Header) + n <= 128 ? 0 : 4096;
        } else {
            if (used && !emit(small)) return plain(writePlain);
            if (offsets.front() != offsets.size() * sizeof(uint32_t))
                throw std::runtime_error("APFS NAR index mismatch");
            predicted = (uint64_t(offsets.back()) + 4095) & ~uint64_t(4095);
        }
        if (fd < 0) {
            prepared = budget && predicted <= budget;
            return !budget || prepared;
        }
        publish();
        return true;
    }

    void commit(int file, int src)
    {
        if (!prepared || fd >= 0 || file < 0)
            throw std::runtime_error("invalid deferred APFS commit");
        fd = file;
        if (!inlineBytes) {
            if (!retained && size > width * chunk) {
                // Only an accepted output above the cap needs a second pass.
                if (::lseek(src, 0, SEEK_SET) != 0) throw std::runtime_error("cannot rewind APFS source");
                Writer stream(file, session, size);
                if (!stream.fromFile(src, [] {})) throw std::runtime_error("APFS source changed during replay");
                return;
            }
            auto data = retained ? retained.get() : output.get();
            const auto end = offsets.back();
            for (size_t pos = offsets.front(); pos < end;) {
                auto n = std::min<size_t>(end - pos, maxWidth * chunk);
                check(::fsetxattr(fd, "com.apple.ResourceFork", data, n, pos, 0), "write deferred APFS data");
                pos += n;
                data += n;
            }
        }
        publish();
    }

private:
    void publish()
    {
        size_t indexBytes = sizeof(Header);
        if (inlineBytes) {
            if (size >= 512) std::memmove(output.get() + sizeof(Header), output.get(), inlineBytes);
            Header h{0x636d7066,size < 512 ? 3u : 11u,size};
            std::memcpy(output.get(), &h, sizeof(h));
            check(::fsetxattr(fd,"com.apple.decmpfs",output.get(),sizeof(h)+inlineBytes,0,XATTR_CREATE),
                "write inline APFS data");
            session.payload += inlineBytes;
            ++session.blocks;
        } else {
            const auto bytes = offsets.size()*sizeof(uint32_t);
            check(::fsetxattr(fd,"com.apple.ResourceFork",offsets.data(),bytes,0,0),
                "write APFS NAR index");
            Header h{0x636d7066,12,size};
            check(::fsetxattr(fd,"com.apple.decmpfs",&h,sizeof(h),0,XATTR_CREATE),
                "write APFS NAR header");
            indexBytes += bytes;
        }
        // Publish the compressed flag only after all data and metadata exist.
        struct stat st{};
        check(::fstat(fd,&st),"stat APFS NAR output");
        if (!S_ISREG(st.st_mode) || st.st_size || st.st_nlink!=1 || st.st_flags)
            throw std::runtime_error("unexpected APFS NAR output");
        check(::fchflags(fd,UF_COMPRESSED),"activate APFS NAR");
        session.written.emplace(st.st_dev, st.st_ino);
        session.index += indexBytes;
        session.logical += size;
    }

public:
    template<class Interrupt, class Observe>
    void readFrom(int src, Interrupt interrupt, Observe && observe)
    {
        std::array<char, chunk> buffer;
        while (true) {
            interrupt();
            auto got = ::read(src, buffer.data(), buffer.size());
            if (got < 0 && errno == EINTR) continue;
            check(got, "read APFS source");
            if (!got) break;
            std::string_view data{buffer.data(), static_cast<size_t>(got)};
            observe(data);
            append(data);
        }
        if (remaining) throw std::runtime_error("short APFS source");
    }

    template<class Interrupt>
    bool fromFile(int src, Interrupt interrupt)
    {
        readFrom(src, interrupt, [](std::string_view) {});
        return finish(false);
    }
};
}
#endif
