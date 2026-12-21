// Darwin child accounting. Read before wait4 reaps the zombie.
#include <libproc.h>
#include <spawn.h>
#include <stdio.h>
#include <sys/resource.h>
#include <sys/wait.h>
#include <unistd.h>
extern char **environ;

static double seconds(struct timeval t) { return t.tv_sec + t.tv_usec * 1e-6; }

int main(int argc, char **argv) {
    pid_t pid;
    siginfo_t si;
    struct rusage_info_v4 r = {0};
    struct rusage cpu;
    int status;
    if (argc < 2 || posix_spawn(&pid, argv[1], NULL, NULL, argv+1, environ)) return 125;
    if (waitid(P_PID, pid, &si, WEXITED | WNOWAIT)) return 126;
    int failed = proc_pid_rusage(pid, RUSAGE_INFO_V4, (rusage_info_t *)&r);
    if (wait4(pid, &status, 0, &cpu) < 0 || failed || !WIFEXITED(status)) return 127;
    fprintf(stderr, "IO %llu %llu %llu %llu %.6f\n",
        r.ri_diskio_bytesread, r.ri_diskio_byteswritten, r.ri_logical_writes,
        r.ri_lifetime_max_phys_footprint, seconds(cpu.ru_utime) + seconds(cpu.ru_stime));
    return WEXITSTATUS(status);
}
