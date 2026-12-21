#pragma once
#include <condition_variable>
#include <mutex>
#include <system_error>
#include <thread>
#include <vector>

namespace nix::apfsNar {

// Each importing connection runs in a forked Darwin worker where libdispatch
// cannot safely be used. Start helpers only inside this operation; never keep
// a process-global thread pool, and never submit work across a fork.
class BatchPool
{
    using Encode = void (*)(void *, size_t) noexcept;
    std::mutex mutex;
    std::condition_variable ready, done;
    bool stopping = false;
    void * target = nullptr;
    Encode encode = nullptr;
    size_t next = 0, end = 0, pending = 0;
    std::vector<std::thread> workers;

    void serve()
    {
        std::unique_lock lock(mutex);
        for (;;) {
            ready.wait(lock, [&] { return stopping || next < end; });
            if (stopping) return;
            auto i = next++;
            auto fn = encode;
            auto p = target;
            lock.unlock();
            fn(p, i);
            lock.lock();
            if (!--pending) done.notify_one();
        }
    }

public:
    ~BatchPool()
    {
        {
            std::lock_guard lock(mutex);
            stopping = true;
        }
        ready.notify_all();
        for (auto & worker : workers) worker.join();
    }

    void apply(size_t count, void * context, Encode fn)
    {
        // The importing thread always encodes block 0. Under thread pressure
        // the same representation is produced by fewer workers or inline.
        while (workers.size() + 1 < count) {
            try {
                workers.emplace_back([this] { serve(); });
            } catch (const std::system_error &) {
                break;
            }
        }
        if (workers.empty()) {
            for (size_t i = 0; i < count; ++i) fn(context, i);
            return;
        }
        {
            std::lock_guard lock(mutex);
            target = context;
            encode = fn;
            next = 1;
            end = count;
            pending = count - 1;
        }
        ready.notify_all();
        fn(context, 0);
        std::unique_lock lock(mutex);
        done.wait(lock, [&] { return pending == 0; });
        target = nullptr;
        encode = nullptr;
    }
};
}
