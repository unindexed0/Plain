/* Linux file exporter: a fixed OTLP/JSON envelope, never arbitrary app values. */
#if defined(__linux__)
#include <fcntl.h>
#include <sys/file.h>
#include <sys/stat.h>

static pthread_once_t trace_once = PTHREAD_ONCE_INIT;
static pthread_mutex_t trace_mu = PTHREAD_MUTEX_INITIALIZER;
static int trace_fd = -1;
static _Thread_local char trace_current[56];

static void trace_open(void) {
    const char *path = getenv("PLAIN_TRACE_FILE");
    if (!path || !*path) return;
    int fd = open(path, O_WRONLY | O_APPEND | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK);
    if (fd < 0) return;
    struct stat st;
    if (fstat(fd, &st) || !S_ISREG(st.st_mode) || st.st_uid != geteuid() ||
        (st.st_mode & 0077) || st.st_nlink != 1) { close(fd); return; }
    trace_fd = fd;
}

int pl_trace_enabled(void) {
    pthread_once(&trace_once, trace_open);
    return trace_fd >= 0;
}

static int trace_hex(const char *p, int count, int nonzero) {
    unsigned nz = 0;
    while (count--) {
        unsigned ch = (unsigned char)*p++;
        if (!((ch >= '0' && ch <= '9') || (ch >= 'a' && ch <= 'f'))) return 0;
        nz |= ch != '0';
    }
    return nz || !nonzero;
}

static int trace_valid(const char *value) {
    return strlen(value) == 55 && !strncmp(value, "00-", 3) && value[35] == '-' && value[52] == '-' &&
           trace_hex(value + 3, 32, 1) && trace_hex(value + 36, 16, 1) && trace_hex(value + 53, 2, 0);
}

/* The trusted local durable worker uses this process boundary when it execs
 * an authored native handler. A worker child does not receive job payload here. */
static void trace_adopt_environment(void) {
    const char *parent = getenv("PLAIN_TRACEPARENT");
    if (parent && trace_valid(parent) && pl_trace_enabled())
        memcpy(trace_current, parent, sizeof trace_current);
}

static void trace_id(char *out, int size) {
    unsigned char bytes[16];
    static const char hex[] = "0123456789abcdef";
    do {
        pl_random_bytes(bytes, (size_t)size);
        for (int i = 0; i < size; i++) {
            out[2*i] = hex[bytes[i] >> 4];
            out[2*i+1] = hex[bytes[i] & 15];
        }
    } while (!trace_hex(out, size*2, 1));
}

static uint64_t trace_ns(clockid_t clock) {
    struct timespec now;
    if (clock_gettime(clock, &now) != 0) return 0;
    return (uint64_t)now.tv_sec * UINT64_C(1000000000) + (uint64_t)now.tv_nsec;
}

void pl_trace_begin(PlTrace *span, PlTraceOp op, const char *incoming) {
    span->op = PL_TRACE_NONE;
    if ((!incoming && !trace_current[0]) || !pl_trace_enabled()) return;
    uint64_t wall = trace_ns(CLOCK_REALTIME), mono = trace_ns(CLOCK_MONOTONIC);
    if (!wall || !mono) return;
    const char *parent = incoming ? incoming : trace_current;
    int valid = trace_valid(parent);
    memcpy(span->previous, trace_current, sizeof trace_current);
    if (valid) {
        memcpy(span->parent, parent + 36, 16);
        memcpy(span->context + 3, parent + 3, 32);
    } else {
        memset(span->parent, 0, sizeof span->parent);
        trace_id(span->context + 3, 16);
    }
    span->parent[16] = 0;
    memcpy(span->context, "00-", 3);
    span->context[35] = '-';
    trace_id(span->context + 36, 8);
    memcpy(span->context + 52, "-01", 4);
    memcpy(trace_current, span->context, sizeof trace_current);
    span->op = op;
    span->wall = wall;
    span->mono = mono;
}

const char *pl_trace_context(void) { return trace_current; }

void pl_trace_end(PlTrace *span, int error) {
    if (!span->op) return;
    static const char *names[] = {"", "http.server", "http.client", "db.query", "db.load", "db.keep", "job.run"};
    static const int kinds[] = {0, 2, 3, 3, 3, 3, 5};
    unsigned op = span->op;
    span->op = PL_TRACE_NONE;
    memcpy(trace_current, span->previous, sizeof trace_current);
    uint64_t mono = trace_ns(CLOCK_MONOTONIC);
    if (mono < span->mono) return;
    uint64_t ended = span->wall + (mono - span->mono);
    char line[900];
    int n = snprintf(line, sizeof line,
        "{\"resourceSpans\":[{\"resource\":{\"attributes\":[{\"key\":\"service.name\","
        "\"value\":{\"stringValue\":\"plain.native\"}}]},\"scopeSpans\":[{\"scope\":{\"name\":\"plain\"},"
        "\"spans\":[{\"traceId\":\"%.32s\",\"spanId\":\"%.16s\",\"parentSpanId\":\"%s\","
        "\"name\":\"%s\",\"kind\":%d,\"startTimeUnixNano\":\"%llu\",\"endTimeUnixNano\":\"%llu\","
        "\"events\":[{\"name\":\"plain.operation.complete\",\"timeUnixNano\":\"%llu\"}],\"status\":{\"code\":%d}}]}]}]}\n",
        span->context + 3, span->context + 36, span->parent, names[op], kinds[op],
        (unsigned long long)span->wall, (unsigned long long)ended, (unsigned long long)ended, error ? 2 : 0);
    if (n <= 0 || (size_t)n >= sizeof line) return;
    pthread_mutex_lock(&trace_mu);
    if (flock(trace_fd, LOCK_EX | LOCK_NB) == 0) {
        ssize_t written;
        do { written = write(trace_fd, line, (size_t)n); } while (written < 0 && errno == EINTR);
        flock(trace_fd, LOCK_UN);
    }
    pthread_mutex_unlock(&trace_mu);
}
#else
static void trace_adopt_environment(void) {}
int pl_trace_enabled(void) { return 0; }
void pl_trace_begin(PlTrace *span, PlTraceOp op, const char *incoming) { (void)op; (void)incoming; span->op = PL_TRACE_NONE; }
const char *pl_trace_context(void) { return ""; }
void pl_trace_end(PlTrace *span, int error) { (void)span; (void)error; }
#endif
