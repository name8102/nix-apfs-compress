#pragma once
#include <atomic>
#include <exception>
#include "nix35-pool.hh"

namespace appcopy {
// The last slot of BatchPool.apply runs on the caller. Keep Swift callbacks
// and the worker protocol on that thread, even if creating a helper fails.
template<class F>
void workers(size_t count, F run)
{
    if (!count) return;
    struct Group {
        F &run;
        std::atomic<bool> stopped{false};
        std::exception_ptr failure;
        size_t count;
    } group{run, false, {}, count};
    nix::apfsNar::BatchPool pool;
    pool.apply(count, &group, [](void *context, size_t i) noexcept {
        auto &g = *static_cast<Group *>(context);
        try {
            g.run(g.count - 1 - i, g.stopped);
        } catch (...) {
            if (!g.stopped.exchange(true)) g.failure = std::current_exception();
        }
    });
    if (group.failure) std::rethrow_exception(group.failure);
}
}
