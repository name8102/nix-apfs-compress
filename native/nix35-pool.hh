#pragma once
#include <chrono>
#include <cstdint>
#include <condition_variable>
#include <mutex>
#include <system_error>
#include <thread>
#include <vector>

namespace nix::apfsNar {

class WallTimer
{
    using Clock = std::chrono::steady_clock;
    uint64_t * total;
    Clock::time_point start;
public:
    explicit WallTimer(uint64_t * dst) : total(dst)
    {
        if (total) start = Clock::now();
    }
    ~WallTimer()
    {
        if (total) *total += std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now() - start).count();
    }
};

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

    // Single producer. Extend a batch without waiting for the next input
    // chunk. Only slots below count may be touched by helper threads.
    void submit(size_t count, void * context, Encode fn)
    {
        while (workers.size() < count) {
            try {
                workers.emplace_back([this] { serve(); });
            } catch (const std::system_error &) {
                break;
            }
        }
        size_t added;
        {
            std::lock_guard lock(mutex);
            added = count - end;
            target = context;
            encode = fn;
            end = count;
            pending += added;
        }
        if (added == 1) ready.notify_one();
        else if (added) ready.notify_all();
    }

    void wait()
    {
        std::unique_lock lock(mutex);
        // Help with unclaimed slots, including when thread creation failed.
        while (next < end) {
            auto i = next++;
            lock.unlock();
            encode(target, i);
            lock.lock();
            --pending;
        }
        done.wait(lock, [&] { return pending == 0; });
        next = end = 0;
        target = nullptr;
        encode = nullptr;
    }

    void apply(size_t count, void * context, Encode fn, uint64_t * joinNs = nullptr)
    {
        submit(count - 1, context, fn);
        fn(context, count - 1);
        WallTimer timer(joinNs);
        wait();
    }
};
}
