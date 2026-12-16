/* Scoped RESP2, one monotonic budget per operation, including optional AUTH. */
#define _POSIX_C_SOURCE 200809L
#include "plain_rt.h"
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#ifdef __linux__
#include <arpa/inet.h>
#include <errno.h>
#include <poll.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>
#define MAX_BULK (1U << 20)
enum Err { GOOD, TIMEOUT, UNAVAILABLE, REPLY, REJECTED, ENDPOINT, LIMIT, TEXT };
static const char *const messages[] = {
    "", "Redis request timed out.", "Redis is unavailable.", "Invalid Redis reply.",
    "Redis rejected the request.", "Invalid Redis endpoint.",
    "Invalid Redis TTL or timeout.", "Invalid Redis text."
};
typedef struct { int fd; int64_t deadline; } Link;
static int64_t now_ns(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t) != 0) return -1;
    return (int64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}
static enum Err ready(Link c, short events) {
    for (;;) {
        int64_t now = now_ns();
        if (now < 0) return UNAVAILABLE;
        int64_t remain = c.deadline - now;
        if (remain <= 0) return TIMEOUT;
        struct pollfd p = {c.fd, events, 0};
        int rc = poll(&p, 1, (int)((remain + 999999) / 1000000));
        if (rc > 0) return GOOD;
        if (rc == 0) return TIMEOUT;
        if (errno != EINTR) return UNAVAILABLE;
    }
}
static enum Err transfer(Link c, void *buffer, size_t len, int writing) {
    unsigned char *buf = buffer;
    while (len) {
        enum Err e = ready(c, writing ? POLLOUT : POLLIN);
        if (e) return e;
        ssize_t n = writing ? send(c.fd, buf, len, MSG_NOSIGNAL) : recv(c.fd, buf, len, 0);
        if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR)) continue;
        if (n < 0) return UNAVAILABLE;
        if (!n) return REPLY;
        buf += n;
        len -= (size_t)n;
    }
    return GOOD;
}
static enum Err write_bytes(Link c, const char *s, size_t len) {
    return transfer(c, (void *)s, len, 1);
}
static enum Err send_args(Link c, const char *const *args, size_t n) {
    char header[32];
    int len = snprintf(header, sizeof header, "*%zu\r\n", n);
    enum Err e = write_bytes(c, header, (size_t)len);
    for (size_t i = 0; i < n && !e; i++) {
        size_t bytes = strlen(args[i]);
        len = snprintf(header, sizeof header, "$%zu\r\n", bytes);
        if (!(e = write_bytes(c, header, (size_t)len)) &&
            !(e = write_bytes(c, args[i], bytes))) e = write_bytes(c, "\r\n", 2);
    }
    return e;
}
static enum Err line(Link c, char result[129]) {
    for (size_t i = 0; i < 128; i++) {
        enum Err e = transfer(c, result + i, 1, 0);
        if (e) return e;
        if (!result[i]) return REPLY;
        if (i && result[i] == '\n' && result[i-1] == '\r') {
            result[i-1] = 0;
            return result[0] == '-' ? REJECTED : GOOD;
        }
    }
    return result[0] == '-' ? REJECTED : REPLY;
}
static int ascii_num(const char *s, size_t max_digits, uint32_t *out) {
    uint32_t n = 0;
    size_t count = 0;
    for (; *s; s++) {
        if (*s < '0' || *s > '9' || ++count > max_digits) return 0;
        n = n * 10 + (uint32_t)(*s - '0');
    }
    *out = n;
    return count != 0;
}
static enum Err open_link(Link *c, const char *endpoint, int64_t timeout) {
    struct sockaddr_un un = {0};
    struct sockaddr_in ip = {0};
    const struct sockaddr *address;
    socklen_t size;
    int family;
    if (endpoint[0] == '/' && strlen(endpoint) < sizeof un.sun_path) {
        family = un.sun_family = AF_UNIX;
        strcpy(un.sun_path, endpoint);
        address = (const struct sockaddr *)&un;
        size = sizeof un;
    } else if (!strncmp(endpoint, "127.0.0.1:", 10)) {
        uint32_t port;
        if (!ascii_num(endpoint + 10, 5, &port) || !port || port > 65535) return ENDPOINT;
        family = ip.sin_family = AF_INET;
        ip.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
        ip.sin_port = htons((uint16_t)port);
        address = (const struct sockaddr *)&ip;
        size = sizeof ip;
    } else return ENDPOINT;
    int64_t now = now_ns();
    if (now < 0) return UNAVAILABLE;
    c->deadline = now + timeout * 1000000;
    c->fd = socket(family, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    if (c->fd < 0) return UNAVAILABLE;
    if (connect(c->fd, address, size) == 0) return GOOD;
    if (errno != EINPROGRESS && errno != EINTR) return UNAVAILABLE;
    enum Err e = ready(*c, POLLOUT);
    if (e) return e;
    int error;
    size = sizeof error;
    return getsockopt(c->fd, SOL_SOCKET, SO_ERROR, &error, &size) || error ? UNAVAILABLE : GOOD;
}
static int utf8(const unsigned char *p, size_t n) {
    while (n) {
        unsigned a = *p++;
        n--;
        if (a && a < 128) continue;
        unsigned rest, lo = 128, hi = 191;
        if (a >= 194 && a <= 223) rest = 1;
        else if (a >= 224 && a <= 239) { rest = 2; if (a == 224) lo = 160; if (a == 237) hi = 159; }
        else if (a >= 240 && a <= 244) { rest = 3; if (a == 240) lo = 144; if (a == 244) hi = 143; }
        else return 0;
        if (n < rest || *p < lo || *p > hi) return 0;
        n -= rest;
        p++;
        for (unsigned i = 1; i < rest; i++, p++) if (*p < 128 || *p > 191) return 0;
    }
    return 1;
}
static char *perform(int op, const char *endpoint, const char *key, const char *value,
                     int64_t ttl, int64_t timeout, const char *password, int soft) {
    enum Err e = GOOD;
    if (timeout < 1 || timeout > 60000 || (op == 1 && (ttl < 1 || ttl > 2147483647))) e = LIMIT;
    if (!e && (strlen(key) > MAX_BULK || strlen(value) > MAX_BULK || strlen(password) > MAX_BULK)) e = TEXT;
    Link c = {-1, 0};
    char head[129], *text = NULL;
    if (!e) e = open_link(&c, endpoint, timeout);
    if (!e && *password) {
        const char *auth[] = {"AUTH", password};
        if (!(e = send_args(c, auth, 2)) && !(e = line(c, head)) && strcmp(head, "+OK")) e = REPLY;
    }
    if (!e) {
        char ttl_text[16];
        snprintf(ttl_text, sizeof ttl_text, "%lld", (long long)ttl);
        const char *args[] = {op == 1 ? "SET" : op == 2 ? "DEL" : "GET", key, value, "PX", ttl_text};
        if (!(e = send_args(c, args, op == 1 ? 5 : 2)) && !(e = line(c, head))) {
            if (op == 1) { if (strcmp(head, "+OK")) e = REPLY; }
            else if (op == 2) { if (strcmp(head, ":0") && strcmp(head, ":1")) e = REPLY; }
            else if (strcmp(head, "$-1")) {
                uint32_t size;
                if (head[0] != '$' || !ascii_num(head + 1, 7, &size) || size > MAX_BULK) e = REPLY;
                else {
                    text = malloc((size_t)size + 1);
                    if (!text) e = UNAVAILABLE;
                    else {
                        char end[2];
                        if (!(e = transfer(c, text, size, 0)) && !(e = transfer(c, end, 2, 0))
                                && (memcmp(end, "\r\n", 2) || !utf8((unsigned char *)text, size))) e = REPLY;
                        text[size] = 0;
                    }
                }
            }
        }
    }
    if (c.fd >= 0) close(c.fd);
    if (e) {
        free(text);
        if (soft) return NULL;
        pl_fail_kind("redis", "%s", messages[e]);
    }
    char *out = text ? pl_strdup(text) : NULL;
    free(text);
    return out;
}
#else
static char *perform(int op, const char *endpoint, const char *key, const char *value,
                     int64_t ttl, int64_t timeout, const char *password, int soft) {
    (void)op; (void)endpoint; (void)key; (void)value; (void)ttl; (void)timeout; (void)password;
    if (soft) return NULL;
    pl_fail_kind("redis", "Redis is supported on Linux only.");
}
#endif
char *pl_redis_get(const char *endpoint, const char *key, int64_t timeout, const char *password) {
    return perform(0, endpoint, key, "", 0, timeout, password, 0);
}
int64_t pl_redis_set(const char *endpoint, const char *key, const char *value, int64_t ttl,
                    int64_t timeout, const char *password) {
    perform(1, endpoint, key, value, ttl, timeout, password, 0);
    return 0;
}
int64_t pl_redis_delete(const char *endpoint, const char *key, int64_t timeout, const char *password) {
    perform(2, endpoint, key, "", 0, timeout, password, 0);
    return 0;
}

/* Cache adapter: same scoped RESP client, fail open to its authoritative database. */
char *pl_redis_workspace(int op,const char *endpoint,const char *key,const char *value,const char *password) {
    return perform(op,endpoint,key,value,30000,25,password,1);
}
