#define _GNU_SOURCE
#include "account_transport.h"
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <spawn.h>
#include <stdint.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static int64_t ms(void) {
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now) != 0) return -1;
    return (int64_t)now.tv_sec * 1000 + now.tv_nsec / 1000000;
}

static int ready(int fd, short events, int64_t until) {
    struct pollfd p = {fd, events, 0};
    while (1) {
        int64_t now = ms();
        if (now < 0 || now >= until) return 0;
        int n = poll(&p, 1, (int)(until - now));
        if (n < 0 && errno == EINTR) continue;
        return n == 1 && (p.revents & events);
    }
}

void pl_account_transport_close(PlAccountTransport *transport) {
    if (transport->socket >= 0) {
        shutdown(transport->socket, SHUT_RDWR);
        close(transport->socket);
        transport->socket = -1;
    }
    pid_t pid = transport->child;
    transport->child = 0;
    if (pid <= 0) return;
    int64_t start = ms();
    while (1) {
        pid_t result = waitpid(pid, NULL, WNOHANG);
        if (result == pid || (result < 0 && errno != EINTR)) return;
        int64_t now = ms();
        if (start < 0 || now < 0 || now >= start + 500) break;
        struct timespec pause = {0, 1000000};
        nanosleep(&pause, NULL);
    }
    kill(pid, SIGKILL);
    while (waitpid(pid, NULL, 0) < 0 && errno == EINTR) {}
}

int pl_account_transport_open(PlAccountTransport *transport, const char *python, const char *bootstrap) {
    *transport = (PlAccountTransport){.socket = -1};
    if (!python || !bootstrap || python[0] != '/' || bootstrap[0] != '/') return 0;
    int pair[2];
    if (socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, pair)) return 0;
    for (int i = 0; i < 2; ++i) {
        if (pair[i] >= 3) continue;
        int fd = fcntl(pair[i], F_DUPFD_CLOEXEC, 3);
        if (fd < 0) goto fail;
        close(pair[i]);
        pair[i] = fd;
    }
    if (fcntl(pair[0], F_SETFL, O_NONBLOCK) != 0) goto fail;
    posix_spawn_file_actions_t actions;
    if (posix_spawn_file_actions_init(&actions) != 0) goto fail;
    char *const argv[] = {(char *)python, "-I", "-B", (char *)bootstrap, NULL};
    char *const env[] = {"LANG=C.UTF-8", NULL};
    pid_t child;
    int err = posix_spawn_file_actions_adddup2(&actions, pair[1], STDIN_FILENO)
        || posix_spawn_file_actions_addopen(&actions, STDOUT_FILENO, "/dev/null", O_WRONLY, 0)
        || posix_spawn_file_actions_addopen(&actions, STDERR_FILENO, "/dev/null", O_WRONLY, 0)
        || posix_spawn_file_actions_addclosefrom_np(&actions, 3)
        || posix_spawn(&child, python, &actions, NULL, argv, env);
    posix_spawn_file_actions_destroy(&actions);
    if (err) goto fail;
    close(pair[1]);
    *transport = (PlAccountTransport){.socket = pair[0], .child = child};
    return 1;
fail:
    close(pair[0]);
    close(pair[1]);
    return 0;
}

int pl_account_transport_call(PlAccountTransport *transport, const char *request,
                              char *response, size_t capacity) {
    if (!response || !capacity) return 0;
    response[0] = 0;
    if (transport->socket < 0 || !request) return 0;
    size_t len = strnlen(request, PL_ACCOUNT_FRAME);
    if (!len || len >= PL_ACCOUNT_FRAME || memchr(request, '\n', len)) return 0;
    int fd = transport->socket;
    int64_t start = ms();
    if (start < 0) goto fail;
    int64_t until = start + 6000;
    for (size_t i = 0; i <= len;) {
        if (!ready(fd, POLLOUT, until)) goto fail;
        ssize_t n = send(fd, i < len ? request + i : "\n", i < len ? len - i : 1, MSG_NOSIGNAL);
        if (n < 0 && (errno == EINTR || errno == EAGAIN)) continue;
        if (n <= 0) goto fail;
        i += (size_t)n;
    }
    if (capacity > PL_ACCOUNT_FRAME) capacity = PL_ACCOUNT_FRAME;
    for (size_t used = 0; used < capacity;) {
        if (!ready(fd, POLLIN, until)) goto fail;
        ssize_t n = recv(fd, response + used, capacity - used, 0);
        if (n < 0 && (errno == EINTR || errno == EAGAIN)) continue;
        if (n <= 0 || memchr(response + used, 0, (size_t)n)) goto fail;
        char *line = memchr(response + used, '\n', (size_t)n);
        used += (size_t)n;
        if (line) {
            if (line != response + used - 1 || line == response) goto fail;
            *line = 0;
            return 1;
        }
    }
fail:
    response[0] = 0;
    pl_account_transport_close(transport);
    return 0;
}
