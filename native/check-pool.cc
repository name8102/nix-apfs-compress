// Run under TSan and ASan/UBSan on Darwin. No daemon or store access.
#include "nix35-pool.hh"
#include <array>
#include <cassert>
#include <cstdio>
#include <stdexcept>

namespace {
struct Batch {
    size_t sequence;
    size_t width;
    std::array<size_t, 8> result{};

    static void encode(void *context, size_t i) noexcept
    {
        auto &batch = *static_cast<Batch *>(context);
        assert(i < batch.width);
        if ((i + batch.sequence) % 19 == 0) std::this_thread::yield();
        assert(batch.result[i] == 0);
        batch.result[i] = batch.sequence * 10 + i + 1;
    }
};

void hammer(size_t seed)
{
    for (size_t lifetime = 0; lifetime < 12; lifetime++) {
        nix::apfsNar::BatchPool pool;
        for (size_t i = 0; i < 1000; ++i) {
            Batch work{seed + i, 1 + ((i * 3 + lifetime) % 8)};
            if (i % 2)
                for (size_t n = 1; n < work.width; ++n)
                    pool.submit(n, &work, Batch::encode);
            pool.apply(work.width, &work, Batch::encode);
            for (size_t j = 0; j < 8; ++j)
                assert(work.result[j] == (j < work.width ? work.sequence * 10 + j + 1 : 0));
        }
    }
}
}

int main()
{
    std::array<std::thread, 4> clients;
    for (size_t i = 0; i < clients.size(); ++i)
        clients[i] = std::thread(hammer, i * 10000);
    for (auto &client : clients) client.join();
    std::puts("48000 batches, 216000 block results verified");
}
