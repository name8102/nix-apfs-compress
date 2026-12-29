#include "Engine.h"
#include <cerrno>
#include <cstdio>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <string>
#include <sys/wait.h>
#include <unistd.h>
#include <util.h>

// sudo's PAM stack owns authentication. The terminal has no input source;
// never read it, write to it, or present a password fallback in the GUI.
// Only the worker's separate stdout pipe carries progress and receipts.
int ac_authorize(const char *tool, const char *name, int32_t device, uint64_t root, uint64_t contents,
                 void (^event)(const char *line))
{
    auto d = std::to_string(device), a = std::to_string(root), b = std::to_string(contents);
    const char *args[] = {"/usr/bin/sudo", "-k", "--", tool, name, d.c_str(), a.c_str(), b.c_str(), nullptr};
    const char *env[] = {"PATH=/usr/bin:/bin:/usr/sbin:/sbin", "TERM=dumb", "LC_ALL=C", nullptr};
    int data[2], terminal = -1;
    if (::pipe(data)) return -1;
    auto child = ::forkpty(&terminal, nullptr, nullptr, nullptr);
    if (child == 0) {
        ::close(data[0]);
        if (::dup2(data[1], STDOUT_FILENO) < 0) ::_exit(126);
        ::close(data[1]);
        ::execve(args[0], const_cast<char **>(args), const_cast<char **>(env));
        ::_exit(127);
    }
    ::close(data[1]);
    if (child < 0) { ::close(data[0]); return -1; }

    // A tty prompt means PAM did not complete the biometric check. Hang up
    // rather than waiting on a password prompt that no one can answer.
    pollfd fds[] = {{data[0], POLLIN, 0}, {terminal, POLLIN, 0}};
    int rc;
    do { rc = ::poll(fds, 2, 90000); } while (rc < 0 && errno == EINTR);
    if (rc <= 0 || !(fds[0].revents & POLLIN)) {
        // PAM can keep waiting inside the system sheet after SIGHUP/SIGTERM.
        // No worker output yet: close its only result channel before reaping
        // sudo. A racing worker must successfully emit progress before work.
        ::close(data[0]);
        ::close(terminal);
        ::kill(child, SIGKILL);
        while (::waitpid(child, nullptr, 0) < 0 && errno == EINTR) {}
        return rc == 0 ? -2 : -1;
    }
    FILE *stream = ::fdopen(data[0], "r");
    if (stream) {
        char line[8192];
        while (::fgets(line, sizeof(line), stream)) event(line);
        ::fclose(stream);
    } else ::close(data[0]);
    int status = 0;
    pid_t waited;
    do { waited = ::waitpid(child, &status, 0); } while (waited < 0 && errno == EINTR);
    ::close(terminal);
    return waited == child && WIFEXITED(status) && WEXITSTATUS(status) == 0;
}
