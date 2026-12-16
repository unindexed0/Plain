/* Private implementation of the opt-in typed, local socket surface. Included after ByteBuffer. */
#if defined(__linux__)
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

enum { SK_LISTEN = 1, SK_STREAM = 2, SK_UDP = 3 };
typedef struct { int64_t id; int fd, kind, peer; } LoopSocket;
static LoopSocket loop_slots[64];
static int64_t loop_next = 1;
static pthread_mutex_t loop_mu = PTHREAD_MUTEX_INITIALIZER;

static _Noreturn void socket_failure(const char *message) {
    pl_fail_kind("socket", "%s", message);
}
static int64_t socket_clock(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) return -1;
    return (int64_t)t.tv_sec * 1000000000LL + t.tv_nsec;
}
static int64_t socket_deadline(int64_t ms) {
    if (ms < 1 || ms > 10000) socket_failure("Socket timeout must be 1 to 10000 milliseconds.");
    int64_t n = socket_clock();
    if (n < 0) socket_failure("The socket clock is unavailable.");
    return n + ms * 1000000;
}
static int socket_ready(int fd, short events, int64_t end) {
    for (;;) {
        int64_t now = socket_clock();
        if (now < 0) return -1;
        if (now >= end) return 0;
        struct pollfd p = { fd, events, 0 };
        int status = poll(&p, 1, (int)((end - now + 999999) / 1000000));
        if (status < 0 && errno == EINTR) continue;
        if (status == 0) continue;
        if (status < 0 || (p.revents & POLLNVAL)) return -1;
        int64_t after = socket_clock();
        return after < 0 ? -1 : after >= end ? 0 : 1;
    }
}
static struct sockaddr_in socket_address(int64_t port, int zero) {
    if (port < (zero ? 0 : 1) || port > 65535) socket_failure("Invalid loopback socket port.");
    struct sockaddr_in address = {0};
    address.sin_family = AF_INET;
    address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    address.sin_port = htons((uint16_t)port);
    return address;
}
static int64_t socket_keep(int fd, int kind) {
    pthread_mutex_lock(&loop_mu);
    for (size_t i = 0; i < 64; i++) if (!loop_slots[i].id && loop_next < INT64_MAX) {
        int64_t id = loop_next++;
        loop_slots[i] = (LoopSocket){id, fd, kind, 0};
        pthread_mutex_unlock(&loop_mu);
        return id;
    }
    pthread_mutex_unlock(&loop_mu);
    close(fd);
    socket_failure("Close a loopback socket before opening another.");
}
static LoopSocket socket_lease(int64_t id, int allowed) {
    LoopSocket copy = {0, -1, 0, 0};
    pthread_mutex_lock(&loop_mu);
    for (size_t i = 0; i < 64; i++) if (id && loop_slots[i].id == id) {
        if (!allowed || loop_slots[i].kind == allowed) {
            copy = loop_slots[i];
            copy.fd = fcntl(copy.fd, F_DUPFD_CLOEXEC, 3);
        }
        break;
    }
    pthread_mutex_unlock(&loop_mu);
    if (copy.fd < 0) socket_failure("Socket handle is closed, invalid or of the wrong kind.");
    return copy;
}
static int64_t socket_bind_local(int64_t port, int kind) {
    struct sockaddr_in addr = socket_address(port, 1);
    int fd = socket(AF_INET, (kind == SK_UDP ? SOCK_DGRAM : SOCK_STREAM) | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    if (fd < 0) socket_failure("Cannot open loopback socket.");
    if (kind == SK_LISTEN) {
        int yes = 1;
        if (setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &yes, sizeof yes)) {
            close(fd);
            socket_failure("Cannot configure loopback socket.");
        }
    }
    if (bind(fd, (struct sockaddr *)&addr, sizeof addr) || (kind == SK_LISTEN && listen(fd, 16))) {
        close(fd);
        socket_failure("Cannot bind loopback socket.");
    }
    return socket_keep(fd, kind);
}
int64_t pl_sock_listen(int64_t p) { return socket_bind_local(p, SK_LISTEN); }
int64_t pl_sock_udp(int64_t p) { return socket_bind_local(p, SK_UDP); }

int64_t pl_sock_connect(int64_t port, int64_t ms) {
    struct sockaddr_in addr = socket_address(port, 0);
    int64_t end = socket_deadline(ms);
    int fd = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    if (fd < 0) socket_failure("Cannot open loopback socket.");
    int state = 1;
    if (connect(fd, (struct sockaddr *)&addr, sizeof addr)) {
        if (errno != EINPROGRESS && errno != EINTR) state = -1;
        else if ((state = socket_ready(fd, POLLOUT, end)) > 0) {
            int error;
            socklen_t len = sizeof error;
            if (getsockopt(fd, SOL_SOCKET, SO_ERROR, &error, &len) || error) state = -1;
        }
    }
    if (state < 1) {
        close(fd);
        socket_failure(state == 0 ? "Loopback socket timed out." : "Cannot connect loopback socket.");
    }
    return socket_keep(fd, SK_STREAM);
}
int64_t pl_sock_accept(int64_t id, int64_t ms) {
    int64_t end = socket_deadline(ms);
    LoopSocket in = socket_lease(id, SK_LISTEN);
    int state, fd = -1;
    while ((state = socket_ready(in.fd, POLLIN, end)) > 0) {
        fd = accept4(in.fd, NULL, NULL, SOCK_NONBLOCK | SOCK_CLOEXEC);
        if (fd >= 0) break;
        if (errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR) { state = -1; break; }
    }
    close(in.fd);
    if (fd < 0) socket_failure(state == 0 ? "Loopback socket timed out." : "Cannot accept loopback connection.");
    return socket_keep(fd, SK_STREAM);
}
int64_t pl_sock_port(int64_t id) {
    LoopSocket in = socket_lease(id, 0);
    struct sockaddr_in addr;
    socklen_t len = sizeof addr;
    int rc = getsockname(in.fd, (struct sockaddr *)&addr, &len);
    close(in.fd);
    if (rc) socket_failure("Cannot read loopback socket port.");
    return ntohs(addr.sin_port);
}
int64_t pl_sock_peer(int64_t id) {
    LoopSocket in = socket_lease(id, SK_UDP);
    close(in.fd);
    if (!in.peer) socket_failure("No successful UDP receive on this socket.");
    return in.peer;
}
int64_t pl_sock_close(int64_t id) {
    int fd = -1;
    pthread_mutex_lock(&loop_mu);
    for (size_t i = 0; i < 64; i++) if (id && loop_slots[i].id == id) {
        fd = loop_slots[i].fd;
        loop_slots[i].id = 0;
        break;
    }
    pthread_mutex_unlock(&loop_mu);
    if (fd < 0) socket_failure("Socket handle is closed, invalid or of the wrong kind.");
    close(fd);
    return 1;
}

static int64_t socket_write(int64_t id, const ByteBuffer *data, int64_t ms, const struct sockaddr_in *to) {
    if (!data || (to && data->len > 65507)) socket_failure("Invalid loopback send buffer size.");
    int64_t deadline = socket_deadline(ms);
    LoopSocket out = socket_lease(id, to ? SK_UDP : SK_STREAM);
    int64_t sent = 0;
    int state = 1;
    while (to || sent < data->len) {
        if ((state = socket_ready(out.fd, POLLOUT, deadline)) <= 0) break;
        size_t left = (size_t)(data->len - sent);
        ssize_t n = to ? sendto(out.fd, data->data, left, MSG_NOSIGNAL, (const struct sockaddr *)to, sizeof *to)
                       : send(out.fd, data->data + sent, left, MSG_NOSIGNAL);
        if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR)) continue;
        if (n < 0 || (to ? (size_t)n != left : !n)) { state = -1; break; }
        sent += n;
        if (to) break;
    }
    close(out.fd);
    if (state < 1) socket_failure(state == 0 ? "Loopback socket timed out." : "Loopback socket send failed.");
    return sent;
}
int64_t pl_sock_send(int64_t h, const ByteBuffer *d, int64_t ms) { return socket_write(h, d, ms, NULL); }
int64_t pl_sock_datagram(int64_t h, int64_t port, const ByteBuffer *d, int64_t ms) {
    struct sockaddr_in addr = socket_address(port, 0);
    return socket_write(h, d, ms, &addr);
}

ByteBuffer *pl_sock_receive(int64_t id, int64_t size, int64_t ms) {
    if (size < 0 || size > 1048576) socket_failure("Socket receive size must be 0 to 1048576 bytes.");
    int64_t end = socket_deadline(ms);
    LoopSocket in = socket_lease(id, 0);
    if (in.kind == SK_LISTEN) {
        close(in.fd);
        socket_failure("Socket handle is closed, invalid or of the wrong kind.");
    }
    ByteBuffer *out = buffer_allocate(size);
    int state = 1, peer = 0;
    int64_t used = 0;
    while (in.kind == SK_UDP || used < size) {
        if ((state = socket_ready(in.fd, POLLIN, end)) <= 0) break;
        ssize_t n;
        if (in.kind == SK_UDP) {
            struct sockaddr_in addr = {0};
            socklen_t len = sizeof addr;
            n = recvfrom(in.fd, out->data, (size_t)size, MSG_TRUNC, (struct sockaddr *)&addr, &len);
            if (n >= 0 && n <= size) peer = ntohs(addr.sin_port);
        } else n = recv(in.fd, out->data + used, (size_t)(size - used), 0);
        if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR)) continue;
        if (n > size) { state = -2; break; }
        if (n < 0 || (!n && in.kind == SK_STREAM)) { state = -1; break; }
        used += n;
        if (in.kind == SK_UDP) break;
    }
    close(in.fd);
    if (state < 1) socket_failure(state == 0 ? "Loopback socket timed out." :
                                  state == -2 ? "UDP datagram exceeds the receive buffer." : "Loopback socket receive failed or ended early.");
    if (peer) {
        pthread_mutex_lock(&loop_mu);
        for (size_t i = 0; i < 64; i++) if (loop_slots[i].id == id) { loop_slots[i].peer = peer; break; }
        pthread_mutex_unlock(&loop_mu);
    }
    out->len = used;
    return out;
}
#endif
