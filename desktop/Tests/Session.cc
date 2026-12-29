// Exercise the real PTY transport and worker framing without invoking sudo
// or giving the test executable any privileged entry point.
#define main installedWorker
#include "../Admin.cc"
#undef main
#include "../AdminLaunch.cc"
#include <cassert>

int main(int argc, char **argv)
{
    if (!::getuid() || !::geteuid()) return 1;
    if (argc > 1) {
        ::signal(SIGPIPE, SIG_IGN);
        auto list = targets(argc, argv, true);
        serve(list, [](const Target &target) {
            emit("P " + target.name);
            if (target.root == 1) throw NoSavings{};
            if (target.root == 3) throw AlreadyCompressed{};
            if (target.root == 4) throw AppManagementDenied{};
            if (target.root == 2 && target.contents == 999) throw RecoveryRequired("Keep stage");
        });
        return 0;
    }

    auto start = [&] {
        auto session = ac_admin_create(argv[0], true);
        // Launch this unprivileged fixture instead of the system authenticator.
        session->args.erase(session->args.begin(), session->args.begin() + 3);
        for (unsigned i = 1; i <= 5; ++i) {
            auto name = "App " + std::to_string(i) + ".app";
            assert(ac_admin_add(session, name.c_str(), 1, i, 100 + i));
        }
        assert(!ac_admin_run(session, 1, ^(const char *) {}) && session->pid == -1);
        return session;
    };
    auto session = start();
    std::string lines;
    auto log = &lines;
    auto request = [&](unsigned index) {
        lines.clear();
        return ac_admin_run(session, index, ^(const char *line) { log->append(line); });
    };
    assert(ac_admin_start(session) == 1 && session->last == 0);
    assert(!ac_admin_start(session));
    assert(request(1) == 1 && lines == "P App 1.app\nN\n");
    auto pid = session->pid;
    assert(pid > 0 && !ac_admin_add(session, "Extra.app", 1, 6, 106));
    assert(!request(1) && !request(6));
    assert(request(3) == 1 && lines == "P App 3.app\nK\n" && session->pid == pid);
    assert(!request(2));
    assert(request(4) == 1 && lines == "P App 4.app\nA\n");
    assert(!request(5));
    ac_admin_close(session);

    session = start();
    assert(ac_admin_start(session) == 1);
    ac_admin_close(session); // authorized, but all items skipped during preflight
    session = start();
    assert(ac_admin_start(session) == 1);
    assert(request(2) == 1 && lines == "P App 2.app\n");
    ac_admin_close(session); // stop with pending targets
    session = start();
    session->args[9] = "999"; // Contents identity of the second app
    assert(ac_admin_start(session) == 1);
    assert(request(2) == 1 && lines == "P App 2.app\nF Keep stage\n");
    assert(!request(3));
    ac_admin_close(session);
    int status = 0;
    assert(::waitpid(-1, &status, WNOHANG) == -1 && errno == ECHILD);
    std::puts("Session: upfront authorization, fixed list, one worker, ordered skips, denial and early close verified");
}
