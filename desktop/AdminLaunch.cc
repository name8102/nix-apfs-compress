#include "Engine.h"
#include <cerrno>
#include <cstdio>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <string>
#include <sys/socket.h>
#include <sys/wait.h>
#include <unistd.h>
#include <util.h>
#include <vector>

// One immutable argv per confirmation. After PAM succeeds the only commands
// are increasing indices into this list, never new paths or file plans.
struct ACAdminSession {
    std::vector<std::string> args;
    pid_t pid = -1;
    int terminal = -1;
    FILE *stream = nullptr;
    unsigned count = 0, last = 0;
    bool started = false, ready = false;

    ~ACAdminSession()
    {
        if (stream) {
            ::shutdown(::fileno(stream), SHUT_WR);
            ::fclose(stream);
        }
        if (pid > 0) while (::waitpid(pid, nullptr, 0) < 0 && errno == EINTR) {}
        if (terminal >= 0) ::close(terminal);
    }

    int start()
    {
        std::vector<const char *> argv;
        for (auto &arg : args) argv.push_back(arg.c_str());
        argv.push_back(nullptr);
        const char *env[] = {"PATH=/usr/bin:/bin:/usr/sbin:/sbin", "TERM=dumb", "LC_ALL=C", nullptr};
        int sockets[2], yes = 1;
        if (::socketpair(AF_UNIX, SOCK_STREAM, 0, sockets)) return -1;
        if (sockets[0] <= STDERR_FILENO || sockets[1] <= STDERR_FILENO
            || ::setsockopt(sockets[0], SOL_SOCKET, SO_NOSIGPIPE, &yes, sizeof(yes))
            || ::fcntl(sockets[0], F_SETFD, FD_CLOEXEC)) {
            ::close(sockets[0]); ::close(sockets[1]); return -1;
        }
        pid = ::forkpty(&terminal, nullptr, nullptr, nullptr);
        if (!pid) {
            ::close(sockets[0]);
            if (::dup2(sockets[1], STDIN_FILENO) < 0 || ::dup2(sockets[1], STDOUT_FILENO) < 0) ::_exit(126);
            ::close(sockets[1]);
            ::execve(argv[0], const_cast<char **>(argv.data()), const_cast<char **>(env));
            ::_exit(127);
        }
        ::close(sockets[1]);
        if (pid < 0) { ::close(sockets[0]); return -1; }

        // The private terminal is for sudo/PAM only. Never read or write it.
        // A tty prompt, timeout or cancellation cannot initiate an exchange:
        // the worker has to send Ready and receive an index before doing work.
        pollfd fds[] = {{sockets[0], POLLIN, 0}, {terminal, POLLIN, 0}};
        int rc;
        do { rc = ::poll(fds, 2, 90000); } while (rc < 0 && errno == EINTR);
        if (rc <= 0 || !(fds[0].revents & POLLIN)) {
            ::close(sockets[0]);
            ::kill(pid, SIGKILL);
            return rc == 0 ? -2 : -1;
        }
        stream = ::fdopen(sockets[0], "r");
        if (!stream) { ::close(sockets[0]); return -1; }
        char line[8];
        return ::fgets(line, sizeof(line), stream) && std::string_view(line) == "R\n" ? 1 : -1;
    }
};

ACAdminSession *ac_admin_create(const char *tool, bool batch)
{
    return new ACAdminSession{{"/usr/bin/sudo", "-k", "--", tool, batch ? "batch" : "single"}};
}

void ac_admin_close(ACAdminSession *session) { delete session; }

bool ac_admin_add(ACAdminSession *session, const char *name, int32_t device, uint64_t root, uint64_t contents)
{
    if (session->started || session->count >= 512) return false;
    auto &args = session->args;
    args.insert(args.end(), {name, std::to_string(device), std::to_string(root), std::to_string(contents)});
    ++session->count;
    return true;
}

int ac_admin_start(ACAdminSession *session)
{
    if (session->started || !session->count) return 0;
    session->started = true;
    int rc = session->start();
    session->ready = rc == 1;
    return rc;
}

int ac_admin_run(ACAdminSession *session, unsigned index, void (^event)(const char *line))
{
    if (!session->ready || index <= session->last || index > session->count) return 0;
    session->last = index;
    auto stream = session->stream;
    auto command = std::to_string(index) + "\n";
    auto done = "D " + command;
    if (::send(::fileno(stream), command.data(), command.size(), 0) != ssize_t(command.size())) return 0;
    char line[8192];
    while (::fgets(line, sizeof(line), stream)) {
        if (line[0] == 'D') return done == line;
        event(line);
    }
    return 0;
}
