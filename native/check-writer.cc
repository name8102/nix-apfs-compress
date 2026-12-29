// Standalone Darwin stress test. Run with assertions enabled on APFS.
#include "apfs-nar.hh"
#include <cassert>
#include <fcntl.h>
#include <random>
#include <unistd.h>
#include <vector>

namespace nix::apfsNar {
Session *& current()
{
    static thread_local Session *slot = nullptr;
    return slot;
}
}

using namespace nix::apfsNar;

static void exercise(size_t n, std::mt19937 &rng, bool random)
{
    std::string bytes(n, 'x');
    if (random)
        for (auto &c : bytes) c = static_cast<char>(rng());
    char name[] = "/private/tmp/nar-check.XXXXXX";
    int fd = mkstemp(name);
    assert(fd >= 0);
    Session session;
    auto writer = Writer::start(fd, n);
    assert(writer);
    std::string_view rest(bytes);
    while (!rest.empty()) {
        auto part = rest.substr(0, 1 + rng() % 150000);
        writer->append(part, true);
        rest.remove_prefix(part.size());
    }
    const bool buffered = writer->buffered();
    const bool encoded = writer->finish();
    assert(encoded == (!random || !buffered));
    struct stat restored{};
    assert(!::lstat(name, &restored));
    assert(preserve(restored) == encoded);
    if (encoded) {
        assert(session.logical == n && session.blocks == (n + 65535) / 65536);
        assert(session.index == 16 + 4 * (session.blocks + 1));
    } else {
        assert(!session.logical && !session.blocks && !session.index);
    }
    assert(close(fd) == 0);
    fd = open(name, O_RDONLY);
    assert(fd >= 0);
    assert(unlink(name) == 0);
    std::string decoded(n, '\0');
    size_t pos = 0;
    while (pos < n) {
        auto got = read(fd, decoded.data() + pos, n - pos);
        assert(got > 0);
        pos += got;
    }
    assert(bytes == decoded);
    assert(close(fd) == 0);
}

// Passing an invalid source for ordinary commits also verifies that only
// an accepted result over the retention cap ever needs a second read.
static void deferred(std::string_view bytes, bool accepted, bool replay = false)
{
    Session session;
    Writer writer(-1, session, bytes.size());
    writer.deferOutput(bytes.size() * 9 / 10, replay ? 4096 : 2 << 20);
    writer.append(bytes);
    assert(writer.finish(false) == accepted);
    assert(session.written.empty());
    if (!accepted) return;

    char name[] = "/private/tmp/deferred-check.XXXXXX";
    int fd = mkstemp(name);
    assert(fd >= 0);
    int src = -1;
    if (replay) {
        char source[] = "/private/tmp/deferred-input.XXXXXX";
        src = mkstemp(source);
        assert(src >= 0 && !unlink(source));
        assert(write(src, bytes.data(), bytes.size()) == ssize_t(bytes.size()));
    }
    writer.commit(fd, src);
    if (src >= 0) assert(!close(src));
    struct stat st{};
    assert(!fstat(fd, &st) && preserve(st) && session.logical == bytes.size());
    assert(!close(fd));
    fd = open(name, O_RDONLY);
    assert(fd >= 0 && !unlink(name));
    std::string actual(bytes.size(), 0);
    assert(read(fd, actual.data(), actual.size()) == ssize_t(bytes.size()));
    assert(actual == bytes && !close(fd));
}

static void interrupted()
{
    Session session;
    // A truncated NAR must join pending encodes before freeing the buffer.
    // Reuse the same pool immediately, including after an incomplete batch.
    std::string prefix(7 * 65536, 'z');
    for (size_t i = 1; i <= 7; ++i) {
        try {
            Writer writer(-1, session, 16 * 65536);
            writer.append(std::string_view(prefix).substr(0, i * 65536), true);
            writer.finish();
            assert(false);
        } catch (const std::runtime_error & error) {
            assert(std::string_view(error.what()) == "short NAR contents");
        }
        Writer next(-1, session, prefix.size());
        next.append(prefix, true);
        assert(next.finish());
    }
}

int main()
{
    setenv("NIX_APFS_NAR", "1", 1);
    std::mt19937 rng(42);
    std::string noise(1024 * 1024, 0);
    for (auto &c : noise) c = static_cast<char>(rng());
    const auto mixed = noise.substr(0, 160000) + std::string(noise.size(), 'z');
    for (unsigned width = 1; width <= 8; ++width) {
        setenv("NIX_APFS_NAR_WIDTH", std::to_string(width).c_str(), 1);
        interrupted();
        deferred(std::string(256, 'z'), true);
        deferred(std::string(8192, 'z'), true);
        deferred(noise.substr(0, 5400) + std::string(8192, 'z'), true);
        deferred(mixed, true);
        deferred(mixed, true, true);
        deferred(noise, false);
        deferred(noise.substr(0, 256), false);
        for (size_t batch : {1, 2})
            for (int delta : {-1, 0, 1})
                for (bool random : {false, true})
                    exercise(width * batch * 65536 + delta, rng, random);
        std::printf("width=%u passed streaming and deferred checks\n", width);
    }
}
