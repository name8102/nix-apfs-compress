// Sample only the private daemon PID and its descendants until stdin EOF.
#include <libproc.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/resource.h>
#include <unistd.h>

static unsigned long long footprint(pid_t pid)
{
    struct rusage_info_v4 info = {0};
    if (proc_pid_rusage(pid, RUSAGE_INFO_V4, (rusage_info_t *) &info) < 0) return 0;
    return info.ri_phys_footprint;
}

int main(int argc, char **argv)
{
    if (argc != 2) return 2;
    pid_t parent = atoi(argv[1]);
    if (parent <= 1 || !footprint(parent)) return 3;
    struct pollfd control = {STDIN_FILENO, POLLIN, 0};
    unsigned long long peak = 0;
    unsigned workers = 0, samples = 0;
    puts("ready");
    fflush(stdout);
    do {
        // Include intermediate processes, e.g. a daemon run via a wrapper.
        pid_t tree[1024] = {parent};
        int length = 1;
        unsigned long long bytes = 0;
        unsigned active = 0;
        for (int i = 0; i < length; ++i) {
            unsigned long long current = footprint(tree[i]);
            if (!current) continue;
            bytes += current;
            if (i) ++active;
            int room = 1024 - length;
            int count = proc_listchildpids(tree[i], tree + length, room * sizeof(pid_t));
            if (count >= room) return 4;
            if (count > 0) length += count;
        }
        if (bytes > peak) peak = bytes;
        if (active > workers) workers = active;
        ++samples;
    } while (poll(&control, 1, 5) == 0);
    printf("%llu %u %u\n", peak, workers, samples);
    return 0;
}
