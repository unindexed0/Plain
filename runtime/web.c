#define _GNU_SOURCE
/* A small web server for sites written in Plain: "when someone opens "/notes"".
 * Requests are received and answered in their own threads, so a slow visitor holds up no one. Requests that
 * have fully arrived are worked on by several rule threads at once. The compiler says what each rule may change
 * (pl_rules_lock): a rule that changes what visitors share runs alone, so no rule ever sees another's half-done
 * change; rules that only read it, or change only the visitor's own values, run side by side. One visitor's
 * requests are worked on one at a time. Every visitor gets a cookie, and "their ..." is memory per visitor. */
#define GC_THREADS
#include <arpa/inet.h>
#include <gc.h>
#include <errno.h>
#include <pthread.h>
#include <sys/time.h>
#include <netinet/in.h>
#include <stdio.h>
#include <fcntl.h>
#include <stdlib.h>
#include <string.h>
#include <limits.h>
#include <math.h>
#include <poll.h>
#include <sys/socket.h>
#include <setjmp.h>
#include <signal.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#include <spawn.h>
#include <sys/wait.h>

#include "json.h"
#define PL_WITH_TLS
#include "libs.h"

#ifndef MSG_NOSIGNAL /* macOS: a visitor who leaves mid-answer must not stop the site, so SIGPIPE is ignored instead */
#define MSG_NOSIGNAL 0
#define PL_IGNORE_SIGPIPE
#endif

void pl_users_setup(int n, const char **names, const char **descs);
void pl_use_user(long long id);
void pl_thread_begin(const char *file);
void *pl_try_push(void);
void pl_try_pop(void);
void pl_web_error(void);
void pl_move_user(long long id);
void pl_memory_save(void);
void pl_memory_shared_load(void);
int64_t pl_memory_shared_commit(int);
int pl_shared_active(void) __attribute__((weak));
void pl_shared_begin(void) __attribute__((weak));
void pl_shared_abort(void) __attribute__((weak));
int64_t pl_shared_live(void) __attribute__((weak));

static int shared_mode(void) { return pl_shared_active && pl_shared_active(); }
extern void (*pl_reply_hook)(const char *text);
extern void (*pl_log_say)(const char *, int);
extern const char *(*pl_form_token)(void);
extern const char *(*pl_page_nonce)(void);
char *pl_error_text(void);
char *pl_error_kind(void);
char *pl_request_header(const char *name);
char *pl_new_id(const char *prefix);
int pl_databases_healthy(void) __attribute__((weak));
#ifdef PL_ACCOUNT_RUNTIME
int pl_account_app_start(void);
void pl_account_app_stop(void);
#endif
int pl_valid_visitor_zone(const char *name);

static int server = -1, left, stopped;
static int stop_pipe[2];
static int active_connections;
static unsigned char csrf_key[32];
static SSL_CTX *tls_context;
static int loopback_only;
static const char *redirect_origin;
static char default_origin[64];

/* Live: an app's open pages listen at /events (server-sent events) and come again when what every visitor shares
   changes: a tap that changes it (a POST rule of kind 2), or work on a schedule. live_version counts the changes;
   pages carry it (data-live), so a page that is already new is left alone. */
static int64_t live_version;

static int hex_session(unsigned char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    return -1;
}

static void set_live_at_least(int64_t epoch) {
    int64_t prior = __atomic_load_n(&live_version, __ATOMIC_SEQ_CST);
    while (epoch > prior && !__atomic_compare_exchange_n(&live_version, &prior, epoch, 0,
                                                        __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST)) {}
}

void pl_shared_web_key(const char *secret, int64_t live) {
    for (size_t k = 0; k < sizeof csrf_key; k++) {
        int hi = hex_session(secret[k*2]), lo = hex_session(secret[k*2+1]);
        if (hi < 0 || lo < 0) pl_fail_kind("database", "The shared PostgreSQL session key is invalid.");
        csrf_key[k] = (unsigned char)((hi << 4) | lo);
    }
    set_live_at_least(live);
}

static int is_app;               /* an app's page was drawn: /events is answered */
typedef struct { int fd; SSL *ssl; } Watcher;
static Watcher *watchers;
static int nwatchers, watchers_room;   /* under mu */

/* requests that have fully arrived, oldest first; answers still being sent */
typedef struct Arrived {
    int fd;
    SSL *ssl;
    uint32_t address;
    double started;
    Buf data;
    struct Arrived *next;
} Arrived;
static Arrived *first_arrived, *last_arrived;
static int reading, sending;
static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t arrived_cv = PTHREAD_COND_INITIALIZER, sent_cv = PTHREAD_COND_INITIALIZER,
                      stop_cv = PTHREAD_COND_INITIALIZER;

/* the request a rule thread is working on, and its answer */
typedef struct {
    const char *name, *filename, *data;
    size_t length;
} Upload;

#define UPLOAD_PREFIX "/__plain_upload/"
#define MAX_BODY 16000000
#define MAX_UPLOAD 5000000

typedef struct {
    int client, handled, replies, status, nfields;
    SSL *ssl;
    uint32_t address;
    double started;
    int rule_line;
    int lock;                    /* what the rule may change (pl_rules_lock), or -1 before a rule matched */
    int stripe;                  /* the visitor's lock */
    int fragment_page;
    int live;                    /* the rule changed what every visitor shares: tell the pages that are open */
    Buf req, page;
    size_t table_offset, table_count;
    char *method, *path, *location, *cookie, *file_body;
    const char *headers_end, *raw_body, *raw_query;
    size_t raw_len;
    long long visitor;
    char nonce[33], token[65];
    const char *submitted_token;
    const char *visitor_zone;
    int reading_form;
    int account_link_referrer;
    Upload uploads[64];
    int upload_count, bad_upload, oidc_response;
    char **keys, **vals;         /* form fields, from the query, the body and the path */
    List *strict_form;           /* lazily parsed body-only pairs, for opted-in generated forms */
    int strict_form_state;      /* 0 unread, 1 valid, -1 malformed */
    size_t file_len;
    const char *forced_type, *allow;
} Request;
static _Thread_local Request *rq;   /* in uncollectable memory: the collector does not look into thread-local memory */
#define client (rq->client)
#define handled (rq->handled)
#define replies (rq->replies)
#define status (rq->status)
#define nfields (rq->nfields)
#define req (rq->req)
#define page (rq->page)
#define method (rq->method)
#define path (rq->path)
#define location (rq->location)
#define cookie (rq->cookie)
#define file_body (rq->file_body)
#define keys (rq->keys)
#define vals (rq->vals)
#define file_len (rq->file_len)
#define forced_type (rq->forced_type)

static pthread_rwlock_t rules_lock;      /* shared by rules that change nothing shared, held alone by the others */
static pthread_mutex_t visitor_locks[64];

static double monotonic_seconds(void) {
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    return now.tv_sec + now.tv_nsec / 1e9;
}

static pthread_mutex_t metrics_lock = PTHREAD_MUTEX_INITIALIZER;
static const double bounds[] = {0.005, 0.025, 0.1, 0.5, 1, 5};
static uint64_t durations[sizeof bounds / sizeof *bounds], request_count, jobs_run, jobs_failed;
static double request_seconds;
static int rules_busy, log_format, log_level = 1;
static const char *metrics_token;
static const char *level_names[] = {"debug", "info", "warn", "error", "off"};
typedef struct RequestCount {
    int line, code;
    uint64_t count;
    struct RequestCount *next;
} RequestCount;
static RequestCount *request_counts;

static void emit_log(Buf *record) {
    if (log_format) buf_putc(record, '}');
    flockfile(stdout);
    fprintf(stdout, "%s\n", record->p);
    fflush(stdout);
    funlockfile(stdout);
}

static Buf start_log(int level, const char *event) {
    Buf record = {0};
    if (log_format) {
        buf_puts(&record, "{\"level\":");
        json_text(&record, level_names[level]);
        buf_puts(&record, ",\"event\":");
        json_text(&record, event);
    } else {
        buf_puts(&record, level_names[level]);
        buf_putc(&record, ' ');
        buf_puts(&record, event);
    }
    return record;
}

static void log_value(Buf *record, const char *label, const char *value, int quoted) {
    buf_putc(record, log_format ? ',' : ' ');
    if (log_format) json_text(record, label);
    else buf_puts(record, label);
    buf_putc(record, log_format ? ':' : '=');
    if (quoted) json_text(record, value);
    else buf_puts(record, value);
}

static void log_number(Buf *record, const char *label, long long value) {
    char digits[32];
    snprintf(digits, sizeof digits, "%lld", value);
    log_value(record, label, digits, 0);
}

static void log_say(const char *text, int line) {
    if (log_level > 1) return;
    Buf record = start_log(1, "say");
    log_number(&record, "line", line);
    log_value(&record, "message", text, 1);
    emit_log(&record);
}

static const char *log_path(const char *target) {
    size_t n = strcspn(target, "?");
    if (n > 512) {
        n = 512;
        while (n && ((unsigned char)target[n] & 0xc0) == 0x80) n--;
    }
    char *value = pl_alloc_text(n + 1);
    memcpy(value, target, n);
    value[n] = 0;
    return value;
}

static void record_request(const char *verb, const char *target, int code, int line, double start) {
    double elapsed = monotonic_seconds() - start;
    pthread_mutex_lock(&metrics_lock);
    RequestCount **at = &request_counts;
    while (*at && ((*at)->line < line || ((*at)->line == line && (*at)->code < code))) at = &(*at)->next;
    if (!*at || (*at)->line != line || (*at)->code != code) {
        RequestCount *row = GC_MALLOC(sizeof *row);
        *row = (RequestCount){line, code, 0, *at};
        *at = row;
    }
    (*at)->count++;
    request_count++;
    request_seconds += elapsed;
    for (size_t i = 0; i < sizeof bounds / sizeof *bounds; i++)
        durations[i] += elapsed <= bounds[i];
    pthread_mutex_unlock(&metrics_lock);

    int level = code >= 500 ? 3 : code >= 400 ? 2 : 1;
    if (level < log_level) return;
    Buf record = start_log(level, "request");
    const char *context = pl_trace_context();
    if (*context) {
        char id[33], span[17];
        memcpy(id, context + 3, 32); id[32] = 0;
        memcpy(span, context + 36, 16); span[16] = 0;
        log_value(&record, "trace_id", id, 1);
        log_value(&record, "span_id", span, 1);
    } else {
        log_value(&record, "method", verb, 1);
        log_value(&record, "path", log_path(target), 1);
    }
    log_number(&record, "status", code);
    log_number(&record, "milliseconds", (long long)(elapsed * 1000));
    log_number(&record, "line", line);
    emit_log(&record);
}

static void show_metrics(void) {
    char text[720];
    pthread_mutex_lock(&mu);
    int watching = nwatchers;
    pthread_mutex_unlock(&mu);
    pthread_mutex_lock(&metrics_lock);
    buf_puts(&page, "# TYPE plain_requests_total counter\n");
    for (RequestCount *row = request_counts; row; row = row->next) {
        snprintf(text, sizeof text, "plain_requests_total{line=\"%d\",status=\"%d\"} %llu\n",
                 row->line, row->code, (unsigned long long)row->count);
        buf_puts(&page, text);
    }
    buf_puts(&page, "# TYPE plain_request_duration_seconds histogram\n");
    for (size_t i = 0; i < sizeof bounds / sizeof *bounds; i++) {
        snprintf(text, sizeof text, "plain_request_duration_seconds_bucket{le=\"%g\"} %llu\n",
                 bounds[i], (unsigned long long)durations[i]);
        buf_puts(&page, text);
    }
    snprintf(text, sizeof text, "plain_request_duration_seconds_bucket{le=\"+Inf\"} %llu\n"
             "plain_request_duration_seconds_sum %.9f\nplain_request_duration_seconds_count %llu\n"
             "# TYPE plain_jobs_total counter\nplain_jobs_total %llu\n"
             "# TYPE plain_jobs_failed_total counter\nplain_jobs_failed_total %llu\n"
             "# TYPE plain_live_watchers gauge\nplain_live_watchers %d\n"
             "# TYPE plain_rule_threads_busy gauge\nplain_rule_threads_busy %d\n",
             (unsigned long long)request_count, request_seconds, (unsigned long long)request_count,
             (unsigned long long)jobs_run, (unsigned long long)jobs_failed, watching, rules_busy);
    buf_puts(&page, text);
    pthread_mutex_unlock(&metrics_lock);
    pl_job_queue_metrics(&page);
}

char *pl_html(const char *s);
char *pl_group_digits(const char *t);
char *pl_format_number(double x, int64_t n, int32_t whole, int32_t mode);
static const char *app = "site";
static char *files_dir;                 /* serve the files in the folder "public" */
static int uploads_enabled, uploads_use_s3;
int pl_upload_s3_configure(void);
int pl_upload_s3_put(long long, const char *, const char *, const char *, size_t);
int pl_upload_s3_get(long long, const char *, Buf *, size_t);
static char *url_decode(const char *s, size_t n, int plus);

void pl_serve_files(const char *dir) { files_dir = pl_strdup(nz(dir)); }
void pl_enable_uploads(void) {
    uploads_use_s3 = pl_upload_s3_configure();
    uploads_enabled = 1;
}

void pl_enable_https(const char *cert, const char *key) {
    if (!pl_load_tls()) pl_fail_kind("https", "HTTPS needs the OpenSSL shared library.");
    tls_context = pl_tls.ctx_new(pl_tls.server_method());
    if (!tls_context || !pl_tls.ctx_ctrl(tls_context, 123, 0x0303, NULL) || /* minimum TLS version 1.2 */
        !pl_tls.certificate(tls_context, cert) || !pl_tls.private_key(tls_context, key, 1) ||
        !pl_tls.check_key(tls_context))
        pl_fail_kind("https", "I couldn't load the HTTPS certificate and key.");
    const char *origin = getenv("PLAIN_PUBLIC_ORIGIN");
    if (origin && *origin) {
        if (strncmp(origin, "https://", 8) || !origin[8]) pl_fail_kind("https", "PLAIN_PUBLIC_ORIGIN must be an HTTPS origin.");
        const char *p = origin + 8;
        size_t host = strspn(p, "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-");
        p += host;
        if (*p == ':') {
            size_t digits = strspn(++p, "0123456789");
            if (!digits || digits > 5) pl_fail_kind("https", "PLAIN_PUBLIC_ORIGIN must be an HTTPS origin.");
            p += digits;
        }
        if (!host || *p) pl_fail_kind("https", "PLAIN_PUBLIC_ORIGIN must be an HTTPS origin.");
        redirect_origin = pl_strdup(origin);
    }
}

static int serve_upload(void) {
    const char *name = path + sizeof(UPLOAD_PREFIX) - 1;
    handled = 1;
    status = 404;
    buf_puts(&page, "Not found");
    if (strlen(name) != 20 || strspn(name, "0123456789ABCDEFGHJKMNPQRSTVWXYZ") != 16 ||
        (strcmp(name + 16, ".png") && strcmp(name + 16, ".jpg"))) return 1;
    if (uploads_use_s3) {
        Buf object = {0};
        int got = pl_upload_s3_get(rq->visitor, name, &object, MAX_UPLOAD);
        if (!got) return 1;
        int png = name[17] == 'p';
        if (got < 0 || (png ? object.n < 8 || memcmp(object.p, "\x89PNG\r\n\x1a\n", 8)
                            : object.n < 3 || memcmp(object.p, "\xff\xd8\xff", 3))) {
            status = 502;
            page.n = 0;
            buf_puts(&page, "Upload storage unavailable");
            return 1;
        }
        status = 200;
        forced_type = png ? "image/png" : "image/jpeg";
        file_body = object.p;
        file_len = object.n;
        return 1;
    }
    char filename[96];
    snprintf(filename, sizeof filename, ".plain-uploads/%lld/%s", rq->visitor, name);
    int fd = open(filename, O_RDONLY | O_NOFOLLOW | O_NONBLOCK);
    if (fd < 0) return 1;
    struct stat st;
    if (fstat(fd, &st) || !S_ISREG(st.st_mode) || st.st_size < 0 || st.st_size > MAX_UPLOAD) {
        close(fd);
        return 1;
    }
    char *data = GC_MALLOC_ATOMIC((size_t)st.st_size + 1);
    size_t n = 0;
    while (n < (size_t)st.st_size) {
        ssize_t got = read(fd, data + n, (size_t)st.st_size - n);
        if (got < 0 && errno == EINTR) continue;
        if (got <= 0) break;
        n += (size_t)got;
    }
    close(fd);
    if (n != (size_t)st.st_size) return 1;
    status = 200;
    forced_type = name[17] == 'p' ? "image/png" : "image/jpeg";
    file_body = data;
    file_len = n;
    return 1;
}

/* the same table and rules as values.py: served_file */
static const char *file_type(const char *name) {
    static const char *types[][2] = {
        {"html", "text/html; charset=utf-8"}, {"htm", "text/html; charset=utf-8"}, {"css", "text/css; charset=utf-8"},
        {"js", "text/javascript; charset=utf-8"}, {"mjs", "text/javascript; charset=utf-8"}, {"json", "application/json"},
        {"txt", "text/plain; charset=utf-8"}, {"svg", "image/svg+xml"}, {"png", "image/png"}, {"jpg", "image/jpeg"},
        {"jpeg", "image/jpeg"}, {"gif", "image/gif"}, {"webp", "image/webp"}, {"avif", "image/avif"},
        {"ico", "image/x-icon"}, {"woff", "font/woff"}, {"woff2", "font/woff2"}, {"ttf", "font/ttf"},
        {"otf", "font/otf"}, {"pdf", "application/pdf"}, {"mp3", "audio/mpeg"}, {"mp4", "video/mp4"},
        {"webm", "video/webm"}, {"wasm", "application/wasm"}, {"webmanifest", "application/manifest+json"},
        {"xml", "application/xml"}};
    const char *base = strrchr(name, '/');
    const char *dot = strrchr(base ? base : name, '.');
    if (!dot) return "application/octet-stream";
    char ext[16];
    size_t n = strlen(dot + 1);
    if (n >= sizeof ext) return "application/octet-stream";
    for (size_t i = 0; i <= n; i++) ext[i] = (char)(dot[1 + i] >= 'A' && dot[1 + i] <= 'Z' ? dot[1 + i] + 32 : dot[1 + i]);
    for (size_t i = 0; i < sizeof types / sizeof types[0]; i++)
        if (!strcmp(ext, types[i][0])) return types[i][1];
    return "application/octet-stream";
}

/* the file for this request from the served folder; 1 if there is one */
static int serve_file(void) {
    if (!files_dir || strcmp(method, "GET") || path[0] != '/') return 0;
    char *rel = url_decode(path + 1, strlen(path + 1), 0);
    if (strchr(rel, '\\') || strstr(rel, "//") || rel[0] == '.' || strstr(rel, "/.")) return 0;
    Buf full = {0};
    buf_puts(&full, files_dir);
    buf_putc(&full, '/');
    buf_puts(&full, rel);
    char *name = buf_take(&full);
    struct stat st;
    if (!*rel || rel[strlen(rel) - 1] == '/' || (stat(name, &st) == 0 && S_ISDIR(st.st_mode))) {
        Buf b = {0};
        buf_puts(&b, name);
        buf_puts(&b, "/index.html");
        name = buf_take(&b);
    }
    char real_dir[PATH_MAX], real_file[PATH_MAX];
    if (!realpath(files_dir, real_dir) || !realpath(name, real_file)) return 0;
    size_t d = strlen(real_dir);
    if (strncmp(real_file, real_dir, d) || real_file[d] != '/') return 0;   /* a link that leads out of the folder */
    if (stat(real_file, &st) || !S_ISREG(st.st_mode) || st.st_size > 64LL * 1024 * 1024) return 0;
    FILE *f = fopen(real_file, "rb");
    if (!f) return 0;
    char *data = GC_MALLOC_ATOMIC((size_t)st.st_size + 1);
    size_t got = fread(data, 1, (size_t)st.st_size, f);
    fclose(f);
    file_body = data, file_len = got;
    forced_type = file_type(name);
    return 1;
}

static int named;      /* the app is called "...": that name, not the file's */
void pl_web_name(const char *name) { if (!named) app = pl_strdup(name); }
void pl_app_name(const char *name) { app = pl_strdup(name); named = 1; }

/* what makes the site installable on a phone's home screen (values.py: app_manifest, app_icon) */
static void app_files(void) {
    if (serve_file()) return;
    if (!strcmp(path, "/manifest.webmanifest")) {
        buf_puts(&page, "{\"name\": ");
        json_text(&page, app);
        buf_puts(&page, ", \"short_name\": ");
        json_text(&page, app);
        buf_puts(&page, ", \"start_url\": \"/\", \"display\": \"standalone\", \"background_color\": \"#ffffff\", "
                        "\"theme_color\": \"#2a5bd7\", \"icons\": [{\"src\": \"/icon.svg\", \"sizes\": \"any\", "
                        "\"type\": \"image/svg+xml\"}]}");
        forced_type = "application/manifest+json";
    } else if (!strcmp(path, "/icon.svg")) {
        char first[8] = "P";
        size_t n = 1;
        if (*app) {
            n = 1;
            while (((unsigned char)app[n] & 0xC0) == 0x80) n++;   /* one whole letter */
            memcpy(first, app, n);
            first[n] = 0;
            if (n == 1 && first[0] >= 'a' && first[0] <= 'z') first[0] = (char)(first[0] - 32);
        }
        buf_puts(&page, "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 100 100\"><rect width=\"100\" "
                        "height=\"100\" rx=\"22\" fill=\"#2a5bd7\"/><text x=\"50\" y=\"68\" font-size=\"56\" "
                        "text-anchor=\"middle\" fill=\"#fff\" font-family=\"sans-serif\">");
        buf_puts(&page, pl_html(first));
        buf_puts(&page, "</text></svg>");
        forced_type = "image/svg+xml";
    } else {
        status = 404;
        buf_puts(&page, "Not found");
    }
}

static void add_field(const char *k, const char *v) {
    if (rq->reading_form && !strcmp(k, "_csrf")) rq->submitted_token = v;
    for (int i = 0; i < nfields; i++)
        if (!strcmp(keys[i], k)) {
            vals[i] = pl_strdup(v);
            return;
        }
    if (nfields >= 128) return;
    char **k2 = GC_MALLOC((nfields + 1) * sizeof *k2), **v2 = GC_MALLOC((nfields + 1) * sizeof *v2);
    if (nfields) {
        memcpy(k2, keys, nfields * sizeof *k2);
        memcpy(v2, vals, nfields * sizeof *v2);
    }
    keys = k2, vals = v2;
    keys[nfields] = pl_strdup(k);
    vals[nfields++] = pl_strdup(v);
}

static int hex(char c) {
    return c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10 : c >= 'A' && c <= 'F' ? c - 'A' + 10 : -1;
}

static char *url_decode(const char *s, size_t n, int plus) {
    Buf b = {0};
    buf_puts(&b, "");
    for (size_t i = 0; i < n; i++) {
        if (s[i] == '%' && i + 2 < n && hex(s[i + 1]) >= 0 && hex(s[i + 2]) >= 0) {
            buf_putc(&b, (char)(hex(s[i + 1]) * 16 + hex(s[i + 2])));
            i += 2;
        } else buf_putc(&b, plus && s[i] == '+' ? ' ' : s[i]);
    }
    return buf_take(&b);
}

static void add_form(const char *s) {
    while (s && *s) {
        const char *end = strchr(s, '&');
        size_t n = end ? (size_t)(end - s) : strlen(s);
        const char *eq = memchr(s, '=', n);
        if (n) {
            if (eq) add_field(url_decode(s, eq - s, 1), url_decode(eq + 1, n - (eq - s) - 1, 1));
            else add_field(url_decode(s, n, 1), "");
        }
        s = end ? end + 1 : NULL;
    }
}

static const char *find_bytes(const char *p, const char *end, const char *needle, size_t n) {
    while ((size_t)(end - p) >= n) {
        const char *hit = memchr(p, *needle, (size_t)(end - p) - n + 1);
        if (!hit || !memcmp(hit, needle, n)) return hit;
        p = hit + 1;
    }
    return NULL;
}

static char *upload_copy(const char *p, size_t n) {
    char *value = pl_alloc_text(n + 1);
    memcpy(value, p, n);
    value[n] = 0;
    return value;
}

static int ascii_name(unsigned char c) {
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '-' || c == '_';
}

static int parse_multipart(const char *media) {
    const char *b = media + strlen("multipart/form-data");
    if (*b++ != ';') return 0;
    while (*b == ' ' || *b == '\t') b++;
    if (strncasecmp(b, "boundary=", 9)) return 0;
    b += 9;
    size_t len = strlen(b);
    if (len > 1 && *b == '"' && b[len - 1] == '"') b++, len -= 2;
    if (!len || len > 70) return 0;
    for (size_t i = 0; i < len; i++)
        if (!ascii_name((unsigned char)b[i]) && b[i] != '+') return 0;
    char divider[75] = "\r\n--";
    memcpy(divider + 4, b, len);
    size_t sep = len + 4;
    const char *p = rq->raw_body, *end = p + rq->raw_len;
    const char *seen[64];
    for (int count = 0; count <= 64; count++) {
        if ((size_t)(end - p) < len + 4 || memcmp(p, divider + 2, sep - 2)) return 0;
        p += sep - 2;
        if (!memcmp(p, "--", 2)) return end - p == 2 || (end - p == 4 && !memcmp(p + 2, "\r\n", 2));
        if (count == 64 || memcmp(p, "\r\n", 2)) return 0;
        p += 2;
        const char *header_end = find_bytes(p, end - p > 8192 ? p + 8192 : end, "\r\n\r\n", 4);
        if (!header_end) return 0;
        const char *disposition = NULL, *disposition_end = NULL;
        while (p < header_end) {
            const char *line = find_bytes(p, header_end + 2, "\r\n", 2);
            if (!line) return 0;
            if (line - p >= 20 && !strncasecmp(p, "Content-Disposition:", 20)) {
                if (disposition) return 0;
                disposition = p + 20;
                while (disposition < line && (*disposition == ' ' || *disposition == '\t')) disposition++;
                disposition_end = line;
                while (disposition_end > disposition && (disposition_end[-1] == ' ' || disposition_end[-1] == '\t'))
                    disposition_end--;
            }
            p = line + 2;
        }
        const char prefix[] = "form-data; name=\"";
        const char filename_prefix[] = "; filename=\"";
        if (!disposition || disposition_end - disposition < (ptrdiff_t)(sizeof prefix - 1) ||
            memcmp(disposition, prefix, sizeof prefix - 1)) return 0;
        disposition += sizeof prefix - 1;
        const char *quote = memchr(disposition, '"', (size_t)(disposition_end - disposition));
        if (!quote || quote == disposition || quote - disposition > 128) return 0;
        for (const char *q = disposition; q < quote; q++) if (!ascii_name((unsigned char)*q)) return 0;
        char *name = upload_copy(disposition, (size_t)(quote - disposition));
        for (int i = 0; i < count; i++) if (!strcmp(name, seen[i])) return 0;
        seen[count] = name;
        const char *filename = NULL;
        disposition = quote + 1;
        if (disposition != disposition_end) {
            if (disposition_end - disposition < (ptrdiff_t)sizeof filename_prefix ||
                memcmp(disposition, filename_prefix, sizeof filename_prefix - 1) ||
                disposition_end[-1] != '"') return 0;
            disposition += sizeof filename_prefix - 1;
            size_t n = (size_t)(disposition_end - 1 - disposition);
            if (n > 255) return 0;
            for (size_t i = 0; i < n; i++)
                if ((unsigned char)disposition[i] < 32 || disposition[i] == '"') return 0;
            filename = upload_copy(disposition, n);
        }
        const char *start = header_end + 4;
        const char *found = find_bytes(start, end, divider, sep);
        while (found && end - found >= (ptrdiff_t)(sep + 2) &&
               memcmp(found + sep, "\r\n", 2) && memcmp(found + sep, "--", 2))
            found = find_bytes(found + 1, end, divider, sep);
        if (!found) return 0;
        size_t n = (size_t)(found - start);
        if (filename) rq->uploads[rq->upload_count++] = (Upload){name, filename, start, n};
        else add_field(name, upload_copy(start, n));
        p = found + 2;
    }
    return 0;
}

static const Upload *upload_with(const char *name) {
    for (int i = 0; i < rq->upload_count; i++) {
        const Upload *f = &rq->uploads[i];
        if (!strcmp(f->name, name) && (*f->filename || f->length)) return f;
    }
    return NULL;
}

int32_t pl_has_upload(const char *name) { return upload_with(name) != NULL; }

/* Optional strict decoding runs the same bounded Pillow module as the Python interpreter. */
static int image_decodes(const char *data, size_t n) {
    FILE *input = tmpfile();
    if (!input) return 0;
    int fd = fileno(input);
    if (fd < 3 || fcntl(fd, F_SETFD, FD_CLOEXEC) < 0 ||
        fwrite(data, 1, n, input) != n || fflush(input) || fseek(input, 0, SEEK_SET)) {
        fclose(input);
        return 0;
    }
    posix_spawn_file_actions_t actions;
    if (posix_spawn_file_actions_init(&actions)) {
        fclose(input);
        return 0;
    }
    const char *python = getenv("PLAIN_PYTHON");
    if (!python || !*python) python = "python3";
    char *argv[] = {(char *)python, "-m", "plain_image", NULL};
    pid_t pid;
    extern char **environ;
    int failed = posix_spawn_file_actions_adddup2(&actions, fd, STDIN_FILENO)
        || posix_spawn_file_actions_addopen(&actions, STDOUT_FILENO, "/dev/null", O_WRONLY, 0)
        || posix_spawn_file_actions_addopen(&actions, STDERR_FILENO, "/dev/null", O_WRONLY, 0);
#ifdef __GLIBC__
#if __GLIBC_PREREQ(2, 34)
    if (!failed) failed = posix_spawn_file_actions_addclosefrom_np(&actions, 3);
#endif
#endif
    if (!failed) failed = posix_spawnp(&pid, python, &actions, NULL, argv, environ);
    posix_spawn_file_actions_destroy(&actions);
    fclose(input);
    if (failed) return 0;
    int child_status;
    pid_t got = 0;
    struct timespec start, now, delay = {0, 10000000};
    if (!clock_gettime(CLOCK_MONOTONIC, &start)) {
        while ((got = waitpid(pid, &child_status, WNOHANG)) == 0 || (got < 0 && errno == EINTR)) {
            if (clock_gettime(CLOCK_MONOTONIC, &now) || now.tv_sec - start.tv_sec >= 8) {
                got = 0;
                break;
            }
            nanosleep(&delay, NULL);
        }
    }
    if (!got) {
        kill(pid, SIGKILL);
        do { got = waitpid(pid, &child_status, 0); } while (got < 0 && errno == EINTR);
        return 0;
    }
    return got == pid && WIFEXITED(child_status) && WEXITSTATUS(child_status) == 0;
}

char *pl_keep_upload(const char *name, int64_t max, const char *kinds) {
    const Upload *f = upload_with(name);
    if (!f) return pl_strdup("null");
    if (f->length > (size_t)max) pl_fail_kind("upload", "The uploaded file is too large.");
    const char *kind = f->length >= 8 && !memcmp(f->data, "\x89PNG\r\n\x1a\n", 8) ? "png" :
                       f->length >= 3 && !memcmp(f->data, "\xff\xd8\xff", 3) ? "jpg" : "";
    if (!*kind || !strstr(kinds, kind)) pl_fail_kind("upload", "The uploaded file is not one of the allowed kinds.");
    const char *strict = getenv("PLAIN_VALIDATE_IMAGES");
    if (strict && !strcmp(strict, "1") && !image_decodes(f->data, f->length))
        pl_fail_kind("upload", "The uploaded PNG or JPEG could not be decoded.");
    char *id = pl_new_id("");
    char folder[64], filename[96], address[64], size[32];
    snprintf(folder, sizeof folder, ".plain-uploads/%lld", rq->visitor);
    snprintf(filename, sizeof filename, "%s/%s.%s", folder, id, kind);
    snprintf(address, sizeof address, UPLOAD_PREFIX "%s.%s", id, kind);
    size_t n = f->length;
    if (uploads_use_s3) {
        char object[32];
        snprintf(object, sizeof object, "%s.%s", id, kind);
        if (!pl_upload_s3_put(rq->visitor, object, kind, f->data, f->length))
            pl_fail_kind("upload storage", "The program couldn't keep the uploaded file.");
    } else {
        if ((mkdir(".plain-uploads", 0700) && errno != EEXIST) || (mkdir(folder, 0700) && errno != EEXIST))
            pl_fail_kind("upload", "The program couldn't keep the uploaded file.");
        int fd = open(filename, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, 0600);
        if (fd < 0) pl_fail_kind("upload", "The program couldn't keep the uploaded file.");
        n = 0;
        while (n < f->length) {
            ssize_t sent = write(fd, f->data + n, f->length - n);
            if (sent < 0 && errno == EINTR) continue;
            if (sent <= 0) break;
            n += (size_t)sent;
        }
        if (close(fd) || n != f->length) {
            unlink(filename);
            pl_fail_kind("upload", "The program couldn't keep the uploaded file.");
        }
    }
    const char *display = f->filename;
    for (const char *p = display; *p; p++) if (*p == '/' || *p == '\\') display = p + 1;
    Buf result = {0};
    snprintf(size, sizeof size, "%zu", n);
    buf_puts(&result, "{\"name\":");
    json_text(&result, display);
    buf_puts(&result, ",\"size\":");
    buf_puts(&result, size);
    buf_puts(&result, ",\"kind\":");
    json_text(&result, kind);
    buf_puts(&result, ",\"address\":");
    json_text(&result, address);
    buf_putc(&result, '}');
    return buf_take(&result);
}

static const char *current_token(void) { return rq ? rq->token : ""; }
const char *pl_current_form_token(void) { return current_token(); }
static const char *current_nonce(void) { return rq ? rq->nonce : ""; }

static void make_token(void) {
    char id[32];
    int n = snprintf(id, sizeof id, "%lld", rq->visitor);
    pl_hmac_sha256_hex(csrf_key, sizeof csrf_key, id, (size_t)n, rq->token);
}

typedef struct {
    char key[65];
    double expires;
    int attempts;
} SignIn;
static SignIn signins[1024];
static pthread_mutex_t signin_lock = PTHREAD_MUTEX_INITIALIZER;
char *pl_trim(const char *s);

static SignIn *signin_for(const char *name, double now) {
    char key[65];
    pl_hmac_sha256_hex(csrf_key, sizeof csrf_key, name, strlen(name), key);
    SignIn *vacant = NULL;
    for (size_t i = 0; i < sizeof signins / sizeof *signins; i++) {
        SignIn *entry = &signins[i];
        if (entry->expires > now && !strcmp(entry->key, key)) return entry;
        if (!vacant && entry->expires <= now) vacant = entry;
    }
    if (vacant) {
        memcpy(vacant->key, key, sizeof key);
        vacant->expires = now + 300;
        vacant->attempts = 0;
    }
    return vacant;
}

static void signin_log(const char *name, const char *result) {
    char stamp[32], address[INET_ADDRSTRLEN] = "", account[255];
    time_t seconds = time(NULL);
    struct tm utc;
    gmtime_r(&seconds, &utc);
    strftime(stamp, sizeof stamp, "%Y-%m-%dT%H:%M:%SZ", &utc);
    inet_ntop(AF_INET, &rq->address, address, sizeof address);
    size_t n = strlen(name);
    if (n >= sizeof account) {
        n = sizeof account - 1;
        while (n && ((unsigned char)name[n] & 0xc0) == 0x80) n--;
    }
    memcpy(account, name, n);
    account[n] = 0;
    Buf log = {0};
    buf_puts(&log, "{\"event\":\"signin\",\"time\":");
    json_text(&log, stamp);
    buf_puts(&log, ",\"account\":");
    json_text(&log, account);
    buf_puts(&log, ",\"address\":");
    json_text(&log, address);
    buf_puts(&log, ",\"result\":");
    json_text(&log, result);
    buf_putc(&log, '}');
    fprintf(stderr, "%s\n", log.p);
}

int32_t pl_signin_allowed(const char *name) {
    const char *account = pl_lower(pl_trim(name));
    pthread_mutex_lock(&signin_lock);
    SignIn *entry = signin_for(account, monotonic_seconds());
    int ok = entry && entry->attempts < 5;
    if (ok) entry->attempts++;
    pthread_mutex_unlock(&signin_lock);
    if (!ok) signin_log(account, "locked");
    return ok;
}

void pl_signin_result(const char *name, _Bool success) {
    const char *account = pl_lower(pl_trim(name));
    if (success) {
        pthread_mutex_lock(&signin_lock);
        SignIn *entry = signin_for(account, monotonic_seconds());
        if (entry) entry->expires = 0;
        pthread_mutex_unlock(&signin_lock);
    }
    signin_log(account, success ? "success" : "failure");
}

static void close_connection(int fd, SSL *ssl) {
    if (ssl) {
        fcntl(fd, F_SETFL, O_NONBLOCK);
        pl_tls.shutdown(ssl);
        pl_tls.free(ssl);
    }
    close(fd);
    __atomic_sub_fetch(&active_connections, 1, __ATOMIC_RELAXED);
}

static void on_reply(const char *text) {
    if (replies++) buf_putc(&page, '\n');
    buf_puts(&page, text);
}

static void stop_accepting(int signum) {
    (void)signum;
    int saved = errno;
    ssize_t ignored = write(stop_pipe[1], "x", 1);
    (void)ignored;
    errno = saved;
}

void pl_web_start(int n, const char **names, const char **descs) {
    pl_users_setup(n, names, descs);
    pl_reply_hook = on_reply;
    pl_form_token = current_token;
    pl_page_nonce = current_nonce;
    pl_random_bytes(csrf_key, sizeof csrf_key);
    const char *format = getenv("PLAIN_LOG_FORMAT"), *level = getenv("PLAIN_LOG_LEVEL");
    log_format = format && !strcmp(format, "json");
    if (level)
        for (int i = 0; i < 5; i++) if (!strcmp(level, level_names[i])) log_level = i;
    metrics_token = getenv("PLAIN_METRICS_TOKEN");
    if (pipe(stop_pipe) || fcntl(stop_pipe[1], F_SETFL, O_NONBLOCK) < 0)
        pl_fail_kind("site", "I couldn't set up the site's shutdown signal.");
    fcntl(stop_pipe[0], F_SETFD, FD_CLOEXEC);
    fcntl(stop_pipe[1], F_SETFD, FD_CLOEXEC);
    struct sigaction stop = {0};
    stop.sa_handler = stop_accepting;
    sigemptyset(&stop.sa_mask);
    sigaction(SIGTERM, &stop, NULL);
    sigaction(SIGINT, &stop, NULL);
    const char *p = getenv("PORT"), *e = getenv("PLAIN_WEB_EXIT_AFTER");
    left = e ? atoi(e) : 0;
    loopback_only = left > 0;
    const char *dev_key = getenv("PLAIN_DEV_CSRF_KEY");
    if (dev_key) {
        if (left <= 0 || strlen(dev_key) != 64)
            pl_fail_kind("site", "The development session key requires a loopback server and 64 hexadecimal digits.");
        for (size_t i = 0; i < 64; i++) {
            if (hex_session((unsigned char)dev_key[i]) < 0)
                pl_fail_kind("site", "The development session key requires a loopback server and 64 hexadecimal digits.");
        }
        pl_shared_web_key(dev_key, 0);
    }
    server = socket(AF_INET, SOCK_STREAM, 0);
    fcntl(server, F_SETFD, FD_CLOEXEC);
    int one = 1;
    setsockopt(server, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    struct sockaddr_in a = {0};
    a.sin_family = AF_INET;
    a.sin_port = htons(p && *p ? atoi(p) : 8080);
    a.sin_addr.s_addr = htonl(left ? INADDR_LOOPBACK : INADDR_ANY);
    if (bind(server, (struct sockaddr *)&a, sizeof a) || listen(server, 64)) {
        fprintf(stderr, "I can't open port %d for the site. Is something else using it?\n", ntohs(a.sin_port));
        exit(1);
    }
    socklen_t len = sizeof a;
    getsockname(server, (struct sockaddr *)&a, &len);
    snprintf(default_origin, sizeof default_origin, "https://localhost:%d", ntohs(a.sin_port));
#ifdef PL_IGNORE_SIGPIPE
    signal(SIGPIPE, SIG_IGN);
#else
    if (tls_context) signal(SIGPIPE, SIG_IGN);
#endif
    fprintf(stderr, "The site is running at %s://localhost:%d\n", tls_context ? "https" : "http", ntohs(a.sin_port));
}

static void send_all(int fd, SSL *ssl, const char *s, size_t n) {
    while (n) {
        ssize_t w = ssl ? pl_tls.write(ssl, s, (int)n) : send(fd, s, n, MSG_NOSIGNAL);
        if (w < 0 && errno == EINTR && (!ssl || pl_tls.error(ssl, (int)w) == 5)) continue;
        if (w <= 0) return;
        s += w, n -= (size_t)w;
    }
}

/* recv, again when the collector's signal cut it short (a socket with a time limit is not restarted by itself) */
static ssize_t receive(int fd, SSL *ssl, char *into, size_t n) {
    ssize_t got;
    do got = ssl ? pl_tls.read(ssl, into, (int)n) : recv(fd, into, n, 0);
    while (got < 0 && errno == EINTR && (!ssl || pl_tls.error(ssl, (int)got) == 5));
    return got;
}

static void refuse_connection(int fd, SSL *ssl, const char *status_line, const char *extra) {
    char reply[256];
    int n = snprintf(reply, sizeof reply, "HTTP/1.1 %s\r\nContent-Length: 0\r\nConnection: close\r\n%s\r\n",
                     status_line, extra);
    send_all(fd, ssl, reply, (size_t)n);
    close_connection(fd, ssl);
}

static int within_rate(uint32_t address) {
    static struct Bucket { uint32_t address; double at, tokens; } buckets[1024];
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    double now = t.tv_sec + t.tv_nsec / 1e9;
    pthread_mutex_lock(&mu);
    size_t oldest = 0, i;
    for (i = 0; i < 1024; i++) {
        if (buckets[i].at && buckets[i].address == address) break;
        if (buckets[i].at < buckets[oldest].at) oldest = i;
    }
    if (i == 1024) {
        i = oldest;
        buckets[i] = (struct Bucket){address, now, 120};
    }
    struct Bucket *b = &buckets[i];
    b->tokens = fmin(120, b->tokens + fmax(0, now - b->at) * 30);
    b->at = now;
    int ok = b->tokens >= 1;
    if (ok) b->tokens -= 1;
    pthread_mutex_unlock(&mu);
    return ok;
}

static void redirect_to_https(int fd, const char *request, double started) {
    const char *target = strchr(request, ' ');
    const char *end = target ? strchr(++target, ' ') : NULL;
    size_t n = end ? (size_t)(end - target) : 0;
    int safe = n > 0 && target[0] == '/' && (n == 1 || target[1] != '/');
    for (size_t i = 0; i < n && safe; i++)
        if ((unsigned char)target[i] < 33 || (unsigned char)target[i] > 126) safe = 0;
    Buf reply = {0};
    buf_puts(&reply, "HTTP/1.1 308 Permanent Redirect\r\nLocation: ");
    buf_puts(&reply, redirect_origin ? redirect_origin : default_origin);
    buf_put(&reply, safe ? target : "/", safe ? n : 1);
    buf_puts(&reply, "\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
    char verb[17] = "", destination[514];
    if (target && (size_t)(target - request - 1) < sizeof verb)
        memcpy(verb, request, (size_t)(target - request - 1));
    size_t copy = safe ? (n < sizeof destination - 1 ? n : sizeof destination - 1) : 1;
    memcpy(destination, safe ? target : "/", copy);
    destination[copy] = 0;
    record_request(verb, destination, 308, 0, started);
    send_all(fd, NULL, reply.p, reply.n);
    close_connection(fd, NULL);
}

/* a whole request: the head, and as much body as Content-Length says (a visitor gets 15 seconds) */
static void read_request(Arrived *a) {
    struct timeval limit = {15, 0};
    setsockopt(a->fd, SOL_SOCKET, SO_RCVTIMEO, &limit, sizeof limit);
    setsockopt(a->fd, SOL_SOCKET, SO_SNDTIMEO, &limit, sizeof limit);
    if (tls_context) {
        unsigned char first;
        ssize_t n;
        do n = recv(a->fd, &first, 1, MSG_PEEK);
        while (n < 0 && errno == EINTR);
        if (n <= 0) {
            close_connection(a->fd, NULL);
            GC_FREE(a);
            return;
        }
        if (first == 0x16) {
            a->ssl = pl_tls.new_connection(tls_context);
            int ok = a->ssl && pl_tls.set_fd(a->ssl, a->fd);
            if (ok) {
                do ok = pl_tls.accept(a->ssl);
                while (ok < 0 && errno == EINTR && pl_tls.error(a->ssl, ok) == 5);
            }
            if (ok != 1) {
                close_connection(a->fd, a->ssl);
                GC_FREE(a);
                return;
            }
        }
    }
    if (!within_rate(a->address)) {
        record_request("", "", 429, 0, a->started);
        refuse_connection(a->fd, a->ssl, "429 Too Many Requests", "Retry-After: 1\r\n");
        GC_FREE(a);
        return;
    }
    char chunk[8192];
    char *end = NULL;
    while (!end && a->data.n < 65536) {
        ssize_t got = receive(a->fd, a->ssl, chunk, sizeof chunk);
        if (got <= 0) break;
        buf_put(&a->data, chunk, (size_t)got);
        end = strstr(a->data.p, "\r\n\r\n");
    }
    if (!end) {
        if (a->data.n >= 65536) {
            record_request("", "", 431, 0, a->started);
            refuse_connection(a->fd, a->ssl, "431 Request Header Fields Too Large", "");
        }
        else close_connection(a->fd, a->ssl);
        GC_FREE(a);
        return;
    }
    size_t head = (size_t)(end - a->data.p) + 4, want = 0;
    if (tls_context && !a->ssl && head <= 65536) {
        redirect_to_https(a->fd, a->data.p, a->started);
        GC_FREE(a);
        return;
    }
    int length = 0, invalid = 0;
    for (char *p = a->data.p; p < end; p = strstr(p, "\r\n") + 2) {
        if (!strncasecmp(p, "Transfer-Encoding:", 18)) invalid = 1;
        if (!strncasecmp(p, "Content-Length:", 15)) {
            if (++length != 1) invalid = 1;
            const char *v = p + 15;
            while (*v == ' ' || *v == '\t') v++;
            char *tail;
            want = strtoul(v, &tail, 10);
            if (*v < '0' || *v > '9') invalid = 1;
            while (*tail == ' ' || *tail == '\t') tail++;
            if (*tail != '\r') invalid = 1;
        }
        if (!strstr(p, "\r\n")) break;
    }
    if (head > 65536 || invalid || want > MAX_BODY) {
        record_request("", "", invalid ? 400 : head > 65536 ? 431 : 413, 0, a->started);
        refuse_connection(a->fd, a->ssl, invalid ? "400 Bad Request" : head > 65536 ?
                          "431 Request Header Fields Too Large" : "413 Content Too Large", "");
        GC_FREE(a);
        return;
    }
    while (a->data.n - head < want) {
        ssize_t got = receive(a->fd, a->ssl, chunk, sizeof chunk);
        if (got <= 0) break;
        buf_put(&a->data, chunk, (size_t)got);
    }
    if (a->data.n - head < want) {
        close_connection(a->fd, a->ssl);
        GC_FREE(a);
        return;
    }
    pthread_mutex_lock(&mu);
    if (last_arrived) last_arrived->next = a;
    else first_arrived = a;
    last_arrived = a;
    pthread_cond_signal(&arrived_cv);
    pthread_mutex_unlock(&mu);
}

static void *receive_request(void *arg) {
    read_request(arg);
    pthread_mutex_lock(&mu);
    reading--;
    if (stopped) pthread_cond_broadcast(&arrived_cv);
    pthread_mutex_unlock(&mu);
    return NULL;
}

static void accept_loop(void) {
    struct pollfd ready[] = {{stop_pipe[0], POLLIN, 0}, {server, POLLIN, 0}};
    for (;;) {
        int n = poll(ready, 2, -1);
        if (n < 0 && errno == EINTR) continue;
        if (n < 0 || ready[0].revents || !(ready[1].revents & POLLIN)) break;
        struct sockaddr_in addr;
        socklen_t len = sizeof addr;
        int fd = accept(server, (struct sockaddr *)&addr, &len);
        if (fd < 0) continue;
        fcntl(fd, F_SETFD, FD_CLOEXEC);
        if (__atomic_add_fetch(&active_connections, 1, __ATOMIC_RELAXED) > 256) {
            close_connection(fd, NULL);
            continue;
        }
        Arrived *a = GC_MALLOC_UNCOLLECTABLE(sizeof *a);
        a->fd = fd;
        a->address = addr.sin_addr.s_addr;
        a->started = monotonic_seconds();
        pthread_mutex_lock(&mu);
        reading++;
        pthread_mutex_unlock(&mu);
        pthread_t t;
        if (pthread_create(&t, NULL, receive_request, a) == 0) pthread_detach(t);
        else {
            close_connection(fd, NULL);
            GC_FREE(a);
            pthread_mutex_lock(&mu);
            reading--;
            pthread_mutex_unlock(&mu);
        }
    }
    close(server);
    pthread_mutex_lock(&mu);
    stopped = 1;
    pthread_cond_broadcast(&arrived_cv);
    pthread_cond_broadcast(&stop_cv);
    pthread_mutex_unlock(&mu);
}

typedef struct {
    int fd;
    SSL *ssl;
    Buf head;
    char *body;
    size_t n;
} Answer;

static void *send_answer(void *arg) {
    Answer *w = arg;
    send_all(w->fd, w->ssl, w->head.p, w->head.n);
    send_all(w->fd, w->ssl, w->body, w->n);
    close_connection(w->fd, w->ssl);
    GC_FREE(w);
    pthread_mutex_lock(&mu);
    sending--;
    pthread_cond_broadcast(&sent_cv);
    pthread_mutex_unlock(&mu);
    return NULL;
}

static const char *content_type(const char *body) {
    while (*body == ' ' || *body == '\t' || *body == '\r' || *body == '\n') body++;
    if (*body == '<') return "text/html; charset=utf-8";
    if (*body == '{' || *body == '[') return "application/json";
    return "text/plain; charset=utf-8";
}

static const char api_json_type[] = "application/json; charset=utf-8";
#define PL_WS_OIDC_CONFIGURED() ws_oidc_configured()
static int ws_oidc_configured(void);
#include "websocket_room.h"

char *pl_link_digest(const char *token);
char *pl_link_stage(const char *token) {
    if (rq) rq->account_link_referrer = 1;
    return pl_link_digest(token);
}

/* A stateless diff of the already-authorized normal screen. No separate rendering or data route. */
static int fragment_hash(const char *text, size_t len, char out[65]) {
    const char key[] = "plain-live-fragment-v1";
    pl_hmac_sha256_hex(key, sizeof key - 1, text, len, out);
    return 1;
}

static int fragment_token(const char *text) {
    for (size_t i = 0; i < 64; i++) {
        char c = text[i];
        if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) return 0;
    }
    return 1;
}

static const char *fragment_response(const char *body, int *partial) {
    if (!rq->fragment_page || strcmp(method, "GET") || status != 200 || file_body ||
        page.n > 1024 * 1024 || strncmp(body, "<!DOCTYPE html>", 15)) return body;
    const char start[] = "<div data-plain-fragment=\"";
    const char end[] = "</div><!--plain-fragment-end-->";
    struct Piece { char name[25], hash[65]; const char *value; size_t len; int changed; } pieces[8];
    Buf shell = {0}, normalized = {0}, manifest = {0};
    const char *cursor = body, *first;
    size_t count = 0;
    while ((first = strstr(cursor, start))) {
        if (count == 8) return body;
        const char *name = first + sizeof start - 1;
        const char *name_end = strstr(name, "\">");
        if (!name_end || name_end == name || name_end - name > 24 || *name < 'a' || *name > 'z') return body;
        struct Piece *p = &pieces[count];
        for (const char *c = name; c < name_end; c++)
            if (!((*c >= 'a' && *c <= 'z') || (*c >= '0' && *c <= '9') || *c == '-')) return body;
        memcpy(p->name, name, (size_t)(name_end - name));
        p->name[name_end - name] = 0;
        for (size_t i = 0; i < count; i++) if (!strcmp(p->name, pieces[i].name)) return body;
        p->value = name_end + 2;
        const char *stop = strstr(p->value, end), *nested = strstr(p->value, start);
        if (!stop || stop - p->value > 16384 || (nested && nested < stop)) return body;
        p->len = (size_t)(stop - p->value);
        fragment_hash(p->value, p->len, p->hash);
        buf_put(&shell, cursor, (size_t)(p->value - cursor));
        buf_puts(&shell, end);
        cursor = stop + sizeof end - 1;
        count++;
    }
    if (!count) return body;
    buf_puts(&shell, cursor);
    const char *body_tag = strstr(shell.p, "</head><body class=\"");
    const char *live = body_tag ? strstr(body_tag, " data-live=\"") : NULL;
    if (!live) return body;
    live += strlen(" data-live=\"");
    const char *last = live;
    while (*last >= '0' && *last <= '9') last++;
    if (*last != '"' || last == live || last - live >= 32) return body;
    char version[32];
    memcpy(version, live, (size_t)(last - live));
    version[last - live] = 0;
    memmove((char *)live, last, strlen(last) + 1);
    char nonce_attr[64];
    snprintf(nonce_attr, sizeof nonce_attr, " nonce=\"%s\"", rq->nonce);
    const char *scan = shell.p, *match;
    while ((match = strstr(scan, nonce_attr))) {
        buf_put(&normalized, scan, (size_t)(match - scan));
        buf_puts(&normalized, " nonce=\"\"");
        scan = match + strlen(nonce_attr);
    }
    buf_puts(&normalized, scan);
    char snapshot[65];
    fragment_hash(normalized.p, normalized.n, snapshot);
    buf_puts(&manifest, snapshot);
    for (size_t i = 0; i < count; i++) {
        buf_putc(&manifest, ';');
        buf_puts(&manifest, pieces[i].name);
        buf_putc(&manifest, '=');
        buf_puts(&manifest, pieces[i].hash);
    }
    const char *seen = pl_request_header("X-Plain-Fragments");
    int usable = strlen(seen) <= 800 && strlen(seen) >= 65 && !memcmp(seen, snapshot, 64);
    if (usable) {
        seen += 64;
        for (size_t i = 0; i < count; i++) {
            struct Piece *p = &pieces[i];
            size_t size = strlen(p->name);
            if (*seen != ';' || strncmp(seen + 1, p->name, size) || seen[size + 1] != '=') { usable = 0; break; }
            seen += size + 2;
            if (strlen(seen) < 64 || !fragment_token(seen)) { usable = 0; break; }
            p->changed = memcmp(seen, p->hash, 64) != 0;
            seen += 64;
        }
        if (*seen) usable = 0;
    }
    Buf response = {0};
    if (usable) {
        buf_puts(&response, "{\"version\":");
        json_text(&response, version);
        buf_puts(&response, ",\"manifest\":");
        json_text(&response, manifest.p);
        buf_puts(&response, ",\"changes\":[");
        int sent = 0;
        for (size_t i = 0; i < count; i++) if (pieces[i].changed) {
            if (sent++) buf_putc(&response, ',');
            struct Piece *p = &pieces[i];
            char *value = pl_alloc_text(p->len + 1);
            memcpy(value, p->value, p->len);
            value[p->len] = 0;
            buf_puts(&response, "{\"id\":");
            json_text(&response, p->name);
            buf_puts(&response, ",\"hash\":");
            json_text(&response, p->hash);
            buf_puts(&response, ",\"html\":");
            json_text(&response, value);
            buf_putc(&response, '}');
        }
        buf_puts(&response, "]}");
        *partial = 1;
        return response.p;
    }
    const char *footer = strstr(cursor, "</body>");
    if (!footer) return body;
    buf_put(&response, body, (size_t)(footer - body));
    buf_puts(&response, "<template data-plain-manifest=\"");
    buf_puts(&response, manifest.p);
    buf_puts(&response, "\"></template>");
    buf_puts(&response, footer);
    return response.p;
}

static void respond(void) {
    if (client < 0) return;
    int partial = 0;
    const char *body = fragment_response(page.p ? page.p : "", &partial);
    const char *reason = status == 200 ? "OK" : status == 201 ? "Created" : status == 202 ? "Accepted" : status == 204 ? "No Content" :
                         status == 303 ? "See Other" : status == 304 ? "Not Modified" : status == 404 ? "Not Found" :
                         status == 400 ? "Bad Request" : status == 403 ? "Forbidden" : status == 405 ? "Method Not Allowed" :
                         status == 409 ? "Conflict" : status == 413 ? "Content Too Large" : status == 415 ? "Unsupported Media Type" :
                         status == 500 ? "Internal Server Error" : status == 503 ? "Service Unavailable" : "Response";
    Answer *w = GC_MALLOC_UNCOLLECTABLE(sizeof *w);
    w->fd = client;
    w->ssl = rq->ssl;
    Buf h = {0};
    char line[160];
    snprintf(line, sizeof line, "HTTP/1.1 %d %s\r\n", status, reason);
    buf_puts(&h, line);
    buf_puts(&h, "Cache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\n");
    buf_puts(&h, (rq->oidc_response || rq->account_link_referrer) ? "Referrer-Policy: no-referrer\r\n" :
             "Referrer-Policy: strict-origin-when-cross-origin\r\n");
    buf_puts(&h, "X-Frame-Options: DENY\r\n"
                 "Permissions-Policy: camera=(), microphone=(), geolocation=()\r\n"
                 "Content-Security-Policy: default-src 'self'; object-src 'none'; base-uri 'self'; "
                 "frame-ancestors 'none'; form-action 'self'; img-src 'self' https: data:; script-src 'self' 'nonce-");
    buf_puts(&h, rq->nonce);
    buf_puts(&h, "'; style-src 'self' 'nonce-");
    buf_puts(&h, rq->nonce);
    buf_puts(&h, "'; style-src-attr 'unsafe-inline'\r\nX-Plain-CSRF: ");
    buf_puts(&h, rq->token);
    buf_puts(&h, "\r\n");
    if (rq->ssl) buf_puts(&h, "Strict-Transport-Security: max-age=31536000\r\n");
    if (cookie) {
        buf_puts(&h, "Set-Cookie: plain_id=");
        buf_puts(&h, cookie);
        buf_puts(&h, rq->ssl ? "; Path=/; HttpOnly; SameSite=Lax; Secure\r\n" : "; Path=/; HttpOnly; SameSite=Lax\r\n");
    }
    if (rq->allow) { buf_puts(&h, "Allow: "); buf_puts(&h, rq->allow); buf_puts(&h, "\r\n"); }
    if (status == 303 || (status == 201 && location)) {
        buf_puts(&h, "Location: ");
        buf_puts(&h, location);
        buf_puts(&h, "\r\n");
    }
    if (status != 303) {
        buf_puts(&h, "Content-Type: ");
        buf_puts(&h, partial ? "application/vnd.plain.fragments+json" : forced_type ? forced_type : status != 500 ? content_type(body) : "text/plain; charset=utf-8");
        buf_puts(&h, "\r\n");
    }
    int no_body = status == 204 || status == 303 || status == 304;
    size_t n = no_body ? 0 : file_body ? file_len : strlen(body);
    snprintf(line, sizeof line, "Content-Length: %zu\r\nConnection: close\r\n\r\n", n);
    buf_puts(&h, line);
    w->head = h;
    w->body = no_body ? pl_strdup("") : file_body ? file_body : pl_strdup(body);
    w->n = n;
    pthread_mutex_lock(&mu);
    sending++;
    pthread_mutex_unlock(&mu);
    pthread_t t;
    if (pthread_create(&t, NULL, send_answer, w) == 0) pthread_detach(t);
    else send_answer(w);
    client = -1;
}

/* under mu: to every open page; one that is gone is let go, one that is slow misses this (the next has the count) */
static void live_send(const char *msg) {
    size_t n = strlen(msg);
    for (int i = 0; i < nwatchers;) {
        Watcher wire = watchers[i];
        ssize_t w = wire.ssl ? pl_tls.write(wire.ssl, msg, (int)n) :
                               send(wire.fd, msg, n, MSG_NOSIGNAL | MSG_DONTWAIT);
        if (w == (ssize_t)n || (!wire.ssl && w < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR))) {
            i++;
            continue;
        }
        close_connection(wire.fd, wire.ssl);
        watchers[i] = watchers[--nwatchers];
    }
}

static void live_tell(void) {
    char msg[48];
    pthread_mutex_lock(&mu);
    snprintf(msg, sizeof msg, "data: %lld\n\n", (long long)__atomic_load_n(&live_version, __ATOMIC_SEQ_CST));
    live_send(msg);
    pthread_mutex_unlock(&mu);
}

/* a word every 20 seconds keeps the connections open through proxies, and finds the pages that were closed */
static void *live_pings(void *unused) {
    (void)unused;
    int shared = shared_mode(), ticks = 0;
    for (;;) {
        struct timespec t;
        clock_gettime(CLOCK_REALTIME, &t);
        t.tv_sec += shared ? 1 : 20;
        pthread_mutex_lock(&mu);
        while (!stopped && pthread_cond_timedwait(&stop_cv, &mu, &t) != ETIMEDOUT) {}
        if (!stopped && (!shared || ++ticks % 20 == 0)) live_send(": still here\n\n");
        int stop = stopped;
        pthread_mutex_unlock(&mu);
        if (stop) return NULL;
        if (shared) {
            int64_t epoch = pl_shared_live();
            if (epoch > __atomic_load_n(&live_version, __ATOMIC_SEQ_CST)) {
                set_live_at_least(epoch);
                live_tell();
            }
        }
    }
}

static void start_pings(void) {
    pthread_t t;
    if (pthread_create(&t, NULL, live_pings, NULL) == 0) pthread_detach(t);
}

/* GET /events: the connection stays open and hears the changes */
static void live_watch(void) {
    char head[320];
    snprintf(head, sizeof head,
             "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nCache-Control: no-cache\r\nX-Accel-Buffering: no\r\n"
             "%s\r\nretry: 2000\n\ndata: %lld\n\n",
             rq->ssl ? "Strict-Transport-Security: max-age=31536000\r\n" : "",
             (long long)__atomic_load_n(&live_version, __ATOMIC_SEQ_CST));
    send_all(client, rq->ssl, head, strlen(head));
    if (rq->ssl) fcntl(client, F_SETFL, O_NONBLOCK);
    static pthread_once_t once = PTHREAD_ONCE_INIT;
    pthread_once(&once, start_pings);
    pthread_mutex_lock(&mu);
    if (nwatchers == watchers_room) {
        watchers_room = watchers_room ? 2 * watchers_room : 16;
        watchers = realloc(watchers, (size_t)watchers_room * sizeof *watchers);
    }
    watchers[nwatchers++] = (Watcher){client, rq->ssl};
    pthread_mutex_unlock(&mu);
    client = -1;
    handled = 1;
}

/* Wait for the next request that has fully arrived and read it: its method, address, form fields and visitor. */
static int take_request(void) {
    for (;;) {
        pthread_mutex_lock(&mu);
        while (!first_arrived && (!stopped || reading)) pthread_cond_wait(&arrived_cv, &mu);
        Arrived *a = first_arrived;
        if (!a) {
            pthread_mutex_unlock(&mu);
            return 0;
        }
        first_arrived = a->next;
        if (!first_arrived) last_arrived = NULL;
        pthread_mutex_unlock(&mu);
        client = a->fd;
        rq->ssl = a->ssl;
        rq->address = a->address;
        rq->started = a->started;
        rq->rule_line = 0;
        rq->visitor_zone = NULL;
        req = a->data;
        GC_FREE(a);
        char *end = strstr(req.p, "\r\n\r\n");
        size_t head = (size_t)(end - req.p) + 4, want = 0;
        for (char *p = req.p; p < end; p = strstr(p, "\r\n") + 2) {
            if (!strncasecmp(p, "Content-Length:", 15)) want = strtoul(p + 15, NULL, 10);
            if (!strstr(p, "\r\n")) break;
        }
        rq->headers_end = end;
        rq->raw_body = req.p + head;
        rq->raw_len = want;
        /* request line */
        char *sp = strchr(req.p, ' '), *sp2 = sp ? strchr(sp + 1, ' ') : NULL;
        if (!sp || !sp2) {
            close_connection(client, rq->ssl);
            client = -1;
            continue;
        }
        method = pl_alloc_text((size_t)(sp - req.p) + 1);
        memcpy(method, req.p, (size_t)(sp - req.p));
        method[sp - req.p] = 0;
        char *target = pl_alloc_text((size_t)(sp2 - sp));
        memcpy(target, sp + 1, (size_t)(sp2 - sp - 1));
        target[sp2 - sp - 1] = 0;
        char *q = strchr(target, '?');
        if (q) *q = 0;
        rq->raw_query = q ? q+1 : "";
        path = target;
        rq->strict_form_state = 0;
        rq->strict_form = NULL;
        nfields = 0;
        keys = vals = NULL;
        if (q) add_form(q + 1);
        memset(rq->uploads, 0, sizeof rq->uploads);
        rq->upload_count = 0;
        rq->bad_upload = 0;
        rq->oidc_response = 0;
        rq->submitted_token = "";
        rq->account_link_referrer = 0;
        rq->reading_form = 1;
        const char *media = uploads_enabled ? pl_request_header("Content-Type") : "";
        if (!strncasecmp(media, "multipart/form-data", 19)) rq->bad_upload = !parse_multipart(media);
        else add_form(upload_copy(rq->raw_body, want));
        rq->reading_form = 0;
        /* the visitor */
        long long id = 0;
        cookie = NULL;
        for (char *p = req.p; p && p < end; p = strstr(p, "\r\n") ? strstr(p, "\r\n") + 2 : NULL) {
            if (strncasecmp(p, "Cookie:", 7)) continue;
            char *c = strstr(p, "plain_id=");
            if (c && c < end) id = strtoll(c + 9, NULL, 10);
        }
        if (id <= 0) {
            pl_random_bytes(&id, sizeof id);              /* from the system's secure source: not guessable */
            id &= 0x3FFFFFFFFFFFFFFFLL;
            if (!id) id = 1;
            char tmp[32];
            snprintf(tmp, sizeof tmp, "%lld", id);
            cookie = pl_strdup(tmp);
        }
        pl_use_user(id);
        rq->visitor = id;
        make_token();
        unsigned char random[16];
        pl_random_bytes(random, sizeof random);
        for (size_t i = 0; i < sizeof random; i++) snprintf(rq->nonce + 2 * i, 3, "%02x", random[i]);
        page.n = 0;
        if (page.p) page.p[0] = 0;
        replies = 0, status = 200, handled = 0, location = NULL, forced_type = NULL;
        rq->live = 0;
        rq->allow = NULL;
        file_body = NULL, file_len = 0;
        rq->stripe = (int)((unsigned long long)id % 64);
        return 1;
    }
}

/* What the rule that matched may change, from the compiler: 0 nothing outside the request, 1 only the visitor's
   own values, 2 what visitors share. Only 2 holds the lock alone. */
void pl_rules_lock(int32_t kind) {
    rq->rule_line = pl_line;
    if (shared_mode()) return; /* the shared request already holds the write lock */
    if (kind == 2 || pl_debug_depth) {
        pthread_rwlock_wrlock(&rules_lock);
    } else pthread_rwlock_rdlock(&rules_lock);
    rq->lock = kind;
    if (kind == 2) ws_revoke(0,1); /* refresh account authority before any shared write */
}

static void (*rules)(void);

static int may_read_metrics(void) {
    if (!metrics_token || !*metrics_token) return (ntohl(rq->address) >> 24) == 127;
    const char *token = pl_request_header("Authorization");
    if (strncmp(token, "Bearer ", 7)) return 0;
    token += 7;
    size_t n = strlen(metrics_token);
    if (strlen(token) != n) return 0;
    unsigned char different = 0;
    for (size_t i = 0; i < n; i++) different |= (unsigned char)(token[i] ^ metrics_token[i]);
    return different == 0;
}

/* Native account-app preview: bounded authorization attempts, owned by one visitor.
   Authlib performs the OAuth exchange and OpenID verification in a short-lived helper. */
#define OIDC_START "/__plain_oidc/start"
#define OIDC_CALLBACK "/__plain_oidc/callback"
#define OIDC_SLOTS 512
static const char *oidc_source, *oidc_role;
static int ws_oidc_configured(void) { return oidc_source != NULL; }
static int oidc_email_slot, oidc_role_slot;
static pthread_mutex_t oidc_mu = PTHREAD_MUTEX_INITIALIZER;
typedef struct {
    long long visitor;
    double expires;
    char state[65], nonce[65], verifier[65];
} OidcAttempt;
static OidcAttempt oidc_pending[OIDC_SLOTS];

void *pl_user_slot(int k);
#ifdef PL_ACCOUNT_RUNTIME
int pl_account_app_call(const char *, char *, size_t);
int pl_account_app_configured(void);
int pl_account_app_from_environment(void);
const char *pl_account_signup_role(void);
#else
static int pl_account_app_call(const char *input, char *output, size_t capacity) {
    (void)input; (void)output; (void)capacity; return 0;
}
static int pl_account_app_configured(void) { return 0; }
static int pl_account_app_from_environment(void) { return 0; }
static const char *pl_account_signup_role(void) { return NULL; }
#endif
void pl_new_visit(void);
int32_t pl_web_is(const char *, const char *);
int32_t pl_web_csrf(void);
int32_t pl_body_form_valid(void);
char *pl_body_form_value(const char *);
static void oidc_random(char out[65]);

typedef struct {
    long long visitor;
    double until;
    char binding[65], grant[65];
} MfaVisit;

static int mfa_profile;
void pl_mfa_enable(void) {
    if (!pl_account_app_from_environment())
        pl_fail_kind("site", "The account authority configuration is incomplete.");
    mfa_profile = 1;
}
static MfaVisit mfa_visits[1024];
static pthread_mutex_t mfa_visits_mu = PTHREAD_MUTEX_INITIALIZER;

static int mfa_call(const char *op, const char *a, const char *b, const char *c, char *out, size_t size) {
    Buf frame = {0};
    buf_putc(&frame, '['); json_text(&frame, op);
    if (a) { buf_putc(&frame, ','); json_text(&frame, a); }
    if (b) { buf_putc(&frame, ','); json_text(&frame, b); }
    if (c) { buf_putc(&frame, ','); json_text(&frame, c); }
    buf_putc(&frame, ']');
    return pl_account_app_call(frame.p, out, size);
}

static J *mfa_success(J *root) {
    return root && root->type == J_ARR && root->len == 2 &&
        root->items[0]->type == J_STR && !strcmp(root->items[0]->s, "ok") ? root->items[1] : NULL;
}

static int mfa_read_grant(const char *response, char grant[65]) {
    J *root = jparse(response), *value = mfa_success(root);
    int ok = value && value->type == J_STR && strlen(value->s) == 64 &&
        strspn(value->s, "0123456789abcdef") == 64;
    if (ok) memcpy(grant, value->s, 65);
    jfree(root);
    return ok;
}

static MfaVisit *mfa_visit(long long current, int allocate) {
    MfaVisit *empty = NULL;
    double now = monotonic_seconds();
    for (size_t i = 0; i < sizeof mfa_visits / sizeof *mfa_visits; ++i) {
        MfaVisit *entry = &mfa_visits[i];
        if (entry->visitor && entry->until <= now) memset(entry, 0, sizeof *entry);
        if (entry->visitor == current) return entry;
        if (!entry->visitor && !empty) empty = entry;
    }
    return allocate ? empty : NULL;
}

static int mfa_current(long long visitor, char *response, size_t capacity) {
    pthread_mutex_lock(&mfa_visits_mu);
    MfaVisit *entry = mfa_visit(visitor, 0);
    int ok = entry && mfa_call("current", entry->grant, entry->binding, NULL, response, capacity);
    pthread_mutex_unlock(&mfa_visits_mu);
    return ok;
}

static int mfa_raw_assertion(const char *op, const MfaVisit *entry, const char *input,
                             char *result, size_t capacity) {
    if (strlen(input) > 32768) return 0;
    J *root = jparse(input);
    const char *end = jparse_end();
    int ok = root && root->type == J_OBJ && end && !*end;
    jfree(root);
    if (!ok) return 0;
    Buf frame = {0};
    buf_putc(&frame, '['); json_text(&frame, op);
    buf_putc(&frame, ','); json_text(&frame, entry->grant);
    buf_putc(&frame, ','); json_text(&frame, entry->binding);
    buf_putc(&frame, ','); buf_puts(&frame, input);
    buf_putc(&frame, ']');
    return pl_account_app_call(frame.p, result, capacity);
}

static int mfa_apply_grant(J *value, char grant[65]) {
    if (!value || value->type != J_STR || strlen(value->s) != 64 ||
        strspn(value->s, "0123456789abcdef") != 64) return 0;
    memcpy(grant, value->s, 65);
    return 1;
}

#include "account_factor_ui.h"

static void mfa_action(void) {
    const char *op = pl_body_form_value("operation");
    const char *input = pl_body_form_value("value");
    int start = !strcmp(op, "start-totp") || !strcmp(op, "start-key") || !strcmp(op, "challenge-key") || !strcmp(op, "list-keys");
    int choose = !strcmp(op, "begin-first");
    int pair = !strcmp(op, "finish-totp") || !strcmp(op, "finish-key") || !strcmp(op, "recover");
    int single = !strcmp(op, "verify-key") || !strcmp(op, "revoke-key");
    if (!(start || choose || pair || single)) { status = 400; return; }
    status = 403;
    pthread_mutex_lock(&mfa_visits_mu);
    MfaVisit *entry = mfa_visit(rq->visitor, 0);
    if (!entry) goto done;
    char result[16384];
    int replied;
    if (!strcmp(op, "finish-key") || !strcmp(op, "verify-key"))
        replied = mfa_raw_assertion(op, entry, input, result, sizeof result);
    else
        replied = mfa_call(op, entry->grant, entry->binding,
            !strcmp(op, "start-key") ? "Plain member" :
            pair || single ? input : NULL, result, sizeof result);
    if (!replied) { status = 503; goto done; }
    J *reply = jparse(result), *value = mfa_success(reply);
    if (start && value) {
        /* Only these explicitly public ceremony outputs contain no session grant. */
        forced_type = "application/json; charset=utf-8";
        status = 200;
        buf_puts(&page, result);
    } else if (value) {
        J *replacement = pair && value->type == J_ARR && value->len == 2 ? value->items[0] : value;
        if ((!pair || (value->type == J_ARR && value->len == 2)) && mfa_apply_grant(replacement, entry->grant)) {
            if (!choose) {
                pl_new_visit();
                entry->visitor = rq->visitor;
            }
            entry->until = monotonic_seconds() + 300;
            forced_type = "application/json; charset=utf-8";
            status = 200;
            buf_puts(&page, "{\"csrf\":"); json_text(&page, rq->token);
            if (pair && value->items[1]->type == J_STR) {
                buf_puts(&page, ",\"recovery\":"); json_text(&page, value->items[1]->s);
            }
            buf_putc(&page, '}');
        }
    }
    jfree(reply);
done:
    pthread_mutex_unlock(&mfa_visits_mu);
}

static int mfa_routes(void) {
    if (!mfa_profile) return 0;
    if (!rq->ssl && !loopback_only) { handled = 1; status = 403; return 1; }
    if (pl_web_is("GET", "/events")) { status = 404; return 1; }
    if (pl_web_is("POST", "/account-factor/action")) {
        if (!pl_web_csrf()) return 1;
        if (!pl_body_form_valid()) { status = 400; return 1; }
        mfa_action();
        return 1;
    }
    int signup = pl_web_is("POST", "/tap/create-account");
    int login = !signup && pl_web_is("POST", "/tap/sign-in");
    int logout = !signup && !login && pl_web_is("POST", "/tap/sign-out");
    int verify = !signup && !login && !logout && pl_web_is("POST", "/account-factor");
    if (!signup && !login && !logout && !verify) {
        if (pl_web_is("GET", "/account-factor")) {
            buf_puts(&page, "<form method=\"post\" action=\"/account-factor\"><input type=\"hidden\" name=\"_csrf\" value=\"");
            buf_puts(&page, rq->token);
            buf_puts(&page, "\"><label>Verification code <input name=\"code\" autocomplete=\"one-time-code\"></label><button>Verify</button></form>");
            buf_puts(&page, factor_controls);
            buf_puts(&page, "<script nonce=\"");
            buf_puts(&page, rq->nonce);
            buf_puts(&page, "\">");
            buf_puts(&page, factor_script);
            buf_puts(&page, "</script>");
            return 1;
        }
        return 0;
    }
    if (!pl_web_csrf()) return 1;
    if (!pl_body_form_valid()) { status = 400; return 1; }
    status = 403;
    pthread_mutex_lock(&mfa_visits_mu);
    MfaVisit *entry = mfa_visit(rq->visitor, login || signup);
    char result[4096];
    if (!entry) goto done;
    if (login || logout || signup) {
        if (entry->visitor)
            mfa_call("sign-out", entry->grant, entry->binding, NULL, result, sizeof result);
        memset(entry, 0, sizeof *entry);
    }
    if (login || signup) {
        const char *name = pl_lower(pl_trim(pl_body_form_value(signup ? "newemail" : "login")));
        const char *password = pl_body_form_value(signup ? "newpassword" : "password");
        if (!pl_signin_allowed(name)) goto done;
        if (signup) {
            const char *role = pl_account_signup_role();
            if (!role || !mfa_call("register", name, password, role, result, sizeof result)) goto done;
            J *reply = jparse(result);
            int registered = !!mfa_success(reply);
            jfree(reply);
            if (!registered) { pl_signin_result(name, 0); goto done; }
        }
        oidc_random(entry->binding);
        int ok = mfa_call("sign-in", name, password, entry->binding, result, sizeof result)
            && mfa_read_grant(result, entry->grant);
        pl_signin_result(name, ok);
        if (!ok) { memset(entry, 0, sizeof *entry); goto done; }
    }
    if (verify && (!mfa_call("verify-totp", entry->grant, entry->binding,
                              pl_body_form_value("code"), result, sizeof result)
                   || !mfa_read_grant(result, entry->grant))) goto done;
    pl_new_visit();
    if (logout) { location = "/"; status = 303; goto done; }
    entry->visitor = rq->visitor;
    entry->until = monotonic_seconds() + 300;
    int full = verify;
    if ((login || signup) && mfa_call("current", entry->grant, entry->binding, NULL, result, sizeof result)) {
        J *reply = jparse(result);
        full = !!mfa_success(reply);
        jfree(reply);
    }
    location = full ? "/" : "/account-factor";
    status = 303;
done:
    pthread_mutex_unlock(&mfa_visits_mu);
    return 1;
}


/* Invoked by the generated account guard after matching its real route. */
int64_t pl_mfa_refresh(int email_slot, int role_slot) {
    int64_t *email = pl_user_slot(email_slot);
    int64_t *role = pl_user_slot(role_slot);
    *email = *role = (intptr_t)"";
    char response[4096];
    if (!mfa_current(rq->visitor, response, sizeof response)) return 0;
    J *root = jparse(response);
    J *value = NULL;
    if (root && root->type == J_ARR && root->len == 2 &&
        root->items[0]->type == J_STR && !strcmp(root->items[0]->s, "ok"))
        value = root->items[1];
    int ok = value && value->type == J_ARR && value->len == 2 &&
        value->items[0]->type == J_STR && value->items[1]->type == J_STR &&
        *value->items[0]->s;
    if (ok) {
        *email = (intptr_t)pl_strdup(value->items[0]->s);
        *role = (intptr_t)pl_strdup(value->items[1]->s);
    }
    jfree(root);
    return ok;
}
double pl_user_oidc_until(void);
void pl_user_set_oidc_until(double until);
void pl_rules_lock(int kind);
void pl_new_visit(void);
void pl_redirect(const char *where);

#if defined(__linux__) && defined(__GLIBC_PREREQ)
#if __GLIBC_PREREQ(2,34)
#define PL_OIDC_NATIVE
#endif
#endif

void pl_enable_oidc(const char *source, int email_slot, int role_slot) {
#ifndef PL_OIDC_NATIVE
    fputs("Plain OIDC requires Linux with glibc 2.34 or newer.\n", stderr);
    exit(2);
#endif
    const char *role = getenv("PLAIN_OIDC_ROLE");
    if (!role || !*role || strlen(role) > 128 || strpbrk(role, "\r\n")) {
        fputs("Plain OIDC requires an explicit local role.\n", stderr);
        exit(2);
    }
    oidc_email_slot = email_slot;
    oidc_role_slot = role_slot;
    oidc_role = role;
    oidc_source = source;
}

static void oidc_random(char out[65]) {
    unsigned char rnd[32];
    const char hex[] = "0123456789abcdef";
    pl_random_bytes(rnd, sizeof rnd);
    for (size_t i = 0; i < sizeof rnd; ++i) {
        out[2*i] = hex[rnd[i] >> 4];
        out[2*i+1] = hex[rnd[i] & 15];
    }
    out[64] = 0;
}

static int oidc_attempt(OidcAttempt *a, const char *state) {
    int slot = -1, free_slot = -1, found = 0;
    double now = monotonic_seconds();
    pthread_mutex_lock(&oidc_mu);
    for (int i = 0; i < OIDC_SLOTS; ++i) {
        OidcAttempt *p = &oidc_pending[i];
        if (p->visitor && p->expires <= now) memset(p, 0, sizeof *p);
        if (p->visitor == rq->visitor) slot = i;
        if (!p->visitor && free_slot < 0) free_slot = i;
    }
    if (!state && (slot >= 0 || free_slot >= 0)) {
        if (slot < 0) slot = free_slot;
        *a = (OidcAttempt){ .visitor = rq->visitor, .expires = now + 300 };
        oidc_random(a->state); oidc_random(a->nonce); oidc_random(a->verifier);
        oidc_pending[slot] = *a;
        found = 1;
    } else if (state && slot >= 0 && pl_secret_eq(oidc_pending[slot].state, state)) {
        *a = oidc_pending[slot];
        memset(&oidc_pending[slot], 0, sizeof *a);
        found = 1;
    }
    pthread_mutex_unlock(&oidc_mu);
    return found;
}

static int oidc_helper(const OidcAttempt *a, const char *code, char out[4096]) {
#ifdef PL_OIDC_NATIVE
    int pair[2];
    if (socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, pair)) return 0;
    /* File actions assume the pair does not occupy the standard descriptors. */
    if (pair[0] < 3 || pair[1] < 3) { close(pair[0]); close(pair[1]); return 0; }
    posix_spawn_file_actions_t acts;
    if (posix_spawn_file_actions_init(&acts)) { close(pair[0]); close(pair[1]); return 0; }
    pid_t pid;
    char *const argv[] = { "python3", "-I", "-c", (char *)oidc_source, NULL };
    extern char **environ;
    int failed = posix_spawn_file_actions_adddup2(&acts, pair[1], 0)
        || posix_spawn_file_actions_adddup2(&acts, pair[1], 1)
        || posix_spawn_file_actions_addopen(&acts, 2, "/dev/null", O_WRONLY, 0)
        || posix_spawn_file_actions_addclosefrom_np(&acts, 3)
        || posix_spawn(&pid, "/usr/bin/python3", &acts, NULL, argv, environ);
    posix_spawn_file_actions_destroy(&acts);
    close(pair[1]);
    if (failed) { close(pair[0]); return 0; }
    char data[2304];
    int len = snprintf(data, sizeof data, "%s\n%s\n%s\n%s\n%s\n",
                       code ? "finish" : "start", a->state, a->nonce, a->verifier, code ? code : "");
    if (len < 0 || (size_t)len >= sizeof data ||
        send(pair[0], data, (size_t)len, MSG_NOSIGNAL) != len) failed = 1;
    shutdown(pair[0], SHUT_WR);
    const double until = monotonic_seconds() + 6;
    size_t used = 0;
    while (!failed) {
        int remaining = (int)((until - monotonic_seconds()) * 1000);
        struct pollfd p = { pair[0], POLLIN, 0 };
        if (remaining <= 0) { failed = 1; break; }
        int ready = poll(&p, 1, remaining);
        if (ready < 0 && errno == EINTR) continue;
        if (ready <= 0 || used == 4096) { failed = 1; break; }
        ssize_t n = read(pair[0], out + used, 4096 - used);
        if (n < 0 && errno == EINTR) continue;
        if (n < 0) { failed = 1; break; }
        if (!n) break;
        used += (size_t)n;
    }
    close(pair[0]);
    int st = 0;
    pid_t r;
    do {
        do { r = waitpid(pid, &st, WNOHANG); } while (r < 0 && errno == EINTR);
        if (r != 0 || failed || monotonic_seconds() >= until) break;
        struct timespec delay = {0, 1000000};
        nanosleep(&delay, NULL);
    } while (1);
    if (!r) {
        kill(pid, SIGKILL);
        while (waitpid(pid, &st, 0) < 0 && errno == EINTR) {}
        return 0;
    }
    if (failed || r != pid || !WIFEXITED(st) || WEXITSTATUS(st) || used < 2 || used > 4095 || out[used-1] != '\n') return 0;
    for (size_t i = 0; i + 1 < used; ++i)
        if ((unsigned char)out[i] < 33 || (unsigned char)out[i] > 126) return 0;
    out[used-1] = 0;
    return 1;
#else
    (void)a; (void)code; (void)out;
    return 0;
#endif
}

static const char *oidc_param(const char *name, int *count) {
    const char *v = NULL;
    *count = 0;
    for (int i = 0; i < nfields; ++i)
        if (!strcmp(keys[i], name)) { ++*count; v = vals[i]; }
    return v;
}

int32_t pl_oidc_current(void) {
    return oidc_source && pl_user_oidc_until() > 0;
}

static void oidc_clear_session(void) {
    *(int64_t *)pl_user_slot(oidc_email_slot) = (intptr_t)"";
    *(int64_t *)pl_user_slot(oidc_role_slot) = (intptr_t)"";
    pl_user_set_oidc_until(0);
}

static void oidc_expire_session(void) {
    if (!oidc_source) return;
    double until = pl_user_oidc_until();
    if (until > 0 && until <= monotonic_seconds()) oidc_clear_session();
}

static void serve_oidc(void) {
    handled = rq->oidc_response = 1;
    forced_type = "text/plain; charset=utf-8";
    if (strcmp(method, "GET")) { status = 405; return; }
    if (!rq->ssl && !loopback_only) { status = 403; return; }
    const char *email = (const char *)(intptr_t)*(int64_t *)pl_user_slot(oidc_email_slot);
    if (email && *email) { status = 409; return; }
    OidcAttempt a = {0};
    char result[4096];
    if (!strcmp(path, OIDC_START)) {
        if (oidc_attempt(&a, NULL) && oidc_helper(&a, NULL, result)) {
            pl_redirect(result);
            return;
        }
        if (a.visitor == rq->visitor) { OidcAttempt discard; oidc_attempt(&discard, a.state); }
        status = 503;
        buf_puts(&page, "Sign-in provider unavailable.");
        return;
    }
    int states, errors, codes;
    const char *state = oidc_param("state", &states);
    const char *code = oidc_param("code", &codes);
    oidc_param("error", &errors);
    if (states == 1 && state && strlen(state) == 64 && oidc_attempt(&a, state)
        && !errors && codes == 1 && code && *code && strlen(code) <= 2048 && !strpbrk(code, "\r\n")
        && oidc_helper(&a, code, result)) {
        pl_rules_lock(1);
        *(int64_t *)pl_user_slot(oidc_email_slot) = (intptr_t)pl_strdup(result);
        *(int64_t *)pl_user_slot(oidc_role_slot) = (intptr_t)pl_strdup(oidc_role);
        pl_new_visit();
        pl_user_set_oidc_until(monotonic_seconds() + 3600);
        pl_redirect("/");
        return;
    }
    status = 403;
    buf_puts(&page, "Sign-in was not completed.");
}

/* a rule thread: one request after another */
static void *rule_thread(void *file) {
    pl_thread_begin(file);
    rq = GC_MALLOC_UNCOLLECTABLE(sizeof *rq);
    client = -1;
    while (take_request()) {
        PlTrace trace = {0};
        if (pl_trace_enabled())
            pl_trace_begin(&trace, PL_TRACE_SERVER, pl_request_header("traceparent"));
        pthread_mutex_lock(&visitor_locks[rq->stripe]);
        oidc_expire_session();
        pthread_mutex_lock(&metrics_lock);
        rules_busy++;
        pthread_mutex_unlock(&metrics_lock);
        rq->lock = -1;
        if (oidc_source && (!strcmp(path, OIDC_START) || !strcmp(path, OIDC_CALLBACK))) {
            serve_oidc();
        } else if (pl_oidc_current() && !strcmp(method, "POST") &&
                    (!strcmp(path, "/tap/sign-in") || !strcmp(path, "/tap/create-account"))) {
            handled = 1;
            status = 409;
            buf_puts(&page, "Sign out before changing account.");
        } else if (!strcmp(method, "GET") && !strcmp(path, "/health")) {
            handled = 1;
            forced_type = "text/plain; charset=utf-8";
            status = !pl_databases_healthy || pl_databases_healthy() ? 200 : 503;
            buf_puts(&page, status == 200 ? "ok\n" : "Database unavailable.\n");
        } else if (!strcmp(method, "GET") && !strcmp(path, "/metrics")) {
            handled = 1;
            if (may_read_metrics()) {
                forced_type = "text/plain; version=0.0.4; charset=utf-8";
                show_metrics();
            } else {
                status = 404;
                buf_puts(&page, "Not found");
            }
        } else if (mfa_routes()) {
            /* Authored account routes use the trusted authority in the private profile. */
        } else if (rq->bad_upload) {
            handled = 1;
            status = 400;
            buf_puts(&page, "The file form could not be read.");
        } else if (uploads_enabled && !strcmp(method, "GET") && !strncmp(path, UPLOAD_PREFIX, sizeof(UPLOAD_PREFIX) - 1)) {
            serve_upload();
        } else if (is_app && !strcmp(method, "GET") && !strcmp(path, "/events")) live_watch();
        else if (shared_mode()) {
            pthread_rwlock_wrlock(&rules_lock);
            rq->lock = 2;
            char *initial_cookie = cookie;
            jmp_buf *jb = (jmp_buf *)pl_try_push();
            if (setjmp(*jb) == 0) {
                pl_shared_begin();
                pl_memory_shared_load();
                rules();
                int64_t prior = __atomic_load_n(&live_version, __ATOMIC_SEQ_CST);
                int64_t next = pl_memory_shared_commit(rq->live);
                rq->live = next > prior;
                set_live_at_least(next);
                pl_try_pop();
            } else {
                pl_shared_abort();
                cookie = initial_cookie;
                rq->live = 0;
                location = NULL;
                forced_type = NULL;
                pl_web_error();
            }
        } else {
            jmp_buf *jb = (jmp_buf *)pl_try_push();
            if (setjmp(*jb) == 0) {
                rules();
                pl_try_pop();
            } else pl_web_error();
        }
        int changed = rq->lock > 0;
        if (rq->lock >= 0) pthread_rwlock_unlock(&rules_lock);
        if (changed) {               /* the memory is saved whole, while no rule changes it */
            pthread_rwlock_wrlock(&rules_lock);
            pl_memory_save();
            pthread_rwlock_unlock(&rules_lock);
        }
        if (rq->live) live_tell();
        if (!handled) {              /* no rule answered: a file, or 404 */
            page.n = 0;
            if (page.p) page.p[0] = 0;
            app_files();
        }
        record_request(method, path, status, rq->rule_line, rq->started);
        pl_trace_end(&trace, status >= 400);
        pthread_mutex_lock(&metrics_lock);
        rules_busy--;
        pthread_mutex_unlock(&metrics_lock);
        respond();
        pthread_mutex_unlock(&visitor_locks[rq->stripe]);
        pthread_mutex_lock(&mu);
        if (left > 0 && --left == 0) stop_accepting(0);
        pthread_mutex_unlock(&mu);
    }
    GC_FREE(rq);
    rq = NULL;
    return NULL;
}

/* ── work on a schedule: "every 5 minutes", "at 03:00 every day", "every monday at 09:00" (UTC) ── */

typedef struct {
    int64_t every;      /* seconds between runs */
    int32_t at;         /* the second of the day it runs at, or -1 */
    int32_t weekday;    /* 0 Monday … 6 Sunday, or -1 */
    void (*work)(void);
} Job;
static Job *jobs;
static int njobs;
static const char *site_file;   /* the program's file, for what a failing job reports */

/* "every 5 minutes, …": kept until the site starts */
void pl_schedule(int64_t every, int32_t at, int32_t weekday, void (*work)(void)) {
    jobs = GC_REALLOC(jobs, (size_t)(njobs + 1) * sizeof *jobs);
    jobs[njobs++] = (Job){every, at, weekday, work};
}

/* the first time a job runs, after now (seconds since 1970, UTC) */
static double first_run(const Job *j, double now) {
    if (j->at < 0 && j->weekday < 0) return now + (double)j->every;
    int64_t day = (int64_t)now / 86400 * 86400, at = j->at < 0 ? 0 : j->at;
    double t = (double)(day + at);
    if (j->weekday >= 0) {
        int today = (int)(((int64_t)now / 86400 + 3) % 7);   /* 1970-01-01 was a Thursday: 3 */
        t += (double)((j->weekday - today + 7) % 7) * 86400;
        if (t <= now) t += 7 * 86400;
    } else if (t <= now) t += 86400;
    return t;
}

static void *job_thread(void *arg) {
    Job *j = arg;
    pl_thread_begin(site_file);
    rq = GC_MALLOC_UNCOLLECTABLE(sizeof *rq);   /* a job has no request: no visitor, nothing to answer */
    client = -1;
    method = path = (char *)"";
    struct timespec t;
    clock_gettime(CLOCK_REALTIME, &t);
    double next = first_run(j, (double)t.tv_sec + t.tv_nsec / 1e9);
    for (;;) {
        pthread_mutex_lock(&mu);
        struct timespec until = {(time_t)next, (long)((next - (double)(time_t)next) * 1e9)};
        while (!stopped && pthread_cond_timedwait(&stop_cv, &mu, &until) != ETIMEDOUT) {}
        int stop = stopped;
        pthread_mutex_unlock(&mu);
        if (stop) return NULL;
        pthread_rwlock_wrlock(&rules_lock);       /* a job runs alone, like a rule that changes what is shared */
        ws_revoke(0,1);
        pthread_mutex_lock(&mu);
        stop = stopped;
        pthread_mutex_unlock(&mu);
        if (stop) {
            pthread_rwlock_unlock(&rules_lock);
            GC_FREE(rq);
            rq = NULL;
            return NULL;
        }
        __atomic_add_fetch(&live_version, 1, __ATOMIC_SEQ_CST);
        jmp_buf *jb = (jmp_buf *)pl_try_push();
        if (setjmp(*jb) == 0) {
            j->work();
            pl_try_pop();
        } else {
            fprintf(stderr, "%s, line %d:\n%s\n", pl_file, pl_line, pl_error_text());
            pthread_mutex_lock(&metrics_lock);
            jobs_failed++;
            pthread_mutex_unlock(&metrics_lock);
        }
        pthread_mutex_lock(&metrics_lock);
        jobs_run++;
        pthread_mutex_unlock(&metrics_lock);
        pl_memory_save();
        pthread_rwlock_unlock(&rules_lock);
        live_tell();
        fflush(stdout);
        clock_gettime(CLOCK_REALTIME, &t);
        do next += (double)j->every;               /* a run that took too long skips the times it missed */
        while (next <= (double)t.tv_sec + t.tv_nsec / 1e9);
    }
}

/* Work on requests with as many rule threads as the computer has cores (PLAIN_WEB_THREADS to choose), until
   PLAIN_WEB_EXIT_AFTER requests were answered (for tests), or for ever. */
void pl_web_serve(void (*the_rules)(void)) {
    if (mfa_profile != !!pl_account_app_configured() ||
        (mfa_profile && (oidc_source || uploads_enabled || shared_mode())))
        pl_fail_kind("site", "The account authority profile and configuration must match.");
#ifdef PL_ACCOUNT_RUNTIME
    if (!pl_account_app_start())
        pl_fail_kind("site", "The account authority could not start.");
#endif
    rules = the_rules;
    pl_log_say = log_say;
    pthread_rwlockattr_t attr;
    pthread_rwlockattr_init(&attr);
#ifdef PTHREAD_RWLOCK_PREFER_WRITER_NONRECURSIVE_NP   /* a rule that changes what is shared is not kept waiting */
    pthread_rwlockattr_setkind_np(&attr, PTHREAD_RWLOCK_PREFER_WRITER_NONRECURSIVE_NP);
#endif
    pthread_rwlock_init(&rules_lock, &attr);
    for (int i = 0; i < 64; i++) pthread_mutex_init(&visitor_locks[i], NULL);
    const char *e = getenv("PLAIN_WEB_THREADS");
    long n = e && atoi(e) > 0 ? atoi(e) : sysconf(_SC_NPROCESSORS_ONLN);
    if (n < 2) n = 2;
    if (n > 64) n = 64;
    pthread_t threads[64];
    size_t workers = 0;
    for (long i = 0; i < n; i++)
        if (pthread_create(&threads[workers], NULL, rule_thread, (void *)pl_file) == 0) workers++;
    if (!workers) pl_fail_kind("site", "I couldn't start the site's rule threads.");
    site_file = pl_file;
    pthread_t *scheduled = GC_MALLOC_ATOMIC((size_t)njobs * sizeof *scheduled);
    size_t running = 0;
    for (int i = 0; i < njobs; i++)
        if (pthread_create(&scheduled[running], NULL, job_thread, &jobs[i]) == 0) running++;
    accept_loop();
    for (size_t i = 0; i < workers; i++) pthread_join(threads[i], NULL);
    for (size_t i = 0; i < running; i++) pthread_join(scheduled[i], NULL);
    ws_shutdown();
#ifdef PL_ACCOUNT_RUNTIME
    pl_account_app_stop();
#endif
    pthread_mutex_lock(&mu);
    while (sending) pthread_cond_wait(&sent_cv, &mu);
    for (int i = 0; i < nwatchers; i++) close_connection(watchers[i].fd, watchers[i].ssl);
    nwatchers = 0;
    pthread_mutex_unlock(&mu);
    pl_memory_save();
}

/* when someone opens "/notes/{id}" */
int32_t pl_web_is(const char *m, const char *pattern) {
    if (strcmp(m, method) && strcmp(m, "*")) return 0;
    const char *p = pattern, *x = path;
    while (*p == '/') p++;
    while (*x == '/') x++;
    char **nk = NULL, **nv = NULL;
    int n = 0;
    for (;;) {
        const char *pe = strchr(p, '/'), *xe = strchr(x, '/');
        size_t pn = pe ? (size_t)(pe - p) : strlen(p), xn = xe ? (size_t)(xe - x) : strlen(x);
        if (pn > 2 && p[0] == '{' && p[pn - 1] == '}') {
            if (!xn) return 0;
            char **k2 = GC_MALLOC((n + 1) * sizeof *k2), **v2 = GC_MALLOC((n + 1) * sizeof *v2);
            if (n) memcpy(k2, nk, n * sizeof *k2), memcpy(v2, nv, n * sizeof *v2);
            nk = k2, nv = v2;
            char *k = pl_alloc_text(pn - 1);
            memcpy(k, p + 1, pn - 2);
            k[pn - 2] = 0;
            nk[n] = k;
            nv[n++] = url_decode(x, xn, 0);
        } else if (pn != xn || strncmp(p, x, pn)) return 0;
        if (!pe && !xe) break;
        if (!pe || !xe) {
            /* a trailing slash on one side only */
            const char *rest = pe ? pe + 1 : xe + 1;
            if (*rest) return 0;
            break;
        }
        p = pe + 1, x = xe + 1;
    }
    for (int i = 0; i < n; i++) add_field(nk[i], nv[i]);
    handled = 1;
    return 1;
}

/* The opted-in address form consumes only canonical URL-encoded body pairs.
   Parse once per request; do not mutate the older merged form table. */
static int valid_body_utf8(const unsigned char *p) {
    while (*p) {
        unsigned a = *p++, lo = 0x80, hi = 0xbf, n;
        if (a < 0x80) continue;
        if (a >= 0xc2 && a <= 0xdf) n = 1;
        else if (a >= 0xe0 && a <= 0xef) {
            n = 2;
            if (a == 0xe0) lo = 0xa0;
            if (a == 0xed) hi = 0x9f;
        } else if (a >= 0xf0 && a <= 0xf4) {
            n = 3;
            if (a == 0xf0) lo = 0x90;
            if (a == 0xf4) hi = 0x8f;
        } else return 0;
        if (*p < lo || *p > hi) return 0;
        p++;
        for (; n > 1; n--, p++)
            if (*p < 0x80 || *p > 0xbf) return 0;
    }
    return 1;
}

int pl_body_form_valid(void) {
    if (rq->strict_form_state) return rq->strict_form_state > 0;
    rq->strict_form_state = -1;
    const char *media = pl_request_header("Content-Type");
    size_t ml = strcspn(media, ";");
    const char *wanted = "application/x-www-form-urlencoded";
    if (ml != strlen(wanted) || strncasecmp(media, wanted, ml) || strcmp(method, "POST") || rq->raw_len > 65536)
        return 0;
    const char *s = rq->raw_body, *end = s + rq->raw_len;
    if (memchr(s, 0, rq->raw_len)) return 0;
    List *pairs = pl_list_new();
    while (s < end) {
        const char *stop = memchr(s, '&', end - s);
        if (!stop) stop = end;
        const char *eq = memchr(s, '=', stop - s);
        if (!eq || eq == s || pairs->len >= 256) return 0;
        for (const char *q = s; q < stop; q++) {
            if (*q != '%') continue;
            if (stop - q < 3 || hex(q[1]) < 0 || hex(q[2]) < 0 || (q[1] == '0' && q[2] == '0'))
                return 0;
            q += 2;
        }
        char *k = url_decode(s, eq - s, 1);
        char *v = url_decode(eq + 1, stop - eq - 1, 1);
        if (!valid_body_utf8((const unsigned char *)v)) return 0;
        for (const char *q = k; *q; q++)
            if (!((*q >= 'a' && *q <= 'z') || (*q >= 'A' && *q <= 'Z') || (*q >= '0' && *q <= '9')) && *q != '-' && *q != '_' && *q != '.' && *q != '%' && *q != '|' && *q != '~')
                return 0;
        for (int64_t i = 0; i < pairs->len; i += 2)
            if (!strcmp(k, (const char *)(intptr_t)pairs->items[i])) return 0;
        pl_list_add(pairs, (int64_t)(intptr_t)k);
        pl_list_add(pairs, (int64_t)(intptr_t)v);
        if (stop == end) break;
        if (stop + 1 == end) return 0;
        s = stop + 1;
    }
    rq->strict_form = pairs;
    rq->strict_form_state = 1;
    return 1;
}

static const char *body_field(const char *name) {
    if (!pl_body_form_valid()) return NULL;
    List *pairs = rq->strict_form;
    for (int64_t i = 0; i < pairs->len; i += 2)
        if (!strcmp(name, (const char *)(intptr_t)pairs->items[i]))
            return (const char *)(intptr_t)pairs->items[i + 1];
    return NULL;
}

int pl_body_form_has(const char *name) { return body_field(name) != NULL; }
char *pl_body_form_value(const char *name) { return pl_strdup(nz(body_field(name))); }

char *pl_form_value(const char *name) {
    for (int i = 0; i < nfields; i++)
        if (!strcmp(keys[i], nz(name))) return vals[i];
    return pl_strdup("");
}

char *pl_form_choice(const char *name, List *options) {
    for (int i = 0; i < nfields; i++) {
        if (strcmp(keys[i], name)) continue;
        for (int64_t k = 0; k < options->len; k++)
            if (!strcmp(vals[i], nz((const char *)(intptr_t)options->items[k]))) return vals[i];
        pl_fail_kind("form", "The selected value is not one of the offered choices.");
    }
    return pl_strdup("");
}

char *pl_request_path(void) { return pl_strdup(path); }

char *pl_request_body(void) {
    char *body = pl_alloc_text(rq->raw_len + 1);
    memcpy(body, rq->raw_body, rq->raw_len);
    body[rq->raw_len] = 0;
    return body;
}

char *pl_request_header(const char *name) {
    size_t n = strlen(name);
    const char *value = NULL;
    size_t length = 0;
    if (!n) return pl_strdup("");
    const char *line = strstr(req.p, "\r\n");
    while (line && line < rq->headers_end) {
        line += 2;
        const char *end = strstr(line, "\r\n");
        if (!end) break;
        if ((size_t)(end - line) > n && line[n] == ':' && !strncasecmp(line, name, n)) {
            if (value) return pl_strdup("");
            value = line + n + 1;
            while (value < end && (*value == ' ' || *value == '\t')) value++;
            const char *last = end;
            while (last > value && (last[-1] == ' ' || last[-1] == '\t')) last--;
            length = (size_t)(last - value);
        }
        line = end;
    }
    if (!value) return pl_strdup("");
    char *out = pl_alloc_text(length + 1);
    memcpy(out, value, length);
    out[length] = 0;
    return out;
}

const char *pl_visitor_zone(void) {
    if (!rq) return "UTC";
    if (rq->visitor_zone) return rq->visitor_zone;
    const char *p = pl_request_header("Cookie");
    char name[201] = "";
    int found = 0;
    while (*p) {
        p += strspn(p, " \t;");
        size_t n = strcspn(p, ";");
        if (n >= 9 && !strncmp(p, "plain_tz=", 9)) {
            if (++found > 1) break;
            size_t length = n - 9;
            while (length && (p[8 + length] == ' ' || p[8 + length] == '\t')) length--;
            if (length < sizeof name) {
                memcpy(name, p + 9, length);
                name[length] = 0;
            }
        }
        p += n;
    }
    rq->visitor_zone = found == 1 && pl_valid_visitor_zone(name) ? pl_strdup(name) : "UTC";
    return rq->visitor_zone;
}

static int32_t verified_post(int ok) {
    if (ok && rq->lock == 2) {
        if (!shared_mode()) __atomic_add_fetch(&live_version, 1, __ATOMIC_SEQ_CST);
        rq->live = 1;
    }
    return ok;
}

int32_t pl_web_signature(const char *name, const char *key) {
    return verified_post(pl_hmac_sha256_matches(key, rq->raw_body, rq->raw_len, pl_request_header(name)));
}

int32_t pl_web_csrf(void) {
    const char *header = pl_request_header("X-Plain-CSRF");
    return verified_post(pl_secret_eq(*header ? header : rq->submitted_token, rq->token));
}

void pl_web_status(int64_t code) { status = (int)code; location = NULL; }

void pl_redirect(const char *where) { location = pl_strdup(where); status = 303; }

/* start a new visit (after signing in or out): the visitor's values move to a new cookie, so a cookie someone saw
   or set before is worth nothing */
void pl_new_visit(void) {
    ws_revoke(rq->visitor,0);
    long long id = 0;
    while (id <= 0) {
        pl_random_bytes(&id, sizeof id);
        id &= 0x3FFFFFFFFFFFFFFFLL;
    }
    if (pl_oidc_current()) oidc_clear_session();
    pl_move_user(id);
    rq->visitor = id;
    make_token();
    char tmp[32];
    snprintf(tmp, sizeof tmp, "%lld", id);
    cookie = pl_strdup(tmp);
}

/* a rule failed: tell the visitor, keep serving */
void pl_web_error(void) {
    handled = 1;
    if (!strcmp(pl_error_kind(), "upload") || !strcmp(pl_error_kind(), "form")) {
        status = 400;
        page.n = 0;
        buf_puts(&page, pl_error_text());
        return;
    }
    status = 500;
    fprintf(stderr, "%s, line %d:\n%s\n", pl_file, pl_line, pl_error_text());
    page.n = 0;
    buf_puts(&page, "Something went wrong: ");
    buf_puts(&page, pl_error_text());
}

/* ── apps: how the parts of a screen are drawn (values.py: app_piece, byte for byte the same) ── */

static const char APP_CSS[] =
    ":root{--system:system-ui,-apple-system,\"Segoe UI\",Roboto,\"Helvetica Neue\",sans-serif;--font:var(--system);--se"
    "rif:ui-serif,\"Iowan Old Style\",\"Palatino Linotype\",Georgia,serif;--mono:ui-monospace,\"SF Mono\",\"JetBrains Mono"
    "\",Menlo,Consolas,monospace;--rounded:ui-rounded,\"SF Pro Rounded\",Nunito,var(--system);--text-xs:12px;--text-s:"
    "14px;--text-m:16px;--text-l:20px;--text-xl:28px;--text-2xl:34px;--space-1:4px;--space-2:8px;--space-3:12px;--s"
    "pace-4:16px;--space-5:20px;--space-6:24px;--space-8:32px;--space-10:40px;--space-12:48px;--radius-s:10px;--rad"
    "ius-m:14px;--radius-l:18px;--radius-full:999px;--shadow-1:0 1px 2px rgba(0,0,0,.06);--shadow-2:0 10px 30px rgb"
    "a(0,0,0,.22);--ease:cubic-bezier(.2,.8,.2,1);--fast:120ms;--slow:240ms;--sidebar:248px;--content:1040px;--colu"
    "mn:560px;--field:520px}*{box-sizing:border-box}body{margin:0;font:var(--text-m)/1.5 var(--font);background:var"
    "(--bg);color:var(--fg);-webkit-font-smoothing:antialiased;text-rendering:optimizeLegibility}body.dark{--bg:#0b"
    "0b0d;--fg:#f4f4f5;--muted:#a1a1aa;--card:#17171b;--line:#2a2a30;--soft:#1f1f24;--danger:#f87171;color-scheme:d"
    "ark}body.light{--bg:#f5f6f8;--fg:#111827;--muted:#676d7b;--card:#ffffff;--line:#e5e7eb;--soft:#eef0f3;--danger"
    ":#d32424;color-scheme:light}main{max-width:var(--column);margin:0 auto;padding:28px 18px 104px}h1{font-size:va"
    "r(--text-xl);line-height:1.2;margin:var(--space-1) 0 var(--space-5);letter-spacing:-.01em}h2{font-size:13px;te"
    "xt-transform:uppercase;letter-spacing:.08em;color:var(--muted);margin:28px 0 10px}p{margin:0 0 var(--space-3)}"
    ".card,.stat,.ring{background:var(--card);border:1px solid var(--line);border-radius:var(--radius-l);box-shadow"
    ":var(--shadow-1)}.card{padding:14px var(--space-4);margin:0 0 10px;display:flex;flex-wrap:wrap;gap:2px 14px;al"
    "ign-items:baseline}.card strong{flex:1 1 100%;font-size:17px}.card span{color:var(--muted);font-size:var(--tex"
    "t-s)}.card span:last-child:not(:nth-child(2)){margin-left:auto;color:var(--accent-text,var(--accent));font-wei"
    "ght:600}a.link-card{color:inherit;text-decoration:none;transition:border-color var(--fast) var(--ease),transfo"
    "rm var(--fast) var(--ease)}a.link-card:hover{border-color:color-mix(in srgb,var(--accent) 45%,var(--line))}a.l"
    "ink-card:active{transform:scale(.99)}.ring{display:flex;flex-wrap:wrap;align-items:center;gap:14px 22px;paddin"
    "g:18px var(--space-5);margin:0 0 var(--space-3);min-width:0}.ring>div{min-width:0}.ring svg{width:116px;height"
    ":116px;transform:rotate(-90deg);flex:none}.ring circle{fill:none;stroke-width:12}.ring .track{stroke:var(--lin"
    "e)}.ring .done{stroke:var(--accent);stroke-linecap:round}.ring b{display:block;font-size:32px;line-height:1.1}"
    ".ring small{color:var(--muted);font-size:15px}.ring span{display:block;color:var(--muted);font-size:var(--text"
    "-s);margin-top:6px}.stat{display:flex;justify-content:space-between;align-items:baseline;gap:var(--space-3);pa"
    "dding:14px var(--space-4);margin:0 0 10px}.stat span{color:var(--muted)}.stat b{font-size:var(--text-l);text-a"
    "lign:right;font-variant-numeric:tabular-nums}label{display:block;color:var(--muted);font-size:var(--text-s);ma"
    "rgin:0 0 14px}input,select{display:block;width:100%;margin-top:6px;padding:13px 14px;font:inherit;color:var(--"
    "fg);background:var(--card);border:1px solid var(--line);border-radius:var(--radius-m);outline:none;appearance:"
    "none;transition:border-color var(--fast) var(--ease),box-shadow var(--fast) var(--ease)}select{padding-right:4"
    "0px;background-repeat:no-repeat;background-size:5px 5px;background-image:linear-gradient(45deg,transparent 50%"
    ",var(--muted) 50%),linear-gradient(135deg,var(--muted) 50%,transparent 50%);background-position:calc(100% - 21"
    "px) 52%,calc(100% - 16px) 52%}.problem{display:block;max-width:var(--field);margin:-8px 0 14px;color:var(--dan"
    "ger);font-size:var(--text-s);font-weight:500}.problem:empty{display:none}input[aria-invalid=true],input[aria-i"
    "nvalid=true]:focus{border-color:var(--danger);box-shadow:0 0 0 3px color-mix(in srgb,var(--danger) 18%,transpa"
    "rent);outline-color:var(--danger)}input:focus,select:focus{border-color:var(--accent);box-shadow:0 0 0 3px col"
    "or-mix(in srgb,var(--accent) 25%,transparent)}button{display:block;width:100%;margin:10px 0 14px;padding:15px;"
    "font:inherit;font-weight:650;color:var(--ink);background:var(--accent-fill,var(--accent));border:0;border-radi"
    "us:var(--radius-l);cursor:pointer;transition:transform var(--fast) var(--ease),filter var(--fast) var(--ease)}"
    "button:hover{filter:brightness(1.06)}button:active{transform:scale(.99)}button.danger{color:var(--danger);back"
    "ground:transparent;box-shadow:inset 0 0 0 1px color-mix(in srgb,var(--danger) 55%,transparent)}button.danger:h"
    "over{filter:none;background:color-mix(in srgb,var(--danger) 10%,transparent)}:focus-visible{outline:2px solid "
    "var(--accent-text,var(--accent));outline-offset:2px}img{max-width:100%;border-radius:var(--radius-l);display:b"
    "lock;margin:0 0 var(--space-3)}a.link{display:inline-block;color:var(--accent-text,var(--accent));margin:0 0 v"
    "ar(--space-3)}.popup{position:fixed;left:50%;top:var(--space-4);transform:translateX(-50%);background:var(--ac"
    "cent-fill,var(--accent));color:var(--ink);padding:10px 18px;border-radius:var(--radius-full);font-weight:600;b"
    "ox-shadow:var(--shadow-2);animation:popup 3.5s forwards;z-index:3;white-space:nowrap}@keyframes popup{0%,85%{o"
    "pacity:1}100%{opacity:0;visibility:hidden}}@view-transition{navigation:auto}main{view-transition-name:screen}."
    "popup{view-transition-name:popup}::view-transition-old(screen){animation:screen-out 90ms var(--ease) both}::vi"
    "ew-transition-new(screen){animation:screen-in 220ms var(--ease) both}@keyframes screen-out{to{opacity:0}}@keyf"
    "rames screen-in{from{opacity:0;transform:translateY(8px)}}.loading{position:fixed;top:0;left:0;right:0;height:"
    "3px;z-index:9;pointer-events:none;opacity:0;transition:opacity 240ms var(--ease) 160ms}.loading.on{opacity:1;t"
    "ransition-delay:0s}.loading i{display:block;height:100%;background:var(--accent);transform:scaleX(0);transform"
    "-origin:0 50%;transition:transform 150ms linear;box-shadow:0 0 10px color-mix(in srgb,var(--accent) 60%,transp"
    "arent)}body[aria-busy=true]{cursor:progress}main[tabindex=\"-1\"]:focus,h1[tabindex=\"-1\"]:focus{outline:none}nav"
    ".bar{position:fixed;left:0;right:0;bottom:0;z-index:2;display:flex;justify-content:center;gap:var(--space-1);b"
    "ackground:var(--card);border-top:1px solid var(--line);padding:8px 8px calc(8px + env(safe-area-inset-bottom))"
    "}nav.bar .brand{display:none}nav.bar a{flex:1;max-width:180px;text-align:center;padding:10px 4px;color:var(--m"
    "uted);text-decoration:none;font-size:var(--text-s);border-radius:var(--radius-s);transition:background var(--f"
    "ast) var(--ease),color var(--fast) var(--ease)}nav.bar a{display:flex;flex-direction:column;align-items:center"
    ";justify-content:center;gap:3px}nav.bar a:hover{color:var(--fg)}nav.bar a.here{color:var(--accent-text,var(--a"
    "ccent));font-weight:650;background:var(--bg)}.icon{width:1.15em;height:1.15em;flex:none;vertical-align:-.2em;f"
    "ill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}h1>.icon,h2>.icon,.card"
    " strong>.icon,.stat span>.icon,a.link>.icon{color:var(--accent);margin-right:.42em}h1>.icon{width:1em;height:1"
    "em;vertical-align:-.12em}h2>.icon{width:15px;height:15px;vertical-align:-3px;stroke-width:2.25}.card>.icon{col"
    "or:var(--accent);align-self:center}.stat span>.icon{width:18px;height:18px;vertical-align:-4px}button>.icon{wi"
    "dth:18px;height:18px;vertical-align:-4px;margin-right:8px}nav.bar .icon{width:22px;height:22px;vertical-align:"
    "0}.empty{display:flex;flex-direction:column;align-items:center;gap:6px;text-align:center;color:var(--muted);pa"
    "dding:36px var(--space-5);margin:0 0 var(--space-3);border-radius:var(--radius-l);border:1.5px dashed color-mi"
    "x(in srgb,var(--muted) 38%,transparent)}.empty h2{display:flex;flex-direction:column;align-items:center;gap:14"
    "px;margin:0;color:var(--fg);font-size:17px;font-weight:650;letter-spacing:-.01em;text-transform:none}.empty h2"
    ">.icon{width:22px;height:22px;margin:0;padding:13px;box-sizing:content-box;border-radius:50%;stroke-width:2;ba"
    "ckground:color-mix(in srgb,var(--accent) 13%,transparent)}.empty p{margin:0;max-width:42ch}.empty button,.empt"
    "y a.link{width:auto;min-width:0;margin:12px 0 0;padding:11px 22px}.empty a.link{padding:0}.tabs{margin:0 0 var"
    "(--space-3)}.tablist{display:flex;gap:2px;margin:0 0 var(--space-4);border-bottom:1px solid var(--line);overfl"
    "ow-x:auto;scrollbar-width:none}.tablist button{width:auto;min-width:0;margin:0 0 -1px;padding:10px 14px;border"
    "-radius:0;background:none;color:var(--muted);font-weight:600;white-space:nowrap;border-bottom:2px solid transp"
    "arent;transition:color var(--fast) var(--ease),border-color var(--fast) var(--ease)}.tablist button:hover{colo"
    "r:var(--fg);filter:none}.tablist button:active{transform:none}.tablist button[aria-selected=true]{color:var(--"
    "fg);border-bottom-color:var(--accent)}.panel:focus-visible{outline-offset:6px;border-radius:4px}.fold{backgrou"
    "nd:var(--card);border:1px solid var(--line);border-radius:var(--radius-l);box-shadow:var(--shadow-1);margin:0 "
    "0 var(--space-3)}.fold summary{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:"
    "14px var(--space-4);font-weight:650;cursor:pointer;list-style:none;border-radius:inherit}.fold summary::-webki"
    "t-details-marker{display:none}.fold summary::after{content:\"\";width:7px;height:7px;margin-right:4px;border:sol"
    "id var(--muted);border-width:0 2px 2px 0;transform:translateY(-2px) rotate(45deg);transition:transform var(--f"
    "ast) var(--ease)}.fold[open] summary::after{transform:translateY(2px) rotate(-135deg)}.fold-body{padding:2px v"
    "ar(--space-4) var(--space-4)}.fold-body>:last-child{margin-bottom:0}dialog.dialog{width:min(520px,calc(100vw -"
    " 32px));max-height:calc(100vh - 64px);padding:var(--space-5);color:var(--fg);background:var(--card);border:1px"
    " solid var(--line);border-radius:var(--radius-l);box-shadow:var(--shadow-2)}dialog.dialog[open]{animation:rise"
    " var(--fast) var(--ease)}dialog.dialog::backdrop{background:rgb(0 0 0 / .45);backdrop-filter:blur(2px)}@keyfra"
    "mes rise{from{opacity:0;transform:translateY(10px) scale(.98)}}dialog.dialog header{display:flex;align-items:c"
    "enter;justify-content:space-between;gap:12px;margin:0 0 var(--space-4)}dialog.dialog header h2{margin:0;color:"
    "var(--fg);font-size:18px;letter-spacing:-.01em;text-transform:none}dialog .close{display:grid;place-items:cent"
    "er;width:36px;height:36px;min-width:0;margin:0 -8px 0 0;padding:0;color:var(--muted);background:transparent;bo"
    "rder-radius:var(--radius-m)}dialog .close:hover{color:var(--fg);background:var(--soft);filter:none}dialog .clo"
    "se .icon{width:18px;height:18px;vertical-align:0}dialog.ask{width:min(420px,calc(100vw - 32px))}dialog.ask p{m"
    "argin:0 0 var(--space-5);font-size:var(--text-m);line-height:1.5}.actions{display:flex;justify-content:flex-en"
    "d;gap:10px}.actions button{width:auto;min-width:0;margin:0;padding:11px 20px}.actions .quiet{color:var(--fg);b"
    "ackground:var(--soft)}@media (max-width:599px){dialog.dialog{width:100%;max-width:100%;margin:auto 0 0;border-"
    "radius:var(--radius-l) var(--radius-l) 0 0}.actions button{flex:1}}.badge{--b:var(--muted);display:inline-flex"
    ";align-items:center;gap:6px;padding:2px 10px 2px 8px;border-radius:var(--radius-full);font-size:13px;font-weig"
    "ht:600;line-height:20px;white-space:nowrap;color:var(--bt,color-mix(in srgb,var(--b) 72%,var(--fg)));backgroun"
    "d:color-mix(in srgb,var(--b) 16%,transparent)}.badge::before{content:\"\";width:6px;height:6px;border-radius:50%"
    ";background:var(--b)}.card .badge{align-self:center}form>.badge,.row>.badge,.cols>.badge,.panel>.badge,.fold-b"
    "ody>.badge,dialog>.badge{margin:0 0 var(--space-4)}.table{margin:0 0 var(--space-4)}.table .search{margin:0 0 "
    "var(--space-3);max-width:320px}.table .scroll{overflow-x:auto;background:var(--card);border:1px solid var(--li"
    "ne);border-radius:var(--radius-l);box-shadow:var(--shadow-1)}.table table{width:100%;border-collapse:collapse;"
    "font-size:15px}.table th,.table td{padding:12px var(--space-4);text-align:left;white-space:nowrap}.table th{bo"
    "rder-bottom:1px solid var(--line);background:var(--soft);position:sticky;top:0}.table th button{all:unset;curs"
    "or:pointer;font-size:var(--text-xs);font-weight:600;letter-spacing:.06em;text-transform:uppercase;color:var(--"
    "muted)}.table th button:focus-visible{outline:2px solid var(--accent-text,var(--accent));outline-offset:4px;bo"
    "rder-radius:4px}.table th[aria-sort] button{color:var(--fg)}.table th[aria-sort=ascending] button::after{conte"
    "nt:\" \\2191\"}.table th[aria-sort=descending] button::after{content:\" \\2193\"}.table td{border-bottom:1px solid v"
    "ar(--line)}.table tbody tr:last-child td{border-bottom:0}.table tbody tr:hover td{background:var(--soft)}.tabl"
    "e tr.opens-row{position:relative;cursor:pointer}.table .row-link{color:inherit;font-weight:600;text-decoration"
    ":none}.table .row-link::after{content:\"\";position:absolute;inset:0}.table .row-link:focus-visible{outline:0}.t"
    "able tr.opens-row:has(.row-link:focus-visible) td{background:var(--soft)}.table tr.opens-row:has(.row-link:foc"
    "us-visible) td:first-child{box-shadow:inset 3px 0 0 var(--accent)}.table .num{text-align:right;font-variant-nu"
    "meric:tabular-nums}.table .none{color:var(--muted);padding:var(--space-3) var(--space-4)}body.light{--c1:#257d"
    "e0;--c2:#f47230;--c3:#00b894;--c4:#f2a600;--c5:#ee7fac;--c6:#008a17;--c7:#6a4ce2;--c8:#ec4647}body.dark{--c1:#"
    "338ced;--c2:#e76624;--c3:#00a888;--c4:#d28e05;--c5:#e24d8b;--c6:#0aac23;--c7:#9887ef;--c8:#eb6263}.c1{--c:var("
    "--c1)}.c2{--c:var(--c2)}.c3{--c:var(--c3)}.c4{--c:var(--c4)}.c5{--c:var(--c5)}.c6{--c:var(--c6)}.c7{--c:var(--"
    "c7)}.c8{--c:var(--c8)}.chart{margin:0 0 var(--space-4);padding:var(--space-5);background:var(--card);border:1p"
    "x solid var(--line);border-radius:var(--radius-l);box-shadow:var(--shadow-1);font-size:var(--text-s)}.chart fi"
    "gcaption{margin:0 0 var(--space-4);font-size:15px;font-weight:650;color:var(--fg)}.chart-none{margin:0;padding"
    ":var(--space-6) 0;text-align:center;color:var(--muted)}.bars{display:grid;grid-template-columns:fit-content(40"
    "%) minmax(0,1fr) max-content;gap:10px 14px;align-items:center}.bars>div{display:contents}.bars span:first-chil"
    "d{color:var(--muted);overflow-wrap:anywhere}.bars .track{display:flex;height:14px;border-left:1px solid var(--"
    "line)}.bars i{display:block;background:var(--accent);border-radius:0 4px 4px 0}.bars b{font-weight:600;text-al"
    "ign:right;font-variant-numeric:tabular-nums}.line .plot{position:relative;height:200px;margin-top:var(--space-"
    "4)}.line svg{display:block;width:100%;height:100%;overflow:visible}.line line{stroke:var(--line);stroke-width:"
    "1;vector-effect:non-scaling-stroke}.line polyline{fill:none;stroke:var(--accent);stroke-width:2;stroke-linejoi"
    "n:round;stroke-linecap:round;vector-effect:non-scaling-stroke}.line .area{fill:var(--accent);opacity:.1}.marks"
    "{position:absolute;inset:0}.tick{position:absolute;left:0;transform:translateY(-100%);padding-bottom:2px;font-"
    "size:var(--text-xs);line-height:1.3;color:var(--muted);font-variant-numeric:tabular-nums}.end,.hit i{position:"
    "absolute;width:10px;height:10px;margin:-5px 0 0 -5px;border-radius:50%;background:var(--accent);box-shadow:0 0"
    " 0 2px var(--card)}.hit{position:absolute;top:0;bottom:0;transform:translateX(-50%)}.hit::before{content:\"\";po"
    "sition:absolute;left:50%;top:0;bottom:0;border-left:1px solid var(--muted);opacity:.5}.hit i{left:50%;top:var("
    "--y);z-index:1}.hit::before,.hit i,.tip{display:none}.hit:hover::before,.hit:hover i,.hit:hover .tip{display:b"
    "lock}.tip{position:absolute;left:50%;top:var(--y);z-index:2;transform:translate(-50%,calc(-100% - 12px));paddi"
    "ng:5px 10px;border-radius:var(--radius-s);background:var(--fg);color:var(--bg);font-size:var(--text-xs);white-"
    "space:nowrap;pointer-events:none;box-shadow:var(--shadow-2)}.end + .hit .tip{transform:translate(-12px,calc(-1"
    "00% - 12px))}.hit:last-child .tip{transform:translate(calc(-100% + 12px),calc(-100% - 12px))}.xs{position:rela"
    "tive;height:18px;margin-top:var(--space-2);font-size:var(--text-xs);color:var(--muted)}.xs span{position:absol"
    "ute;top:0;transform:translateX(-50%);white-space:nowrap}.xs span:first-child:not(:last-child){transform:none}."
    "xs span:last-child:not(:first-child){transform:translateX(-100%)}.sr{position:absolute;width:1px;height:1px;ov"
    "erflow:hidden;clip-path:inset(50%);white-space:nowrap}.pie{display:flex;flex-wrap:wrap;align-items:center;just"
    "ify-content:center;gap:var(--space-4) var(--space-8)}.donut{position:relative;width:148px;height:148px;flex:no"
    "ne}.donut svg{width:100%;height:100%;transform:rotate(-90deg)}.donut circle{fill:none;stroke:var(--c);stroke-w"
    "idth:6}.total{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:"
    "center;padding:0 30px;text-align:center;line-height:1.2}.total b{font-size:17px;font-weight:650}.total small{c"
    "olor:var(--muted);font-size:var(--text-xs);margin-top:2px}.legend{flex:1 1 220px;max-width:420px;display:grid;"
    "gap:var(--space-2);margin:0;padding:0;list-style:none}.legend li{display:grid;grid-template-columns:10px minma"
    "x(0,1fr) auto 3.2em;gap:10px;align-items:center}.legend i{width:10px;height:10px;border-radius:3px;background:"
    "var(--c)}.legend span{overflow-wrap:anywhere}.legend b{font-weight:600;font-variant-numeric:tabular-nums}.lege"
    "nd small{color:var(--muted);text-align:right;font-variant-numeric:tabular-nums}body.cards-glass{background:rad"
    "ial-gradient(60rem 40rem at 0% -10%,color-mix(in srgb,var(--accent) 28%,transparent),transparent 70%),radial-g"
    "radient(50rem 40rem at 100% 0%,color-mix(in srgb,var(--accent) 10%,transparent),transparent 70%),var(--bg);bac"
    "kground-attachment:fixed}.cards-glass .card,.cards-glass .stat,.cards-glass .ring,.cards-glass .chart,.cards-g"
    "lass .table .scroll,.cards-glass .fold,.cards-glass nav.bar,.cards-glass input,.cards-glass select{background-"
    "color:color-mix(in srgb,var(--card) 58%,transparent);border-color:color-mix(in srgb,var(--fg) 11%,transparent)"
    ";-webkit-backdrop-filter:blur(20px) saturate(1.5);backdrop-filter:blur(20px) saturate(1.5)}.cards-glass .table"
    " th{background:color-mix(in srgb,var(--soft) 50%,transparent)}.cards-outlined .card,.cards-outlined .stat,.car"
    "ds-outlined .ring,.cards-outlined .chart,.cards-outlined .table .scroll,.cards-outlined .fold{background:trans"
    "parent;box-shadow:none}.cards-flat .card,.cards-flat .stat,.cards-flat .ring,.cards-flat .chart,.cards-flat .t"
    "able .scroll,.cards-flat .fold{background:var(--soft);border-color:transparent;box-shadow:none}body.sharp{--ra"
    "dius-s:4px;--radius-m:6px;--radius-l:8px}.compact main{padding-top:20px}.compact h1{margin-bottom:var(--space-"
    "3)}.compact h2{margin:20px 0 8px}.compact .card,.compact .stat{padding:10px max(0px,var(--space-4) - 2px);marg"
    "in-bottom:8px}.compact .ring,.compact .chart{padding:var(--space-3) var(--space-4)}.compact .table th,.compact"
    " .table td{padding:8px max(0px,var(--space-4) - 4px)}.compact input,.compact select{padding:9px 12px}.compact "
    "label{margin-bottom:10px}.compact button{padding-top:10px;padding-bottom:10px}.compact .row{gap:var(--space-2)"
    "}.compact .cols{gap:var(--plain-gap,var(--space-2))}.spacious h2{margin:40px 0 14px}.spacious .card,.spacious "
    ".stat{padding:20px max(0px,var(--space-4) + 6px);margin-bottom:14px}.spacious .chart{padding:var(--space-6)}.s"
    "pacious .table th,.spacious .table td{padding:16px max(0px,var(--space-4) + 4px)}.spacious .row{gap:var(--spac"
    "e-6)}.spacious .cols{gap:var(--plain-gap,var(--space-6))}.row,.cols{display:grid;gap:var(--space-3);margin:0 0"
    " var(--space-3)}.row{grid-template-columns:repeat(auto-fit,minmax(min(100%,150px),1fr))}.table .search[hidden]"
    "{display:none}.cols{--plain-gap:initial;--plain-align:initial;--plain-tracks:initial;gap:var(--plain-gap,var(-"
    "-space-3));align-items:var(--plain-align,normal);grid-template-columns:var(--plain-tracks,minmax(0,1fr))}.row>"
    "*,.cols>*{margin:0;min-width:0}.row>.stat{flex-direction:column;align-items:flex-start;gap:2px}.row>.stat b{fo"
    "nt-size:26px;line-height:1.2;text-align:left}.row>button{align-self:end}@media (min-width:600px){main{max-widt"
    "h:720px;padding:36px 28px 112px}.cols-2,.cols-3,.cols-4{grid-template-columns:var(--plain-tracks,repeat(2,minm"
    "ax(0,1fr)))}}@media (min-width:960px){body.has-nav{padding-left:var(--sidebar)}main{max-width:var(--content);p"
    "adding:48px 48px 64px}body.wide main{max-width:none}h1{font-size:var(--text-2xl);margin-bottom:var(--space-6)}"
    "label{max-width:var(--field)}button{width:auto;min-width:180px;padding:13px 28px}.row label,.cols label{max-wi"
    "dth:none}.row>button,.cols>button{width:100%}.cols-3{grid-template-columns:var(--plain-tracks,repeat(3,minmax("
    "0,1fr)))}.cols-4{grid-template-columns:var(--plain-tracks,repeat(4,minmax(0,1fr)))}.row{gap:var(--space-4)}.co"
    "ls{gap:var(--plain-gap,var(--space-4))}nav.bar{top:0;right:auto;width:var(--sidebar);flex-direction:column;jus"
    "tify-content:flex-start;gap:2px;padding:var(--space-6) var(--space-3);border-top:0;border-right:1px solid var("
    "--line)}nav.bar .brand{display:block;font-size:17px;font-weight:700;letter-spacing:-.01em;color:var(--fg);padd"
    "ing:0 14px var(--space-5)}nav.bar a{flex:none;max-width:none;text-align:left;padding:10px 14px;font-size:15px;"
    "flex-direction:row;justify-content:flex-start;gap:11px}nav.bar .icon{width:18px;height:18px}nav.bar a.here{bac"
    "kground:var(--soft)}}@media (prefers-reduced-motion:reduce){dialog.dialog[open]{animation:none}*,*::before,*::"
    "after{transition-duration:1ms !important}::view-transition-group(*),::view-transition-old(*),::view-transition"
    "-new(*){animation:none !important}}.table .windowed{max-height:min(60vh,640px);overflow-anchor:none}.table .wi"
    "ndowed th{z-index:1}.table .windowed tbody tr[aria-rowindex]{height:52px}.table .windowed tbody td{padding-blo"
    "ck:0}.table .windowed tbody tr[aria-hidden] td{border:0;padding:0;line-height:0}.table .windowed tbody tr[aria"
    "-selected=true] td{background:var(--soft);box-shadow:inset 0 -3px var(--accent)}[data-record-list] ul{margin:0"
    ";padding:0;list-style:none}[data-record-list] li:not([aria-hidden]),.list-heads{display:flex;align-items:cente"
    "r;gap:var(--space-4);padding-inline:var(--space-4);min-width:max-content}[data-record-list] li:not([aria-hidde"
    "n]){min-height:52px;box-shadow:inset 0 -1px var(--line)}[data-record-list] li[data-selected=true]{background:v"
    "ar(--soft);box-shadow:inset 0 -3px var(--accent)}[data-record-list] .list-heads{position:sticky;top:0;z-index:"
    "1;background:var(--soft);min-height:40px}[data-record-list] .list-heads button{font:inherit}[data-record-list]"
    " [data-sort=ascending] button::after{content:\" \\2191\"}[data-record-list] [data-sort=descending] button::after{"
    "content:\" \\2193\"}[data-record-list] li.opens-row{position:relative}[data-record-list] li:has(.row-link:focus-v"
    "isible){box-shadow:inset 3px 0 var(--accent)}fieldset[data-repeat-controller][hidden],[data-repeat-refresh][hi"
    "dden]{display:none}.reorder-handle{width:auto;margin:0 0 0 auto;padding:var(--space-2);touch-action:none;curso"
    "r:grab}.reorder-handle[aria-pressed=true]{cursor:grabbing}[data-reorder-lane]{min-height:var(--space-8)}[data-"
    "reorder-edge=before]{box-shadow:0 -3px var(--accent)}[data-reorder-edge=after]{box-shadow:0 3px var(--accent)}"
    "[data-reorder-edge=empty]{outline:2px dashed var(--accent);outline-offset:-2px}.reorder-status{display:block;c"
    "olor:var(--muted);margin:var(--space-3) 0}[data-route-visual]{position:relative;min-height:15rem;border:1px so"
    "lid var(--line);border-radius:var(--radius);background:var(--soft);margin-block:.5rem}[data-route-visual]>svg{"
    "position:absolute;inset:0;width:100%;height:100%}[data-route-visual] polyline{fill:none;stroke:var(--accent);s"
    "troke-width:2;vector-effect:non-scaling-stroke}.route-marker{position:absolute;transform:translate(-50%,-50%);"
    "padding:.35rem .55rem;color:var(--fg);background:var(--soft);border:2px solid var(--accent);border-radius:var("
    "--radius);font-weight:600}.route-marker:focus-visible{outline:3px solid var(--fg);outline-offset:2px}";

static const char APP_JS[] =
    "(function () {\nvar zone = Intl.DateTimeFormat().resolvedOptions().timeZone;\nif (zone && zone.length <= 200 && "
    "/^[A-Za-z0-9_+\\/-]+$/.test(zone)) {\nvar zoneCookie = \"plain_tz=\" + zone;\nif (!document.cookie.split(/;\\s*/).in"
    "cludes(zoneCookie)) {\ndocument.cookie = zoneCookie + \"; Path=/; SameSite=Lax\" + (location.protocol == \"https:\""
    " ? \"; Secure\" : \"\");\nif (zone != \"UTC\" && document.getElementById(\"plain-zone-needed\") && document.cookie.spli"
    "t(/;\\s*/).includes(zoneCookie)) {\nlocation.reload();\nreturn;\n}\n}\n}\nvar localize = (function () {\nvar path = ge"
    "tComputedStyle(document.documentElement).getPropertyValue(\"--plain-catalog\").trim();\nif (!/^\"\\/[a-zA-Z0-9/_-]+"
    "\\.json\"$/.test(path) && !/^'\\/[a-zA-Z0-9/_-]+\\.json'$/.test(path)) return function () {};\npath = path.slice(1,"
    " -1);\nif (path.startsWith(\"//\")) return function () {};\nvar messages, locale = \"en\", nodes = new WeakMap();\nva"
    "r own = function (o, k) {\nreturn o && typeof o == \"object\" && Object.prototype.hasOwnProperty.call(o, k) ? o[k"
    "] : undefined;\n};\nvar localeMap = {en: \"en-US\", ru: \"ru-RU\"};\nvar formatDate = function (value, code) {\nif (!/"
    "^\\d{4}-\\d{2}-\\d{2}$/.test(value)) return null;\nvar date = new Date(value + \"T00:00:00Z\");\nif (!Number.isFinite"
    "(date.valueOf()) || date.toISOString().slice(0, 10) !== value) return null;\nreturn new Intl.DateTimeFormat(cod"
    "e, {timeZone: \"UTC\", dateStyle: \"medium\"}).format(date);\n};\nvar render = function () {\nif (!messages) return;\n"
    "document.documentElement.lang = locale;\nvar code = localeMap[locale];\ndocument.querySelectorAll(\"main :is(h1,h"
    "2,p,strong,span,b,small,figcaption,button,a),nav.bar a\").forEach(function (el) {\nvar style = getComputedStyle("
    "el);\nvar key = style.getPropertyValue(\"--plain-message\").trim();\nvar kind = style.getPropertyValue(\"--plain-fo"
    "rmat\").trim();\nif (!/^[a-z][a-z0-9_-]*$/.test(key) && ![\"number\", \"date\"].includes(kind)) return;\nvar leaf = n"
    "odes.get(el);\nif (!leaf) {\nvar text = Array.from(el.childNodes).filter(function (n) { return n.nodeType === 3 "
    "&& n.data.trim(); });\nif (text.length !== 1) return;\nleaf = {node: text[0], raw: text[0].data};\nnodes.set(el, "
    "leaf);\n}\nvar value = leaf.raw.trim(), replacement = null;\nif (kind === \"date\") replacement = formatDate(value,"
    " code);\nelse if (kind === \"number\" || kind === \"count\") {\nif (/^-?\\d+(?:\\.\\d+)?$/.test(value) && Number.isFini"
    "te(Number(value))) {\nvar n = Number(value);\nif (kind === \"number\") replacement = new Intl.NumberFormat(code).f"
    "ormat(n);\nelse if (Number.isSafeInteger(n) && n >= 0) {\nfor (var language of [locale, \"en\"]) {\nvar entry = own"
    "(own(messages, language), key);\nvar category = new Intl.PluralRules(localeMap[language]).select(n);\nvar form ="
    " own(entry, category);\nif (typeof form !== \"string\") form = own(entry, \"other\");\nif (typeof form === \"string\")"
    " {\nreplacement = form.replaceAll(\"{count}\", new Intl.NumberFormat(localeMap[language]).format(n));\nbreak;\n}\n}\n"
    "}\n}\n} else {\nvar translated = own(own(messages, locale), key);\nif (typeof translated !== \"string\") translated "
    "= own(own(messages, \"en\"), key);\nif (typeof translated === \"string\") replacement = translated;\n}\nleaf.node.dat"
    "a = replacement === null ? leaf.raw : replacement;\n});\n};\nfetch(path, {credentials: \"same-origin\", redirect: \""
    "error\"}).then(function (r) {\nif (!r.ok) throw Error(\"Catalog unavailable\");\nreturn r.json();\n}).then(function "
    "(data) {\nif (![own(data, \"en\"), own(data, \"ru\")].every(function (v) { return v && typeof v == \"object\" && !Arr"
    "ay.isArray(v); })) return;\nmessages = data;\ntry { if (localStorage.getItem(\"plain-locale:\" + path) === \"ru\") l"
    "ocale = \"ru\"; } catch (_) {}\nvar chooser = document.createElement(\"select\");\nchooser.setAttribute(\"aria-label\""
    ", \"Language\");\nchooser.id = \"plain-language\";\nfor (var item of [[\"en\", \"English\"], [\"ru\", \"\\u0420\\u0443\\u0441\\"
    "u0441\\u043a\\u0438\\u0439\"]]) {\nvar option = new Option(item[1], item[0]);\noption.lang = item[0];\nchooser.add(op"
    "tion);\n}\nchooser.value = locale;\nchooser.addEventListener(\"change\", function () {\nlocale = chooser.value === \""
    "ru\" ? \"ru\" : \"en\";\ntry { localStorage.setItem(\"plain-locale:\" + path, locale); } catch (_) {}\nrender();\n});\ndo"
    "cument.body.insertBefore(chooser, document.querySelector(\"main\"));\nrender();\n}).catch(function () {});\nreturn "
    "render;\n})();\nvar outside = function (d, e) {\nvar r = d.getBoundingClientRect();\nreturn e.clientX < r.left || "
    "e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;\n};\nvar adapters = new Map(), mounted = new M"
    "ap();\nvar componentSlug = /^[a-z][a-z0-9-]{0,47}$/;\nvar componentProps = function (picker, select) {\nvar label"
    " = select.closest(\"label\");\nreturn Object.freeze({\nkey: picker.dataset.keyedPicker,\nlabel: label?.firstChild?."
    "textContent.trim() || \"\",\nvalue: picker.dataset.pickerCommitted ?? select.value,\noptions: Object.freeze(Array."
    "from(select.options, function (v) { return v.value; }))\n});\n};\nvar mountComponents = function () {\nif (!adapte"
    "rs.size) return;\ndocument.querySelectorAll(\"main [data-keyed-picker]\").forEach(function (picker) {\nvar adapter"
    " = adapters.get(picker.dataset.pickerEvent);\nvar select = picker.querySelector(\"select\"), button = picker.quer"
    "ySelector(\"button[data-picker-save]\");\nif (!adapter || mounted.has(picker) || !select || !button) return;\nvar "
    "host = document.createElement(\"div\");\nhost.className = \"plain-component\";\npicker.prepend(host);\nvar active = t"
    "rue, hooks;\nvar choose = function (value) {\nif (!active || !host.isConnected || button.getAttribute(\"aria-disa"
    "bled\") == \"true\"\n|| !componentProps(picker, select).options.includes(value)) return false;\nselect.value = valu"
    "e;\nselect.dispatchEvent(new Event(\"change\", {bubbles: true}));\nbutton.click();\nreturn true;\n};\ntry {\nhooks = a"
    "dapter(host, componentProps(picker, select), choose);\nif (!hooks || typeof hooks.update !== \"function\" || type"
    "of hooks.dispose !== \"function\") throw new Error(\"A component needs update and dispose.\");\n} catch (error) {\na"
    "ctive = false;\nhost.remove();\nconsole.error(error);\nreturn;\n}\nmounted.set(picker, {\nupdate: function () { hook"
    "s.update(componentProps(picker, select)); },\ndispose: function () {\nactive = false;\ntry { hooks.dispose(); } f"
    "inally { host.remove(); }\n}\n});\n});\n};\nvar unmountComponents = function () {\nmounted.forEach(function (part) {"
    "\ntry { part.dispose(); } catch (error) { console.error(error); }\n});\nmounted.clear();\n};\nif (document.head.que"
    "rySelector(\"script[data-plain-components]\")) {\nwindow.PlainKeyedComponents = Object.freeze({\nregister: functio"
    "n (event, adapter) {\nif (typeof event !== \"string\" || !componentSlug.test(event) || typeof adapter !== \"functi"
    "on\" || adapters.has(event))\nthrow new Error(\"Register one component per keyed event.\");\nadapters.set(event, ad"
    "apter);\nmountComponents();\n}\n});\nwindow.addEventListener(\"pagehide\", unmountComponents);\nwindow.addEventListen"
    "er(\"pageshow\", function (event) { if (event.persisted) mountComponents(); });\n}\nvar reorderBoard, reorderDraft"
    ", reorderPending = false;\nvar clearReorder = function () {\nif (!reorderDraft) return;\nreorderDraft.handle.remo"
    "veAttribute(\"aria-pressed\");\nreorderDraft = null;\nreorderBoard.root.querySelectorAll(\"[data-reorder-edge]\").fo"
    "rEach(function (el) { delete el.dataset.reorderEdge; });\n};\nvar setupReorder = function () {\nif (typeof getCom"
    "putedStyle !== \"function\") return;\nreorderDraft = null;\nreorderBoard = null;\nvar roots = Array.from(document.q"
    "uerySelectorAll(\"main .cols\")).filter(function (root) {\nreturn /^[a-z][a-z0-9-]{0,47}$/.test(getComputedStyle("
    "root).getPropertyValue(\"--plain-reorder\").trim());\n});\nif (roots.length !== 1) return;\nvar root = roots[0], ev"
    "ent = getComputedStyle(root).getPropertyValue(\"--plain-reorder\").trim();\nvar revision = root.querySelector(\":s"
    "cope > .stat b\"), form = root.closest(\"form\");\nvar token = form && form.querySelector('input[name=\"_csrf\"]');\n"
    "if (!revision || !/^\\d{1,12}$/.test(revision.textContent.trim()) || !token) return;\nvar lanes = [], ids = new "
    "Set(), keys = new Set(), cards = [];\nfor (var lane of root.querySelectorAll(\":scope > details.fold\")) {\nvar id"
    " = getComputedStyle(lane).getPropertyValue(\"--plain-reorder-lane\").trim();\nif (!/^[a-z][a-z0-9-]{0,47}$/.test("
    "id) || ids.has(id)) return;\nids.add(id);\nvar body = lane.querySelector(\":scope > .fold-body\");\nif (!body) retu"
    "rn;\nvar record = {id: id, fold: lane, body: body, cards: []};\nlanes.push(record);\nfor (var item of body.queryS"
    "electorAll(\":scope > .card:not(a)\")) {\nvar strong = item.querySelector(\":scope > strong\"), key = strong && str"
    "ong.textContent.trim();\nif (!key || key.length > 128 || keys.has(key)) return;\nkeys.add(key);\nvar card = {node"
    ": item, key: key, lane: record, position: record.cards.length + 1};\nrecord.cards.push(card);\ncards.push(card);"
    "\n}\n}\nif (lanes.length < 2 || !cards.length) return;\nvar announce = document.createElement(\"output\");\nannounce."
    "className = \"reorder-status\";\nannounce.setAttribute(\"role\", \"status\");\nroot.after(announce);\nreorderBoard = {r"
    "oot: root, route: \"/__plain_move/\" + event, revision: revision.textContent.trim(),\nlanes: lanes, cards: cards,"
    " announce: announce, token: token.value};\nlanes.forEach(function (lane) {\nlane.fold.open = true;\nlane.body.dat"
    "aset.reorderLane = lane.id;\n});\ncards.forEach(function (card) {\nvar handle = document.createElement(\"button\");"
    "\nhandle.type = \"button\";\nhandle.className = \"reorder-handle\";\nhandle.textContent = \"Move\";\nhandle.setAttribute"
    "(\"aria-label\", \"Move \" + card.key);\ncard.node.append(handle);\ncard.handle = handle;\n});\n};\nvar reorderChoices "
    "= function (lane) {\nreturn lane.cards.filter(function (card) { return card !== reorderDraft.card; });\n};\nvar r"
    "eorderPaint = function () {\nvar d = reorderDraft, options = reorderChoices(d.lane);\nreorderBoard.root.querySel"
    "ectorAll(\"[data-reorder-edge]\").forEach(function (el) { delete el.dataset.reorderEdge; });\nif (options[d.slot]"
    ") options[d.slot].node.dataset.reorderEdge = \"before\";\nelse if (options.length) options[options.length - 1].no"
    "de.dataset.reorderEdge = \"after\";\nelse d.lane.body.dataset.reorderEdge = \"empty\";\nreorderBoard.announce.textCo"
    "ntent = d.card.key + \": \" + d.lane.id + \", position \" + (d.slot + 1) + \".\";\n};\nvar reorderStart = function (ca"
    "rd) {\nreorderDraft = {handle: card.handle, card: card, lane: card.lane, slot: card.position - 1};\ncard.handle."
    "setAttribute(\"aria-pressed\", \"true\");\nreorderPaint();\n};\nvar reorderSend = function () {\nvar d = reorderDraft,"
    " board = reorderBoard;\nclearReorder();\nif (d.card.lane === d.lane && d.card.position === d.slot + 1) {\nboard.a"
    "nnounce.textContent = \"Card not moved.\";\nreturn;\n}\nreorderPending = true;\nvar url = location.href;\nvar body = "
    "new URLSearchParams({key: d.card.key, source: d.card.lane.id, source_position: d.card.position,\ntarget: d.lane"
    ".id, target_position: d.slot + 1, revision: board.revision});\nfetch(board.route, {method: \"POST\", credentials:"
    " \"same-origin\", redirect: \"error\", body: body,\nheaders: {\"X-Plain-CSRF\": board.token}}).then(function (reply) "
    "{\nif (!reply.ok || !board.root.isConnected || location.href !== url) throw Error(\"Move refused\");\nreturn fetch"
    "(url, {credentials: \"same-origin\", headers: {\"Accept\": \"text/html\"}});\n}).then(function (next) {\nif (!next.ok "
    "|| !board.root.isConnected || location.href !== url) throw Error(\"Board unavailable\");\nreturn next.text().then"
    "(function (html) {\nif (!show(html, next.url, \"reorder\", null, function () {\nif (!reorderBoard) return;\nvar car"
    "d = reorderBoard.cards.find(function (item) { return item.key === d.card.key; });\nif (card) card.handle.focus("
    "{preventScroll: true});\nreorderBoard.announce.textContent = \"Card moved to \" + d.lane.id + \", position \" + (d."
    "slot + 1) + \".\";\n})) throw Error(\"Board unavailable\");\n});\n}).catch(function () {\nif (board.root.isConnected) "
    "{\nboard.announce.textContent = \"Move could not be confirmed. Reload the board before retrying.\";\nd.handle.focu"
    "s();\n}\n}).finally(function () {\nreorderPending = false;\nif (typeof catchUp === \"function\") setTimeout(catchUp,"
    " 0);\n});\n};\nvar reorderCard = function (target) {\nreturn reorderBoard && reorderBoard.cards.find(function (car"
    "d) { return card.handle === target; });\n};\ndocument.addEventListener(\"keydown\", function (e) {\nif (e.key === \""
    "Escape\" && reorderDraft) {\ne.preventDefault();\nvar handle = reorderDraft.handle;\nclearReorder();\nhandle.focus("
    ");\nreorderBoard.announce.textContent = \"Move canceled.\";\nreturn;\n}\nvar card = reorderCard(e.target);\nif (!card"
    " || reorderPending || (reorderDraft && reorderDraft.pointer !== undefined)) return;\nif (e.key === \" \" || e.key"
    " === \"Enter\") {\ne.preventDefault();\nif (!reorderDraft) reorderStart(card);\nelse if (reorderDraft.card === card"
    ") reorderSend();\n} else if (reorderDraft && [\"ArrowLeft\", \"ArrowRight\", \"ArrowUp\", \"ArrowDown\"].includes(e.key"
    ")) {\ne.preventDefault();\nvar d = reorderDraft;\nif (e.key === \"ArrowLeft\" || e.key === \"ArrowRight\") {\nvar inde"
    "x = reorderBoard.lanes.indexOf(d.lane) + (e.key === \"ArrowLeft\" ? -1 : 1);\nif (reorderBoard.lanes[index]) d.la"
    "ne = reorderBoard.lanes[index];\n} else d.slot += e.key === \"ArrowUp\" ? -1 : 1;\nd.slot = Math.max(0, Math.min(d"
    ".slot, reorderChoices(d.lane).length));\nreorderPaint();\n} else if (reorderDraft && e.key === \"Tab\") clearReord"
    "er();\n});\ndocument.addEventListener(\"pointerdown\", function (e) {\nvar card = reorderCard(e.target);\nif (!card "
    "|| reorderPending || reorderDraft || !e.isPrimary || e.button !== 0) return;\ne.preventDefault();\ncard.handle.f"
    "ocus();\nreorderStart(card);\nreorderDraft.pointer = e.pointerId;\ncard.handle.setPointerCapture(e.pointerId);\n})"
    ";\nvar reorderPoint = function (e) {\nvar d = reorderDraft, over = document.elementFromPoint(e.clientX, e.client"
    "Y);\nif (!over) return false;\nvar lane = reorderBoard.lanes.find(function (list) { return list.fold.contains(ov"
    "er); });\nif (!lane) return false;\nd.lane = lane;\nd.slot = reorderChoices(lane).filter(function (card) {\nvar re"
    "ct = card.node.getBoundingClientRect();\nreturn e.clientY > rect.top + rect.height / 2;\n}).length;\nreturn true;"
    "\n};\ndocument.addEventListener(\"pointermove\", function (e) {\nif (reorderDraft && reorderDraft.pointer === e.poi"
    "nterId && reorderPoint(e)) reorderPaint();\n});\ndocument.addEventListener(\"pointerup\", function (e) {\nif (!reor"
    "derDraft || reorderDraft.pointer !== e.pointerId) return;\nif (reorderPoint(e)) reorderSend();\nelse clearReorde"
    "r();\n});\nfunction reorderPointerCanceled(e) {\nif (reorderDraft && reorderDraft.pointer === e.pointerId) clearR"
    "eorder();\n}\ndocument.addEventListener(\"pointercancel\", reorderPointerCanceled);\ndocument.addEventListener(\"los"
    "tpointercapture\", reorderPointerCanceled);\nvar repeatVisibility = function () {\ndocument.querySelectorAll('fie"
    "ldset[data-repeat-controller]').forEach(function (group) {\nvar picker = group.form.elements.namedItem(group.da"
    "taset.repeatController);\ngroup.disabled = group.hidden = !picker || picker.value !== group.dataset.repeatWhen;"
    "\nif (group.hidden) group.querySelectorAll('[aria-invalid=true]').forEach(function (box) {\nbox.removeAttribute("
    "'aria-invalid');\nvar message = document.getElementById(box.getAttribute('aria-describedby'));\nif (message) mes"
    "sage.textContent = '';\n});\n});\n};\ndocument.addEventListener('change', function (event) {\nif (event.target.tagN"
    "ame === 'SELECT') repeatVisibility();\n});\nvar routeMaps = function () {\ndocument.querySelectorAll(\"[data-route"
    "-map]\").forEach(function (section) {\nvar visual = section.querySelector(\"[data-route-visual]\"), note = section"
    ".querySelector(\"[data-route-note]\");\nif (!visual.hidden || !note.hidden) return;\nvar points = [], invalid = []"
    ";\nvar coord = function (word, limit) {\nword = word.replace(/^[ \\t\\r\\n]+|[ \\t\\r\\n]+$/g, \"\");\nif (word.length > "
    "64) return null;\nif (!/^[+-]?(?:[0-9]+(?:\\.[0-9]+)?|\\.[0-9]+)$/.test(word)) return null;\nvar n = Number(word);"
    "\nreturn Number.isFinite(n) && Math.abs(n) <= limit ? n : null;\n};\nsection.querySelectorAll(\"ol > li\").forEach("
    "function (li) {\nvar lat = coord(li.dataset.lat, 90), lon = coord(li.dataset.lon, 180), link = li.querySelector"
    "(\"a\");\nif (lat === null || lon === null) invalid.push(link.textContent);\nelse points.push({lat: lat, lon: lon,"
    " link: link});\n});\nif (invalid.length || !points.length) {\nnote.textContent = \"Invalid route coordinates for \""
    " + invalid.join(\", \") +\n\". Latitude must be -90 to 90 and longitude -180 to 180. Use the route stops below.\";\n"
    "note.hidden = false;\nreturn;\n}\nif (!document.createElementNS) return;\nvar svg = document.createElementNS(\"http"
    "://www.w3.org/2000/svg\", \"svg\"),\nline = document.createElementNS(svg.namespaceURI, \"polyline\");\nvar lats = poi"
    "nts.map(function (p) { return p.lat; }), lons = points.map(function (p) { return p.lon; });\nvar minLat = Math."
    "min.apply(null,lats), maxLat = Math.max.apply(null,lats);\nvar minLon = Math.min.apply(null,lons), maxLon = Mat"
    "h.max.apply(null,lons);\nvar scale = function (n, min, max) { return min == max ? 50 : 14 + 72 * (n - min) / (m"
    "ax - min); };\nsvg.setAttribute(\"viewBox\", \"0 0 100 100\");\nsvg.setAttribute(\"preserveAspectRatio\", \"none\");\nsvg"
    ".setAttribute(\"aria-hidden\", \"true\");\nvisual.append(svg);\nvar route = [];\npoints.forEach(function (point) {\nva"
    "r x = scale(point.lon,minLon,maxLon), y = 100-scale(point.lat,minLat,maxLat);\nroute.push(x+\",\"+y);\nvar marker "
    "= point.link.cloneNode(true);\nmarker.className = \"route-marker\";\nmarker.style.left = x+\"%\";\nmarker.style.top ="
    " y+\"%\";\nvisual.append(marker);\n});\nline.setAttribute(\"points\", route.join(\" \"));\nsvg.append(line);\nvisual.hidd"
    "en = false;\n});\n};\nvar start = function () {\nrouteMaps();\nrepeatVisibility();\ndocument.querySelectorAll('[data"
    "-repeat-refresh]').forEach(function (button) { button.hidden = true; });\ndocument.querySelectorAll(\"[data-tabl"
    "e]\").forEach(function (box) {\nvar table = box.querySelector(\"table\"), list = !table;\nvar body = list ? box.que"
    "rySelector(\"ul\") : table.tBodies[0];\nvar rows = [].slice.call(list ? body.children : body.rows);\nif (list) row"
    "s.forEach(function (row) { row.cells = row.children; });\nvar heads = [].slice.call((list ? box.querySelector(\""
    ".list-heads\").children : table.tHead.rows[0].cells)), by = -1, dir = 1;\nvar data = box.querySelector('script[t"
    "ype=\"application/x-plain-rows\"],noscript[data-plain-records]');\nvar refresh;\nif (data) {\nvar decode = function"
    " (s) {\nreturn s.replace(/<[^>]+>/g, \"\").replace(/&lt;/g, \"<\").replace(/&gt;/g, \">\")\n.replace(/&quot;/g, '\"').r"
    "eplace(/&#39;/g, \"'\").replace(/&amp;/g, \"&\");\n};\nrows = data.textContent.trim().split(/\\s*(?=<(?:tr|li)[ >])/)"
    ".map(function (html, index) {\nvar cells = [], key = html.match(/class=\"row-link\" href=\"([^\"]*)\"/);\nhtml.replac"
    "e(list ? /<span( class=\"num\")?>([\\s\\S]*?)<\\/span>/g : /<td( class=\"num\")?>([\\s\\S]*?)<\\/td>/g, function (_, num"
    ", content) {\ncells.push({className: num ? \"num\" : \"\", textContent: decode(content)});\n});\nreturn {key: key ? k"
    "ey[1] : String(index), html: html, cells: cells, textContent: decode(html)};\n});\ndata.remove();\nvar pane = bod"
    "y.parentNode;\nif (!list) pane = table.parentNode;\nvar visible = rows, selected = null, height = 52;\npane.class"
    "List.add(\"windowed\");\npane.tabIndex = 0;\npane.setAttribute(\"aria-label\", (list ? \"List\" : \"Table\") + \". Use ar"
    "row keys to select an item.\");\nvar pad = function () {\nvar tr = list ? body.appendChild(document.createElement"
    "(\"li\")) : body.insertRow();\ntr.setAttribute(\"aria-hidden\", \"true\");\nif (!list) tr.insertCell().colSpan = heads"
    ".length;\nreturn tr;\n};\nvar before = pad(), after = pad(), mounted = new Map();\nvar paint = function () {\nvar f"
    "irst = Math.max(0, Math.floor(pane.scrollTop / height) - 4);\nvar end = Math.min(visible.length, Math.ceil((pan"
    "e.scrollTop + pane.clientHeight) / height) + 4);\nvar wanted = new Set(visible.slice(first, end));\nmounted.forE"
    "ach(function (node, row) {\nif (!wanted.has(row)) {\nif (node.contains(document.activeElement)) pane.focus({prev"
    "entScroll:true});\nnode.remove();\nmounted.delete(row);\n}\n});\n(list ? before : before.cells[0]).style.height = f"
    "irst * height + \"px\";\n(list ? after : after.cells[0]).style.height = (visible.length - end) * height + \"px\";\nv"
    "ar next = after;\nfor (var j = end - 1; j >= first; j--) {\nvar row = visible[j], node = mounted.get(row);\nif (!"
    "node) {\nnext.insertAdjacentHTML(\"beforebegin\", row.html);\nnode = next.previousElementSibling;\nmounted.set(row,"
    " node);\n} else if (node.nextElementSibling !== next) body.insertBefore(node, next);\nif (list) {\nnode.setAttrib"
    "ute(\"aria-posinset\", j + 1);\nnode.setAttribute(\"aria-setsize\", visible.length);\nnode.dataset.selected = row.ke"
    "y === selected;\n} else {\nnode.setAttribute(\"aria-rowindex\", j + 2);\nnode.setAttribute(\"aria-selected\", row.key"
    " === selected);\n}\nnext = node;\n}\n};\nvar reveal = function (index) {\npane.scrollTop = Math.max(0, index * heigh"
    "t - pane.clientHeight / 2);\npaint();\n};\nrefresh = function () {\nvisible = rows.filter(function (r) { return !r"
    ".hidden; });\nif (!list) table.setAttribute(\"aria-rowcount\", visible.length + 1);\npaint();\nreveal(visible.findI"
    "ndex(function (r) { return r.key === selected; }));\n};\nvar select = function (e) {\nvar tr = e.target.closest(l"
    "ist ? \"li[aria-posinset]\" : \"tr[aria-rowindex]\");\nif (!tr) return;\nselected = visible[(list ? Number(tr.getAtt"
    "ribute(\"aria-posinset\")) - 1 : Number(tr.getAttribute(\"aria-rowindex\")) - 2)].key;\npaint();\n};\nbody.addEventLi"
    "stener(\"click\", select);\nbody.addEventListener(\"focusin\", select);\npane.addEventListener(\"keydown\", function ("
    "e) {\nif (e.target !== pane && !body.contains(e.target)) return;\nif (!visible.length || e.key !== \"ArrowDown\" &"
    "& e.key !== \"ArrowUp\") return;\ne.preventDefault();\nvar old = visible.findIndex(function (r) { return r.key ==="
    " selected; });\nvar index = Math.max(0, Math.min(visible.length - 1, old + (e.key === \"ArrowDown\" ? 1 : -1)));\n"
    "selected = visible[index].key;\nreveal(index);\nvar link = mounted.get(visible[index]).querySelector(\"a\");\nif (l"
    "ink) link.focus({preventScroll:true});\n});\npane.addEventListener(\"scroll\", paint);\nnew ResizeObserver(paint).o"
    "bserve(pane);\nrefresh();\n}\nvar value = function (row, i) {\nvar cell = row.cells[i];\nreturn cell.className == \""
    "num\" ? parseFloat(cell.textContent.replace(/,/g, \"\")) : cell.textContent.toLowerCase();\n};\nheads.forEach(funct"
    "ion (th, i) {\nif (rows.length && rows.every(function (r) { return r.cells[i].className == \"num\"; })) th.classN"
    "ame = \"num\";\nth.querySelector(\"button\").addEventListener(\"click\", function () {\ndir = by == i ? -dir : 1;\nby ="
    " i;\nheads.forEach(function (h) { h.removeAttribute(list ? \"data-sort\" : \"aria-sort\"); });\nth.setAttribute(list"
    " ? \"data-sort\" : \"aria-sort\", dir == 1 ? \"ascending\" : \"descending\");\nrows.sort(function (a, b) {\nvar x = valu"
    "e(a, i), y = value(b, i);\nif (typeof x != typeof y) return typeof x == \"number\" ? -dir : dir;\nreturn (x < y ? "
    "-1 : x > y ? 1 : 0) * dir;\n});\nif (refresh) refresh();\nelse rows.forEach(function (r) { body.appendChild(r); }"
    ");\n});\n});\nvar search = box.querySelector(\".search\"), none = box.querySelector(\".none\");\nif (rows.length > 5) "
    "{\nsearch.hidden = false;\nsearch.addEventListener(\"keydown\", function (e) { if (e.key == \"Enter\") e.preventDefa"
    "ult(); });\nsearch.addEventListener(\"input\", function () {\nvar words = search.value.toLowerCase().trim(), shown"
    " = 0;\nrows.forEach(function (r) {\nr.hidden = words != \"\" && r.textContent.toLowerCase().indexOf(words) < 0;\nif"
    " (!r.hidden) shown++;\n});\nnone.hidden = shown > 0;\nif (refresh) refresh();\n});\n}\n});\ndocument.querySelectorAll"
    "(\".tabs\").forEach(function (box, n) {\nvar tabs = [].slice.call(box.querySelector(\".tablist\").children);\nvar pa"
    "nels = [].slice.call(box.children).filter(function (c) { return c.getAttribute(\"role\") == \"tabpanel\"; });\nvar "
    "key = \"tab \" + location.pathname + \" \" + n;\nvar pick = function (i, focus) {\ntabs.forEach(function (t, j) {\nt."
    "setAttribute(\"aria-selected\", i == j ? \"true\" : \"false\");\nt.tabIndex = i == j ? 0 : -1;\npanels[j].hidden = i !"
    "= j;\n});\nif (focus) tabs[i].focus();\ntry { sessionStorage.setItem(key, i); } catch (e) {}\n};\ntabs.forEach(func"
    "tion (t, i) {\nt.id = \"tab-\" + n + \"-\" + i;\npanels[i].id = \"panel-\" + n + \"-\" + i;\npanels[i].tabIndex = 0;\nt.se"
    "tAttribute(\"aria-controls\", panels[i].id);\npanels[i].setAttribute(\"aria-labelledby\", t.id);\nt.addEventListener"
    "(\"click\", function () { pick(i); });\nt.addEventListener(\"keydown\", function (e) {\nvar to = {ArrowRight: i + 1,"
    " ArrowLeft: i - 1, Home: 0, End: tabs.length - 1}[e.key];\nif (to === undefined) return;\ne.preventDefault();\npi"
    "ck((to + tabs.length) % tabs.length, true);\n});\n});\nvar kept = null;\ntry { kept = sessionStorage.getItem(key);"
    " } catch (e) {}\nif (kept !== null && tabs[+kept]) pick(+kept);\n});\ndocument.querySelectorAll(\"dialog.dialog\")."
    "forEach(function (d) {\nd.previousElementSibling.addEventListener(\"click\", function () { d.showModal(); });\nd.q"
    "uerySelector(\".close\").addEventListener(\"click\", function () { d.close(); });\nd.addEventListener(\"click\", func"
    "tion (e) { if (e.target == d && outside(d, e)) d.close(); });\nvar wrong = d.querySelector(\"[aria-invalid=true]"
    "\");\nif (wrong) {\nd.showModal();\nwrong.focus();\n}\n});\ndocument.querySelectorAll(\"form\").forEach(function (f) { "
    "f.noValidate = true; });\nvar said = document.getElementById(\"said\"), pop = document.querySelector(\".popup\");\ni"
    "f (!said) {\nsaid = document.body.appendChild(document.createElement(\"div\"));\nsaid.id = \"said\";\nsaid.className "
    "= \"sr\";\nsaid.setAttribute(\"role\", \"status\");\n}\nif (pop) {\npop.removeAttribute(\"role\");\npop.setAttribute(\"aria-"
    "hidden\", \"true\");\nsetTimeout(function () { said.textContent = pop.textContent; }, 300);\n} else said.textConten"
    "t = \"\";\n};\nstart();\nsetupReorder();\nvar problem = function (box) {\nvar d = box.dataset, v = box.value, bad = b"
    "ox.validity && box.validity.badInput;\nif (d.number && bad) return d.number;\nif (d.required && v == \"\") return "
    "d.required;\nif (v == \"\") return \"\";\nif (d.like) {\ntry {\nif (!new RegExp(\"^(?:\" + d.like + \")$\").test(v)) retur"
    "n d.likeMessage;\n} catch (e) {}\n}\nif (d.range) {\nvar lo = box.getAttribute(\"min\") || box.getAttribute(\"minleng"
    "th\");\nvar hi = box.getAttribute(\"max\") || box.getAttribute(\"maxlength\");\nvar x = box.type == \"number\" ? parseF"
    "loat(v) : v.length;\nif (x < +lo || x > +hi) return d.range;\n}\nif (d.matching) {\nvar other = box.form.elements."
    "namedItem(d.matching);\nif (!other || other.value !== v) return d.matchingMessage;\n}\nreturn \"\";\n};\nvar mark = f"
    "unction (box) {\nvar said = problem(box), m = document.getElementById(box.getAttribute(\"aria-describedby\"));\nif"
    " (said) box.setAttribute(\"aria-invalid\", \"true\");\nelse box.removeAttribute(\"aria-invalid\");\nif (m) m.textConte"
    "nt = said;\nreturn said;\n};\ndocument.addEventListener(\"click\", function (e) {\nvar b = e.target.closest && e.tar"
    "get.closest(\"button[data-checks]\"), wrong = null;\nif (!b) return;\nb.dataset.checks.split(\" \").forEach(function"
    " (name) {\nvar box = b.form.elements[name];\nif (box && !box.matches(\":disabled\") && mark(box) && !wrong) wrong "
    "= box;\n});\nif (wrong) {\ne.preventDefault();\ne.stopPropagation();\nwrong.focus();\n}\n}, true);\ndocument.addEventL"
    "istener(\"input\", function (e) {\nif (e.target.getAttribute && (e.target.getAttribute(\"aria-invalid\") || e.targe"
    "t.dataset.matching && e.target.value)) mark(e.target);\nif (e.target.form) e.target.form.querySelectorAll(\"[dat"
    "a-matching]\").forEach(function (box) {\nif (box.dataset.matching === e.target.name && (box.value || box.hasAttr"
    "ibute(\"aria-invalid\"))) mark(box);\n});\n});\nvar ask = null, asking = null;\ndocument.addEventListener(\"click\", f"
    "unction (e) {\nvar b = e.target.closest && e.target.closest(\"button[data-ask]\");\nif (!b || b.dataset.asked) ret"
    "urn;\ne.preventDefault();\nif (!ask) {\nask = document.createElement(\"dialog\");\nask.className = \"dialog ask\";\nask"
    ".setAttribute(\"role\", \"alertdialog\");\nask.appendChild(document.createElement(\"p\")).id = \"ask-text\";\nask.setAtt"
    "ribute(\"aria-describedby\", \"ask-text\");\nvar row = ask.appendChild(document.createElement(\"div\")), no = documen"
    "t.createElement(\"button\");\nrow.className = \"actions\";\nno.type = \"button\";\nno.className = \"quiet\";\nno.textConte"
    "nt = \"Cancel\";\nno.addEventListener(\"click\", function () { ask.close(); });\nrow.appendChild(no);\nvar yes = row."
    "appendChild(document.createElement(\"button\"));\nyes.type = \"button\";\nyes.addEventListener(\"click\", function () "
    "{\nask.close();\nasking.dataset.asked = \"1\";\nasking.click();\ndelete asking.dataset.asked;\n});\nask.addEventListen"
    "er(\"click\", function (e) { if (e.target == ask && outside(ask, e)) ask.close(); });\ndocument.body.appendChild("
    "ask);\n}\nasking = b;\nask.querySelector(\"p\").textContent = b.dataset.ask;\nask.querySelector(\".actions button:las"
    "t-child\").textContent = b.textContent;\nask.showModal();\nask.querySelector(\".quiet\").focus();\n});\nif (!window.f"
    "etch || !window.DOMParser || !history.pushState) return;\nhistory.scrollRestoration = \"manual\";\nvar bar = docum"
    "ent.createElement(\"div\"), fill = bar.appendChild(document.createElement(\"i\")), timer = 0, turn = 0;\nbar.classN"
    "ame = \"loading\";\nbar.setAttribute(\"aria-hidden\", \"true\");\ndocument.body.appendChild(bar);\nvar loading = functi"
    "on (on) {\nclearInterval(timer);\nif (on) {\nvar x = 0;\nfill.style.transition = \"none\";\nfill.style.transform = \"s"
    "caleX(0)\";\ntimer = setInterval(function () {\nx = x ? x + (0.9 - x) * 0.15 : 0.1;\nfill.style.transition = \"\";\nf"
    "ill.style.transform = \"scaleX(\" + x + \")\";\nbar.className = \"loading on\";\n}, 150);\n} else if (bar.className == "
    "\"loading on\") {\nfill.style.transform = \"scaleX(1)\";\nbar.className = \"loading done\";\n}\n};\nvar screen = function"
    " (url) {\nvar a = document.createElement(\"a\");\na.href = url;\nreturn a.origin == location.origin && !/\\.[a-z0-9]"
    "+$/i.test(a.pathname) && a.pathname.indexOf(\"/tap/\") != 0;\n};\nvar keep = function () {\nhistory.replaceState({y"
    ": window.scrollY}, \"\");\n};\nvar flatBadge = function (node) {\nreturn node.nodeType == 1 && node.localName == \"b"
    "\" && node.className == \"badge\" &&\nnode.hasAttribute(\"data-v\") && !node.children.length &&\nArray.from(node.attr"
    "ibutes).every(function (a) { return [\"class\", \"data-v\", \"style\"].includes(a.name); });\n};\nvar badgePresence = "
    "function (old, incoming, changes) {\nif (!old.matches(\"main > form\") || !incoming.matches(\"main > form\")) retur"
    "n false;\nvar children = function (parent) {\nreturn Array.from(parent.childNodes).filter(function (node) {\nretu"
    "rn node.nodeType != 3 || /[^\\t\\n\\r ]/.test(node.textContent);\n});\n};\nvar before = children(old), after = child"
    "ren(incoming);\nif (Math.abs(after.length - before.length) != 1) return false;\nvar insert = after.length > befo"
    "re.length, longer = insert ? after : before, shorter = insert ? before : after;\nvar matches = longer.map(funct"
    "ion (node, index) { return flatBadge(node) &&\nshorter.every(function (part, i) { return part.isEqualNode(longe"
    "r[i < index ? i : i + 1]); }) ? index : -1;\n}).filter(function (index) { return index >= 0; });\nif (matches.le"
    "ngth != 1) return false;\nvar index = matches[0];\nchanges.push({parent: old, node: longer[index], insert: inser"
    "t, before: before[index] || null});\nreturn true;\n};\nvar motion = function (badge, frames) {\nreturn badge.anima"
    "te && !matchMedia(\"(prefers-reduced-motion: reduce)\").matches ?\nbadge.animate(frames, {duration: 160, easing: "
    "\"ease-out\"}) : null;\n};\nvar leaveBadge = function (badge) {\nif (badge.animate && !matchMedia(\"(prefers-reduced"
    "-motion: reduce)\").matches) {\nvar box = badge.getBoundingClientRect(), ghost = badge.cloneNode(true);\nghost.se"
    "tAttribute(\"aria-hidden\", \"true\");\nghost.setAttribute(\"inert\", \"\");\nghost.setAttribute(\"data-badge-exit\", \"\");"
    "\nObject.assign(ghost.style, {position: \"fixed\", left: box.left + \"px\", top: box.top + \"px\",\nwidth: box.width +"
    " \"px\", height: box.height + \"px\", margin: \"0\", pointerEvents: \"none\"});\ndocument.body.append(ghost);\nvar effec"
    "t = motion(ghost, [{opacity: 1}, {opacity: 0}]);\nif (effect) effect.finished.then(function () { ghost.remove()"
    "; }, function () { ghost.remove(); });\nelse ghost.remove();\n}\nbadge.remove();\n};\nvar badgeChanges = function ("
    "old, incoming, changes) {\nif (old.isEqualNode(incoming)) return true;\nif (old.nodeType != 1 || incoming.nodeTy"
    "pe != 1 || old.localName != incoming.localName) return false;\nvar badge = flatBadge(old) && flatBadge(incoming"
    ");\nvar attrs = function (el) {\nreturn Array.from(el.attributes).filter(function (a) { return !badge || (a.name"
    " != \"style\" && a.name != \"data-v\"); });\n};\nvar before = attrs(old), after = attrs(incoming);\nif (before.length"
    " != after.length || before.some(function (a) { return incoming.getAttribute(a.name) !== a.value; })) return fa"
    "lse;\nif (badge) {\nchanges.push([old, incoming]);\nreturn true;\n}\nif (old.childNodes.length != incoming.childNod"
    "es.length) return badgePresence(old, incoming, changes);\nreturn Array.from(old.childNodes).every(function (nod"
    "e, i) { return badgeChanges(node, incoming.childNodes[i], changes); });\n};\nvar updateBadges = function (page, "
    "main) {\nif (getComputedStyle(document.documentElement).getPropertyValue(\"--plain-badge-motion\").trim() != \"1\")"
    " return false;\nvar current = document.querySelector(\"main\"), nav = document.querySelector(\"nav.bar\"),\nnext = p"
    "age.querySelector(\"nav.bar\"), changes = [];\nif (document.title != page.title || document.body.className != pag"
    "e.body.className ||\nBoolean(nav) != Boolean(next) || (nav && !nav.isEqualNode(next))) return false;\nif (Array."
    "from(current.querySelectorAll(\"input.search\")).some(function (box) { return box.value; })) return false;\nmain."
    "querySelectorAll(\"form\").forEach(function (form) { form.noValidate = true; });\nvar styles = Array.from(documen"
    "t.head.querySelectorAll(\"style\")), sent = page.head.querySelectorAll(\"style\");\nif (styles.length != sent.lengt"
    "h || styles.some(function (style, i) { return style.textContent != sent[i].textContent; }) ||\n!badgeChanges(cu"
    "rrent, main, changes) || !changes.length) return false;\nchanges.forEach(function (pair) {\nif (pair.parent) {\ni"
    "f (pair.insert) {\nvar added = document.adoptNode(pair.node);\npair.parent.insertBefore(added, pair.before);\nmot"
    "ion(added, [{opacity: 0}, {opacity: 1}]);\n} else leaveBadge(pair.node);\nreturn;\n}\nvar badge = pair[0], style ="
    " pair[1].getAttribute(\"style\");\nbadge.textContent = pair[1].textContent;\nbadge.setAttribute(\"data-v\", pair[1]."
    "getAttribute(\"data-v\"));\nif (style === null) badge.removeAttribute(\"style\");\nelse badge.setAttribute(\"style\", "
    "style);\nmotion(badge, [{opacity: 0.55}, {opacity: 1}]);\n});\nif (page.body.dataset.live) document.body.dataset."
    "live = page.body.dataset.live;\nreturn true;\n};\nvar manifestOn = function (page) { return page.querySelector(\"t"
    "emplate[data-plain-manifest]\"); };\nvar storeManifest = function (value) {\nvar node = manifestOn(document);\nif "
    "(!value) { if (node) node.remove(); return; }\nif (!node) node = document.body.appendChild(document.createEleme"
    "nt(\"template\"));\nnode.dataset.plainManifest = value;\n};\nvar show = function (html, url, how, focus, after) {\nh"
    "tml = html.replace(/<noscript data-plain-records>([\\s\\S]*?)<\\/noscript>/g, function (_, rows) {\nreturn '<scrip"
    "t type=\"application/x-plain-rows\">' + rows + '</' + 'script>';\n});\nvar page = new DOMParser().parseFromString("
    "html, \"text/html\"), main = page.querySelector(\"main\");\nif (!main || !page.querySelector(\"main > form\")) return"
    " false;\nvar same = url.split(\"#\")[0] == location.href.split(\"#\")[0];\nvar received = manifestOn(page);\nif (same"
    " && how != \"pop\" && updateBadges(page, main)) {\nstoreManifest(received && received.dataset.plainManifest);\nif "
    "(focus && document.activeElement == document.body) {\nvar retained = Array.from(document.querySelectorAll(\"main"
    " button[formaction]\")).find(function (button) {\nreturn button.getAttribute(\"formaction\") == focus;\n});\nif (ret"
    "ained) retained.focus({preventScroll: true});\n}\nif (after) after();\nreturn true;\n}\nvar change = function () {\n"
    "if (how == \"push\" && !same) history.pushState({y: 0}, \"\", url);\nif (how != \"pop\" && same) history.replaceState"
    "(history.state, \"\", url);\ndocument.title = page.title;\ndocument.body.className = page.body.className;\nif (page"
    ".body.dataset.live) document.body.dataset.live = page.body.dataset.live;\nvar styles = document.head.querySelec"
    "torAll(\"style\"), sent = page.head.querySelectorAll(\"style\");\nfor (var i = 0; i < styles.length && i < sent.len"
    "gth; i++) {\nif (styles[i].textContent != sent[i].textContent) styles[i].textContent = sent[i].textContent;\n}\nv"
    "ar focusedCard = same && how == \"live\" && reorderCard(document.activeElement);\nvar oldAnnouncement = focusedCa"
    "rd && reorderBoard.announce.textContent;\nunmountComponents();\ndocument.querySelector(\"main\").replaceWith(docum"
    "ent.adoptNode(main));\nstoreManifest(received && received.dataset.plainManifest);\ntyped = false;\nvar nav = docu"
    "ment.querySelector(\"nav.bar\"), next = page.querySelector(\"nav.bar\");\nif (nav && next) nav.replaceWith(document"
    ".adoptNode(next));\nelse if (nav) nav.remove();\nelse if (next) document.body.insertBefore(document.adoptNode(ne"
    "xt), main.nextSibling);\nstart();\nsetupReorder();\nmountComponents();\nlocalize();\nvar wrong = main.querySelector"
    "(\"[aria-invalid=true]\");\nif (wrong) {\nif (!wrong.closest(\"dialog\")) wrong.focus();\n} else if (!same) {\nvar h ="
    " main.querySelector(\"h1\") || main;\nh.tabIndex = -1;\nh.focus({preventScroll: true});\n} else if (focusedCard && "
    "reorderBoard) {\nvar restored = reorderBoard.cards.find(function (card) { return card.key === focusedCard.key; "
    "});\nif (restored) restored.handle.focus({preventScroll: true});\nreorderBoard.announce.textContent = oldAnnounc"
    "ement;\n} else if (focus) {\nvar again = main.querySelector('button[formaction=\"' + focus + '\"]');\nif (again) ag"
    "ain.focus({preventScroll: true});\n}\nif (after) after();\nif (how == \"pop\") window.scrollTo(0, (history.state &&"
    " history.state.y) || 0);\nelse if (!same) window.scrollTo(0, 0);\n};\nif (document.startViewTransition && !same) "
    "document.startViewTransition(change);\nelse change();\nreturn true;\n};\nvar go = function (url, how, form, button"
    ", liveVersion) {\nvar mine = ++turn, ask = {headers: {\"Accept\": \"text/html\"}, credentials: \"same-origin\"};\nif ("
    "form) {\nask.method = \"POST\";\nvar data = new FormData(form);\nvar token = data.get(\"_csrf\");\nif (token) ask.head"
    "ers[\"X-Plain-CSRF\"] = token;\nif (form.enctype == \"multipart/form-data\") ask.body = data;\nelse {\nask.body = new"
    " URLSearchParams(data);\nask.headers[\"Content-Type\"] = \"application/x-www-form-urlencoded\";\n}\n}\nif (how != \"pop"
    "\") keep();\nif (how != \"live\") loading(true);\ndocument.body.setAttribute(\"aria-busy\", \"true\");\nif (button) butt"
    "on.disabled = true;\nvar done = function () {\nif (mine != turn) return false;\nloading(false);\ndocument.body.rem"
    "oveAttribute(\"aria-busy\");\nif (button) button.disabled = false;\nreturn true;\n};\nfetch(url, ask).then(function "
    "(r) {\nreturn r.text().then(function (html) {\nif (!done()) return;\nif (how == \"live\" && busy()) {\nbehind = behi"
    "nd || liveVersion;\nfullNeeded = true;\nreturn;\n}\nvar type = r.headers.get(\"Content-Type\") || \"\";\nif (r.ok && ty"
    "pe.indexOf(\"text/html\") == 0 && show(html, r.url, how, button && button.getAttribute(\"formaction\"))) return;\ni"
    "f (how == \"live\") return;\nif (!form) return location.assign(r.url);\nunmountComponents();\ndocument.open();\ndocu"
    "ment.write(html);\ndocument.close();\n});\n}).catch(function () {\nif (!done() || how == \"live\") return;\nif (!form"
    ") return location.assign(url);\nform.action = url;\nHTMLFormElement.prototype.submit.call(form);\n});\n};\ndocument"
    ".addEventListener(\"click\", function (e) {\nvar a = e.target.closest && e.target.closest(\"a[href]\");\nif (!a || e"
    ".defaultPrevented || e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;\nif (a.target || a.h"
    "asAttribute(\"download\") || !screen(a.href)) return;\nif (a.pathname == location.pathname && a.search == locatio"
    "n.search && a.hash) return;\ne.preventDefault();\ngo(a.href, \"push\");\n});\nfunction pickerDraft(picker, select) {"
    "\nvar original = select.querySelector(\"option[selected]\") || select.options[0];\nvar committed = picker.dataset."
    "pickerCommitted ?? original.value;\npicker.toggleAttribute(\"data-picker-dirty\", select.value != committed);\n}\nd"
    "ocument.addEventListener(\"change\", function (event) {\nvar picker = event.target.closest && event.target.closes"
    "t(\"[data-keyed-picker]\");\nif (picker && event.target.matches(\"select\")) pickerDraft(picker, event.target);\n});"
    "\ndocument.addEventListener(\"click\", function (event) {\nvar button = event.target.closest && event.target.close"
    "st(\"button[data-picker-save]\");\nif (!button || button.getAttribute(\"aria-disabled\") == \"true\") return;\nvar pic"
    "ker = button.closest(\"[data-keyed-picker]\");\nif (!picker || !/^[a-z][a-z0-9-]{0,47}$/.test(picker.dataset.pick"
    "erEvent || \"\")) return;\nvar select = picker.querySelector(\"select\"), out = picker.querySelector(\"output\");\nvar"
    " form = picker.closest(\"form\"), token = form && form.querySelector('input[name=\"_csrf\"]');\nif (!token || !sele"
    "ct || !out) return;\nbutton.setAttribute(\"aria-disabled\", \"true\");\nvar selected = select.value, key = picker.da"
    "taset.keyedPicker;\nvar display = picker.querySelector(\"[data-picker-display]\");\nvar confirmed = display ? disp"
    "lay.textContent : \"\";\nif (display) {\npicker.setAttribute(\"data-picker-pending\", \"\");\ndisplay.textContent = sel"
    "ected;\nout.textContent = \"Saving\\u2026\";\n}\nvar data = new URLSearchParams({key: key, value: selected});\nvar re"
    "store = function (reason) {\nif (!picker.isConnected) return;\nif (display) {\ndisplay.textContent = confirmed;\ni"
    "f (select.value == selected) select.value = confirmed;\npickerDraft(picker, select);\n}\nout.textContent = reason"
    ";\n};\nfetch(\"/__plain_picker/\" + picker.dataset.pickerEvent, {method: \"POST\", credentials: \"same-origin\", redir"
    "ect: \"error\",\nheaders: {\"X-Plain-CSRF\": token.value}, body: data}).then(async function (reply) {\nif (!picker.i"
    "sConnected) return;\nif (!display) {\nif (reply.ok) {\npicker.dataset.pickerCommitted = selected;\npickerDraft(pic"
    "ker, select);\nvar component = mounted.get(picker);\nif (component) {\ntry { component.update(); } catch (error) "
    "{ console.error(error); }\n}\n}\nout.textContent = reply.ok ? \"Choice saved.\" : \"Choice not saved.\";\nreturn;\n}\nva"
    "r answer = (reply.headers.get(\"Content-Type\") || \"\").startsWith(\"application/json\") ? await reply.json() : nul"
    "l;\nif (!picker.isConnected) return;\nvar valid = answer && answer.reference === key && typeof answer.confirmed "
    "=== \"string\" &&\nArray.from(select.options).some(function (option) { return option.value === answer.confirmed; "
    "});\nif (!reply.ok) {\nif (reply.status == 409 && valid) {\nconfirmed = answer.confirmed;\npicker.dataset.pickerCo"
    "mmitted = confirmed;\n}\nvar reason = answer && answer.reference === key && typeof answer.reason === \"string\" ? "
    "answer.reason.trim().slice(0, 240) : \"\";\nrestore(reason || \"Choice not saved.\");\nreturn;\n}\nif (!valid) {\nthrow"
    " new Error(\"Cannot reconcile picker.\");\n}\npicker.dataset.pickerCommitted = answer.confirmed;\ndisplay.textConte"
    "nt = answer.confirmed;\nif (select.value == selected) select.value = answer.confirmed;\npickerDraft(picker, sele"
    "ct);\nout.textContent = \"Choice saved.\";\n}).catch(function () {\nrestore(display ? \"Could not confirm the choice"
    ". Reload to check the server.\" : \"Choice not saved.\");\n}).finally(function () {\nbutton.removeAttribute(\"aria-d"
    "isabled\");\npicker.removeAttribute(\"data-picker-pending\");\n});\n});\nvar pressed = null;\ndocument.addEventListene"
    "r(\"click\", function (e) {\npressed = e.target.closest && e.target.closest(\"button[type=submit]\");\n}, true);\ndoc"
    "ument.addEventListener(\"submit\", function (e) {\nvar form = e.target, button = e.submitter || pressed;\nvar url "
    "= (button && button.getAttribute(\"formaction\")) || form.getAttribute(\"action\");\nif (e.defaultPrevented || form"
    ".method != \"post\" || !url) return;\nif ([\"/tap/sign-in\", \"/tap/sign-out\", \"/tap/create-account\"].includes(url))"
    " {\ntry {\nif (localStorage.getItem(\"plain:offline-enabled:v1\") === \"1\") {\nsessionStorage.removeItem(\"plain:offl"
    "ine-notes:v1\");\nlocalStorage.setItem(\"plain:offline-account:v1\", String(Date.now()) + \":\" + Math.random());\n}\n"
    "} catch (_) {}\n}\ne.preventDefault();\nfor (var box of form.querySelectorAll(\"input[data-file-limit]\")) {\nvar fi"
    "le = box.files[0], allowed = box.accept.split(\",\");\nbox.setCustomValidity(!file ? \"\" : file.size > +box.datase"
    "t.fileLimit ? \"The uploaded file is too large.\" :\nallowed.some(function (ext) { return file.name.toLowerCase()"
    ".endsWith(ext); }) ? \"\" :\n\"The uploaded file is not one of the allowed kinds.\");\nif (!box.reportValidity()) re"
    "turn;\n}\ngo(new URL(url, location.href).href, \"push\", form, button);\n});\ndocument.addEventListener(\"change\", fu"
    "nction (e) {\nif (e.target.matches(\"input[data-file-limit]\")) e.target.setCustomValidity(\"\");\n});\nwindow.addEve"
    "ntListener(\"popstate\", function () {\ngo(location.href, \"pop\");\n});\nif (!window.EventSource || !document.body.d"
    "ataset.live) return;\nvar behind = false, typed = false;\nvar busy = function () {\nvar a = document.activeElemen"
    "t;\nreturn reorderDraft || reorderPending || typed || document.body.hasAttribute(\"aria-busy\") || document.query"
    "Selector(\"dialog[open], [data-picker-dirty], [data-picker-pending]\") ||\n(a && a.closest && a.closest(\"[data-ke"
    "yed-picker]\")) ||\n(a && a.closest && a.closest(\"main\") && /^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName));\n};\nvar"
    " pending = false, fullNeeded = false;\nvar validateManifest = function (s) {\nreturn typeof s == \"string\" && s.l"
    "ength <= 800 &&\n/^[a-f0-9]{64}(;[a-z][a-z0-9-]{0,23}=[a-f0-9]{64}){1,8}$/.test(s);\n};\nvar applyFragments = fun"
    "ction (payload, original) {\nif (!payload || !/^\\d{1,31}$/.test(payload.version) || !validateManifest(payload.m"
    "anifest) ||\n!Array.isArray(payload.changes)) return false;\nvar old = original.split(\";\"), next = payload.manif"
    "est.split(\";\");\nif (old.length != next.length || old[0] !== next[0]) return false;\nvar commit = [], k = 0;\nfor"
    " (var i = 1; i < old.length; i++) {\nvar entry = next[i].split(\"=\"), id = entry[0];\nif (!old[i].startsWith(id +"
    " \"=\")) return false;\nvar host = document.querySelectorAll('main [data-plain-fragment=\"' + id + '\"]');\nif (host"
    ".length !== 1) return false;\nif (old[i] === next[i]) continue;\nvar change = payload.changes[k++];\nif (!change "
    "|| change.id !== id || change.hash !== entry[1] ||\ntypeof change.html !== \"string\" || change.html.length > 163"
    "84) return false;\nvar part = document.createElement(\"template\");\npart.innerHTML = change.html;\nif (part.conten"
    "t.querySelector(\"script, form, input, select, button, textarea, iframe, a, template, [tabindex]\")) return fals"
    "e;\ncommit.push([host[0], part.content]);\n}\nif (k !== payload.changes.length) return false;\nvar x = window.scro"
    "llX, y = window.scrollY;\ncommit.forEach(function (item) { item[0].replaceChildren(item[1]); });\nlocalize();\nif"
    " (window.scrollX !== x || window.scrollY !== y) window.scrollTo(x, y);\nstoreManifest(payload.manifest);\ndocume"
    "nt.body.dataset.live = payload.version;\nreturn true;\n};\nvar catchUp = function () {\nif (!behind || pending) re"
    "turn;\nif (behind === document.body.dataset.live) { behind = false; fullNeeded = false; return; }\nvar marker = "
    "manifestOn(document), manifest = marker && marker.dataset.plainManifest;\nif (!fullNeeded && validateManifest(m"
    "anifest) && !document.body.hasAttribute(\"aria-busy\")) {\npending = true;\nvar seen = behind, mine = turn;\nfetch("
    "location.href, {credentials: \"same-origin\", headers: {\"X-Plain-Fragments\": manifest}}).then(function (r) {\nif "
    "(!r.ok || r.redirected || (r.headers.get(\"Content-Type\") || \"\") !== \"application/vnd.plain.fragments+json\")\nre"
    "turn null;\nreturn r.json();\n}).then(function (data) {\nif (mine !== turn) return;\nif (data && applyFragments(da"
    "ta, manifest)) {\nif (behind === seen || behind === data.version) behind = false;\n} else fullNeeded = true;\n})."
    "catch(function () { if (mine === turn) fullNeeded = true; }).finally(function () {\npending = false;\nif (mine ="
    "== turn) catchUp();\n});\nreturn;\n}\nif (busy()) return;\nvar version = behind;\nbehind = false;\nfullNeeded = false"
    ";\ngo(location.href, \"live\", null, null, version);\n};\ndocument.addEventListener(\"input\", function (e) {\nif (e.t"
    "arget.closest && !e.target.closest(\"[data-keyed-picker]\") &&\ne.target.closest(\"main form\") && e.target.type !="
    " \"search\") typed = true;\n});\ndocument.addEventListener(\"submit\", function () { typed = false; }, true);\ndocume"
    "nt.addEventListener(\"focusout\", function () { setTimeout(catchUp, 0); });\ndocument.addEventListener(\"close\", f"
    "unction () { setTimeout(catchUp, 0); }, true);\nnew EventSource(\"/events\").addEventListener(\"message\", function"
    " (e) {\nif (e.data == document.body.dataset.live) return;\nbehind = e.data;\ncatchUp();\n});\n})();";

static const char ICONS[] =
    "activity\t<path d=\"M22 12h-2.48a2 2 0 0 0-1.93 1.46l-2.35 8.36a.25.25 0 0 1-.48 0L9.24 2.18a.25.25 0 0 0-.48 0l"
    "-2.35 8.36A2 2 0 0 1 4.49 12H2\"/>\nalert\t<path d=\"m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0"
    " 0 0 1.73-3\"/><path d=\"M12 9v4\"/><path d=\"M12 17h.01\"/>\nbell\t<path d=\"M10.268 21a2 2 0 0 0 3.464 0\"/><path d=\""
    "M3.262 15.326A1 1 0 0 0 4 17h16a1 1 0 0 0 .74-1.673C19.41 13.956 18 12.499 18 8A6 6 0 0 0 6 8c0 4.499-1.411 5."
    "956-2.738 7.326\"/>\nbolt\t<path d=\"M15.914 4a1.5 1.5 0 0 0-2.474-1.561l-9 9A1.5 1.5 0 0 0 5.5 14h4.002a.5.5 0 0 "
    "1 .471.666L8.086 20a1.5 1.5 0 0 0 2.475 1.56l9-9A1.5 1.5 0 0 0 18.5 10h-3.997a.5.5 0 0 1-.472-.667z\"/>\nbook\t<p"
    "ath d=\"M4 19.5v-15A2.5 2.5 0 0 1 6.5 2H19a1 1 0 0 1 1 1v18a1 1 0 0 1-1 1H6.5a1 1 0 0 1 0-5H20\"/>\nbox\t<path d=\""
    "M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 "
    "0 21 16Z\"/><path d=\"m3.3 7 8.7 5 8.7-5\"/><path d=\"M12 22V12\"/>\nbranch\t<path d=\"M15 6a9 9 0 0 0-9 9V3\"/><circle"
    " cx=\"18\" cy=\"6\" r=\"3\"/><circle cx=\"6\" cy=\"18\" r=\"3\"/>\ncalendar\t<path d=\"M8 2v3\"/><path d=\"M16 2v3\"/><rect x=\"3"
    "\" y=\"3\" width=\"18\" height=\"18\" rx=\"2\"/><path d=\"M3 9h18\"/>\ncamera\t<path d=\"M13.997 4a2 2 0 0 1 1.76 1.05l.486."
    "9A2 2 0 0 0 18.003 7H20a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V9a2 2 0 0 1 2-2h1.997a2 2 0 0 0 1.759-1."
    "048l.489-.904A2 2 0 0 1 10.004 4z\"/><circle cx=\"12\" cy=\"13\" r=\"3\"/>\ncard\t<rect width=\"20\" height=\"14\" x=\"2\" y="
    "\"5\" rx=\"2\"/><line x1=\"2\" x2=\"22\" y1=\"10\" y2=\"10\"/><path d=\"M6 14h2\"/>\ncart\t<path d=\"m2.05 2.05 1.099-.028a1 1 "
    "0 0 1 1.008.815l2.69 14.347A1 1 0 0 0 7.83 18H18\"/><path d=\"M4.563 5h16.435a1 1 0 0 1 .981 1.204l-1.026 6.226A"
    "2 2 0 0 1 18.962 14H6.25\"/><circle cx=\"18\" cy=\"20\" r=\"2\"/><circle cx=\"8\" cy=\"20\" r=\"2\"/>\nchart\t<path d=\"M3 3v1"
    "6a2 2 0 0 0 2 2h16\"/><path d=\"M18 17V9\"/><path d=\"M13 17V5\"/><path d=\"M8 17v-3\"/>\ncheck\t<path d=\"M20 6 9 17l-5"
    "-5\"/>\nclock\t<circle cx=\"12\" cy=\"12\" r=\"10\"/><path d=\"M12 6v6l4 2\"/>\nclose\t<path d=\"M18 6 6 18\"/><path d=\"m6 6 "
    "12 12\"/>\ncloud\t<path d=\"M17.5 19H9a7 7 0 1 1 6.71-9h1.79a4.5 4.5 0 1 1 0 9\"/>\ncode\t<path d=\"m16 18 6-6-6-6\"/><"
    "path d=\"m8 6-6 6 6 6\"/>\ncoffee\t<path d=\"M10 2v2\"/><path d=\"M14 2v2\"/><path d=\"M16 8a1 1 0 0 1 1 1v8a4 4 0 0 1-"
    "4 4H7a4 4 0 0 1-4-4V9a1 1 0 0 1 1-1h14a4 4 0 1 1 0 8h-1\"/><path d=\"M6 2v2\"/>\ncpu\t<path d=\"M12 20v2\"/><path d=\""
    "M12 2v2\"/><path d=\"M17 20v2\"/><path d=\"M17 2v2\"/><path d=\"M2 12h2\"/><path d=\"M2 17h2\"/><path d=\"M2 7h2\"/><path"
    " d=\"M20 12h2\"/><path d=\"M20 17h2\"/><path d=\"M20 7h2\"/><path d=\"M7 20v2\"/><path d=\"M7 2v2\"/><rect x=\"4\" y=\"4\" w"
    "idth=\"16\" height=\"16\" rx=\"2\"/><rect x=\"8\" y=\"8\" width=\"8\" height=\"8\" rx=\"1\"/>\ndashboard\t<rect width=\"7\" height"
    "=\"9\" x=\"3\" y=\"3\" rx=\"1\"/><rect width=\"7\" height=\"5\" x=\"14\" y=\"3\" rx=\"1\"/><rect width=\"7\" height=\"9\" x=\"14\" y=\""
    "12\" rx=\"1\"/><rect width=\"7\" height=\"5\" x=\"3\" y=\"16\" rx=\"1\"/>\ndatabase\t<ellipse cx=\"12\" cy=\"5\" rx=\"9\" ry=\"3\"/><"
    "path d=\"M3 5v14a9 3 0 0 0 18 0V5\"/><path d=\"M3 12a9 3 0 0 0 18 0\"/>\ndisk\t<path d=\"M10 16h.01\"/><path d=\"M2.212"
    " 11.577a2 2 0 0 0-.212.896V18a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-5.527a2 2 0 0 0-.212-.896L18.55 5.11A2 2 0 0 0 1"
    "6.76 4H7.24a2 2 0 0 0-1.79 1.11z\"/><path d=\"M21.946 12.013H2.054\"/><path d=\"M6 16h.01\"/>\ndone\t<circle cx=\"12\" "
    "cy=\"12\" r=\"10\"/><path d=\"m16 9-5.5 5.5L8 12\"/>\ndownload\t<path d=\"M12 15V3\"/><path d=\"M21 15v4a2 2 0 0 1-2 2H5a"
    "2 2 0 0 1-2-2v-4\"/><path d=\"m7 10 5 5 5-5\"/>\ndumbbell\t<path d=\"M17.596 12.768a2 2 0 1 0 2.829-2.829l-1.768-1.7"
    "67a2 2 0 0 0 2.828-2.829l-2.828-2.828a2 2 0 0 0-2.829 2.828l-1.767-1.768a2 2 0 1 0-2.829 2.829z\"/><path d=\"m2."
    "5 21.5 1.4-1.4\"/><path d=\"m20.1 3.9 1.4-1.4\"/><path d=\"M5.343 21.485a2 2 0 1 0 2.829-2.828l1.767 1.768a2 2 0 1"
    " 0 2.829-2.829l-6.364-6.364a2 2 0 1 0-2.829 2.829l1.768 1.767a2 2 0 0 0-2.828 2.829z\"/><path d=\"m9.6 14.4 4.8-"
    "4.8\"/>\nfile\t<path d=\"M6 22a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h8a2.4 2.4 0 0 1 1.704.706l3.588 3.588A2.4 2.4 0 0 1 2"
    "0 8v12a2 2 0 0 1-2 2z\"/><path d=\"M14 2v5a1 1 0 0 0 1 1h5\"/><path d=\"M10 9H8\"/><path d=\"M16 13H8\"/><path d=\"M16"
    " 17H8\"/>\nflame\t<path d=\"M12 3q1 4 4 6.5t3 5.5a1 1 0 0 1-14 0 5 5 0 0 1 1-3 1 1 0 0 0 5 0c0-2-1.5-3-1.5-5q0-2 2"
    ".5-4\"/>\nfolder\t<path d=\"M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4"
    "a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z\"/>\ngauge\t<path d=\"m12 14 4-4\"/><path d=\"M3.34 19a10 10 0 1 1 17.32 0\"/>\nglobe"
    "\t<circle cx=\"12\" cy=\"12\" r=\"10\"/><path d=\"M12 2a14.5 14.5 0 0 0 0 20 14.5 14.5 0 0 0 0-20\"/><path d=\"M2 12h20\""
    "/>\ngrid\t<rect width=\"7\" height=\"7\" x=\"3\" y=\"3\" rx=\"1\"/><rect width=\"7\" height=\"7\" x=\"14\" y=\"3\" rx=\"1\"/><rect w"
    "idth=\"7\" height=\"7\" x=\"14\" y=\"14\" rx=\"1\"/><rect width=\"7\" height=\"7\" x=\"3\" y=\"14\" rx=\"1\"/>\nheart\t<path d=\"M2 9"
    ".5a5.5 5.5 0 0 1 9.591-3.676.56.56 0 0 0 .818 0A5.49 5.49 0 0 1 22 9.5c0 2.29-1.5 4-3 5.5l-5.492 5.313a2 2 0 0"
    " 1-3 .019L5 15c-1.5-1.5-3-3.2-3-5.5\"/>\nhome\t<path d=\"M15 21v-8a1 1 0 0 0-1-1h-4a1 1 0 0 0-1 1v8\"/><path d=\"M3 "
    "10a2 2 0 0 1 .709-1.528l7-6a2 2 0 0 1 2.582 0l7 6A2 2 0 0 1 21 10v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z\"/>\nimage\t<r"
    "ect width=\"18\" height=\"18\" x=\"3\" y=\"3\" rx=\"2\" ry=\"2\"/><circle cx=\"9\" cy=\"9\" r=\"2\"/><path d=\"m21 15-3.086-3.086"
    "a2 2 0 0 0-2.828 0L6 21\"/>\ninfo\t<circle cx=\"12\" cy=\"12\" r=\"10\"/><path d=\"M12 16v-4\"/><path d=\"M12 8h.01\"/>\nkey"
    "\t<path d=\"m2 21 9.6-9.6\"/><path d=\"m7.5 15.5 2.3 2.3a1 1 0 0 1 0 1.4l-2.1 2.1a1 1 0 0 1-1.4 0L4 19\"/><circle c"
    "x=\"15.5\" cy=\"7.5\" r=\"5.5\"/>\nline-chart\t<path d=\"M3 3v16a2 2 0 0 0 2 2h16\"/><path d=\"m19 9-5 5-4-4-3 3\"/>\nlink\t"
    "<path d=\"m11 6 1.5-1.5a5 5 0 0 1 8.415 3.51A5 5 0 0 1 19.5 11.5L18 13\"/><path d=\"m13 18-1.5 1.5a5 5 0 0 1-8.41"
    "5-3.51A5 5 0 0 1 4.5 12.5L6 11\"/><path d=\"m9 15 6-6\"/>\nlist\t<path d=\"M3 5h.01\"/><path d=\"M3 12h.01\"/><path d=\""
    "M3 19h.01\"/><path d=\"M8 5h13\"/><path d=\"M8 12h13\"/><path d=\"M8 19h13\"/>\nlock\t<rect width=\"18\" height=\"11\" x=\"3"
    "\" y=\"11\" rx=\"2\" ry=\"2\"/><path d=\"M7 11V7a5 5 0 0 1 10 0v4\"/>\nmail\t<path d=\"m22 7-8.991 5.727a2 2 0 0 1-2.009 0"
    "L2 7\"/><rect x=\"2\" y=\"4\" width=\"20\" height=\"16\" rx=\"2\"/>\nmessage\t<path d=\"M2.992 16.342a2 2 0 0 1 .094 1.167l-"
    "1.065 3.29a1 1 0 0 0 1.236 1.168l3.413-.998a2 2 0 0 1 1.099.092 10 10 0 1 0-4.777-4.719\"/>\nmoon\t<path d=\"M20.9"
    "85 12.486a9 9 0 1 1-9.473-9.472c.405-.022.617.46.402.803a6 6 0 0 0 8.268 8.268c.344-.215.825-.004.803.401\"/>\nm"
    "usic\t<path d=\"M21 16V3a1 1 0 0 0-1.28-.96l-10 2.917a1 1 0 0 0-.72.96V19\"/><circle cx=\"18\" cy=\"16\" r=\"3\"/><circ"
    "le cx=\"6\" cy=\"19\" r=\"3\"/>\npackage\t<path d=\"M11 21.73a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16V8a2 2 0 0 0-1-1.73l-7-4"
    "a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73z\"/><path d=\"M12 22V12\"/><polyline points=\"3.29 7 12 12 20"
    ".71 7\"/><path d=\"m7.5 4.27 9 5.15\"/>\npencil\t<path d=\"M21.174 6.812a1 1 0 0 0-3.986-3.987L3.842 16.174a2 2 0 0 "
    "0-.5.83l-1.321 4.352a.5.5 0 0 0 .623.622l4.353-1.32a2 2 0 0 0 .83-.497z\"/><path d=\"m15 5 4 4\"/>\nphone\t<path d="
    "\"M13.832 16.568a1 1 0 0 0 1.213-.303l.355-.465A2 2 0 0 1 17 15h3a2 2 0 0 1 2 2v3a2 2 0 0 1-2 2A18 18 0 0 1 2 4"
    "a2 2 0 0 1 2-2h3a2 2 0 0 1 2 2v3a2 2 0 0 1-.8 1.6l-.468.351a1 1 0 0 0-.292 1.233 14 14 0 0 0 6.392 6.384\"/>\npi"
    "e-chart\t<path d=\"M21 12c.552 0 1.005-.449.95-.998a10 10 0 0 0-8.953-8.951c-.55-.055-.998.398-.998.95v8a1 1 0 0"
    " 0 1 1z\"/><path d=\"M21.21 15.89A10 10 0 1 1 8 2.83\"/>\npin\t<path d=\"M20 10c0 4.993-5.539 10.193-7.399 11.799a1 "
    "1 0 0 1-1.202 0C9.539 20.193 4 14.993 4 10a8 8 0 0 1 16 0\"/><circle cx=\"12\" cy=\"10\" r=\"3\"/>\nplus\t<path d=\"M5 1"
    "2h14\"/><path d=\"M12 5v14\"/>\nrefresh\t<path d=\"M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8\"/><path d=\"M21"
    " 3v5h-5\"/><path d=\"M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16\"/><path d=\"M8 16H3v5\"/>\nrocket\t<path d="
    "\"M12 15v5s3.03-.55 4-2c1.08-1.62 0-5 0-5\"/><path d=\"M4.5 16.5c-1.5 1.26-2 5-2 5s3.74-.5 5-2c.71-.84.7-2.13-.09"
    "-2.91a2.18 2.18 0 0 0-2.91-.09\"/><path d=\"M9 12a22 22 0 0 1 2-3.95A12.88 12.88 0 0 1 22 2c0 2.72-.78 7.5-6 11a"
    "22.4 22.4 0 0 1-4 2z\"/><path d=\"M9 12H4s.55-3.03 2-4c1.62-1.08 5 .05 5 .05\"/>\nsearch\t<path d=\"m21 21-4.34-4.34"
    "\"/><circle cx=\"11\" cy=\"11\" r=\"8\"/>\nserver\t<rect width=\"20\" height=\"8\" x=\"2\" y=\"2\" rx=\"2\" ry=\"2\"/><rect width=\""
    "20\" height=\"8\" x=\"2\" y=\"14\" rx=\"2\" ry=\"2\"/><line x1=\"6\" x2=\"6.01\" y1=\"6\" y2=\"6\"/><line x1=\"6\" x2=\"6.01\" y1=\"18"
    "\" y2=\"18\"/>\nsettings\t<path d=\"M9.671 4.136a2.34 2.34 0 0 1 4.659 0 2.34 2.34 0 0 0 3.319 1.915 2.34 2.34 0 0 1"
    " 2.33 4.033 2.34 2.34 0 0 0 0 3.831 2.34 2.34 0 0 1-2.33 4.033 2.34 2.34 0 0 0-3.319 1.915 2.34 2.34 0 0 1-4.6"
    "59 0 2.34 2.34 0 0 0-3.32-1.915 2.34 2.34 0 0 1-2.33-4.033 2.34 2.34 0 0 0 0-3.831A2.34 2.34 0 0 1 6.35 6.051a"
    "2.34 2.34 0 0 0 3.319-1.915\"/><circle cx=\"12\" cy=\"12\" r=\"3\"/>\nshield\t<path d=\"M20 13c0 5-3.5 7.5-7.66 8.95a1 1"
    " 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5"
    " 19 5a1 1 0 0 1 1 1z\"/>\nshield-check\t<path d=\"M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 1"
    "3V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z\"/><path d=\""
    "m9 12 2 2 4-4\"/>\nsign-in\t<path d=\"m10 17 5-5-5-5\"/><path d=\"M15 12H3\"/><path d=\"M15 3h4a2 2 0 0 1 2 2v14a2 2 0"
    " 0 1-2 2h-4\"/>\nsign-out\t<path d=\"m16 17 5-5-5-5\"/><path d=\"M21 12H9\"/><path d=\"M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0"
    " 1 2-2h4\"/>\nstar\t<path d=\"M11.525 2.295a.53.53 0 0 1 .95 0l2.31 4.679a2.12 2.12 0 0 0 1.595 1.16l5.166.756a.53"
    ".53 0 0 1 .294.904l-3.736 3.638a2.12 2.12 0 0 0-.611 1.878l.882 5.14a.53.53 0 0 1-.771.56l-4.618-2.428a2.12 2."
    "12 0 0 0-1.973 0L6.396 21.01a.53.53 0 0 1-.77-.56l.881-5.139a2.12 2.12 0 0 0-.611-1.879L2.16 9.795a.53.53 0 0 "
    "1 .294-.906l5.165-.755a2.12 2.12 0 0 0 1.597-1.16z\"/>\nsun\t<circle cx=\"12\" cy=\"12\" r=\"4\"/><path d=\"M12 2v2\"/><p"
    "ath d=\"M12 20v2\"/><path d=\"m4.93 4.93 1.41 1.41\"/><path d=\"m17.66 17.66 1.41 1.41\"/><path d=\"M2 12h2\"/><path d"
    "=\"M20 12h2\"/><path d=\"m6.34 17.66-1.41 1.41\"/><path d=\"m19.07 4.93-1.41 1.41\"/>\ntag\t<path d=\"M12.586 2.586A2 2"
    " 0 0 0 11.172 2H4a2 2 0 0 0-2 2v7.172a2 2 0 0 0 .586 1.414l8.704 8.704a2.426 2.426 0 0 0 3.42 0l6.58-6.58a2.42"
    "6 2.426 0 0 0 0-3.42z\"/><circle cx=\"7.5\" cy=\"7.5\" r=\".5\" fill=\"currentColor\"/>\ntarget\t<circle cx=\"12\" cy=\"12\" "
    "r=\"10\"/><circle cx=\"12\" cy=\"12\" r=\"6\"/><circle cx=\"12\" cy=\"12\" r=\"2\"/>\nterminal\t<path d=\"M12 19h8\"/><path d=\"m"
    "4 17 6-6-6-6\"/>\ntrash\t<path d=\"M10 11v6\"/><path d=\"M14 11v6\"/><path d=\"M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V"
    "6\"/><path d=\"M3 6h18\"/><path d=\"M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2\"/>\ntrophy\t<path d=\"M10 14.66V17a1 1 0 0"
    " 1-1 1 2 2 0 0 0-2 2v2\"/><path d=\"M14 14.66V17a1 1 0 0 0 1 1 2 2 0 0 1 2 2v2\"/><path d=\"M17.916 10H19.5A2.5 2."
    "5 0 0 0 22 7.5V5a1 1 0 0 0-1-1h-3\"/><path d=\"M4 22h16\"/><path d=\"M6 9a6 6 0 0 0 12 0V3a1 1 0 0 0-1-1H7a1 1 0 0"
    " 0-1 1z\"/><path d=\"M6.084 10H4.5A2.5 2.5 0 0 1 2 7.5V5a1 1 0 0 1 1-1h3\"/>\ntruck\t<path d=\"M14 18V6a2 2 0 0 0-2-"
    "2H4a2 2 0 0 0-2 2v11a1 1 0 0 0 1 1h2\"/><path d=\"M15 18H9\"/><path d=\"M19 18h2a1 1 0 0 0 1-1v-3.65a1 1 0 0 0-.22"
    "-.624l-3.48-4.35A1 1 0 0 0 17.52 8H14\"/><circle cx=\"17\" cy=\"18\" r=\"2\"/><circle cx=\"7\" cy=\"18\" r=\"2\"/>\nupload\t<"
    "path d=\"M12 3v12\"/><path d=\"m17 8-5-5-5 5\"/><path d=\"M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4\"/>\nuser\t<path d"
    "=\"M19 21v-2a4 4 0 0 0-4-4H9a4 4 0 0 0-4 4v2\"/><circle cx=\"12\" cy=\"7\" r=\"4\"/>\nusers\t<path d=\"M16 21v-2a4 4 0 0 "
    "0-4-4H6a4 4 0 0 0-4 4v2\"/><path d=\"M16 3.128a4 4 0 0 1 0 7.744\"/><path d=\"M22 21v-2a4 4 0 0 0-3-3.87\"/><circle"
    " cx=\"9\" cy=\"7\" r=\"4\"/>\nwallet\t<path d=\"M19 7V4a1 1 0 0 0-1-1H5a2 2 0 0 0 0 4h15a1 1 0 0 1 1 1v4h-3a2 2 0 0 0 0"
    " 4h3a1 1 0 0 0 1-1v-2a1 1 0 0 0-1-1\"/><path d=\"M3 5v14a2 2 0 0 0 2 2h15a1 1 0 0 0 1-1v-4\"/>\nwifi\t<path d=\"M12 "
    "20h.01\"/><path d=\"M2 8.82a15 15 0 0 1 20 0\"/><path d=\"M5 12.859a10 10 0 0 1 14 0\"/><path d=\"M8.5 16.429a5 5 0 "
    "0 1 7 0\"/>\n";

static const char *part(List *l, int64_t i) { return i < l->len ? nz((const char *)(intptr_t)l->items[i]) : ""; }

static void put_html(Buf *b, const char *s) { buf_puts(b, pl_html(s)); }

/* the icon called name (ICONS holds "name\tsvg\n" lines) as an SVG that screen readers skip, or nothing */
static void put_icon(Buf *b, const char *name) {
    size_t n = strlen(name);
    if (n == 0) return;
    for (const char *line = ICONS; *line;) {
        const char *end = strchr(line, '\n');
        if (!strncmp(line, name, n) && line[n] == '\t') {
            buf_puts(b, "<svg class=\"icon\" viewBox=\"0 0 24 24\" aria-hidden=\"true\">");
            buf_put(b, line + n + 1, (size_t)(end - line - n - 1));
            buf_puts(b, "</svg>");
            return;
        }
        line = end + 1;
    }
}

/* a number written in text, as the ring reads it (0 if it is none) */
static double number_of(const char *s) {
    while (*s == ' ' || *s == '\t') s++;
    const char *p = s;
    if (*p == '+' || *p == '-') p++;
    if (*p < '0' || *p > '9') return 0.0;
    while (*p >= '0' && *p <= '9') p++;
    if (*p == '.' && p[1] >= '0' && p[1] <= '9') {
        p++;
        while (*p >= '0' && *p <= '9') p++;
    }
    char *num = pl_alloc_text((size_t)(p - s) + 1);
    memcpy(num, s, (size_t)(p - s));
    num[p - s] = 0;
    return strtod(num, NULL);
}

/* a word in a colored pill; its color comes from the app's "a badge saying ... is green" (values.py: badge) */
static void put_badge(Buf *b, const char *s) {
    buf_puts(b, "<b class=\"badge\" data-v=\"");
    put_html(b, s);
    buf_puts(b, "\">");
    put_html(b, s);
    buf_puts(b, "</b>");
}

/* a number as a table shows it, to put on the right: 12, -3.5, 1,200 (values.py: is_numeral) */
static int is_numeral(const char *s) {
    if (*s == '+' || *s == '-') s++;
    if (*s < '0' || *s > '9') return 0;
    while ((*s >= '0' && *s <= '9') || *s == ',') s++;
    if (*s == '.') {
        s++;
        if (*s < '0' || *s > '9') return 0;
        while (*s >= '0' && *s <= '9') s++;
    }
    return *s == 0;
}

/* ── charts (values.py: chart): each point is the text "label<tab>value"; points with the same label are added up ── */

typedef struct {
    const char *label, *tail;   /* the label, and the words after the number (the name of money) */
    double v;
    int places;                 /* the places the number was written with, to write sums of money the same way */
} Point;

/* the number a chart's value starts with, and the words after it: "1,999.50 dollars" -> 1999.5, " dollars" */
static void chart_number(const char *text, Point *p) {
    size_t n = strlen(text), k = 0;
    char *t = pl_alloc_text(n + 1);
    for (size_t i = 0; i < n; i++)
        if (text[i] != ',') t[k++] = text[i];
    t[k] = 0;
    const char *q = t;
    p->v = 0.0, p->tail = "", p->places = 0;
    if (*q == '-') q++;
    if (*q < '0' || *q > '9') return;
    while (*q >= '0' && *q <= '9') q++;
    if (*q == '.' && q[1] >= '0' && q[1] <= '9') {
        const char *d = ++q;
        while (*q >= '0' && *q <= '9') q++;
        p->places = (int)(q - d);
    }
    if (*q == 'e' && (q[1] == '+' || q[1] == '-') && q[2] >= '0' && q[2] <= '9') {
        q += 2;
        while (*q >= '0' && *q <= '9') q++;
    }
    char *num = pl_alloc_text((size_t)(q - t) + 1);
    memcpy(num, t, (size_t)(q - t));
    num[q - t] = 0;
    p->v = strtod(num, NULL);
    p->tail = q;
}

/* a value as a chart writes it: 1,240, 2.5; money with its places and name: 19.90 dollars */
static void put_chart_text(Buf *b, double v, const char *tail, int places) {
    char tmp[512];
    if (!*tail) {               /* 1,240.0 -> 1,240; -0 -> 0 */
        char *s = pl_format_number(v, 0, 0, 0);
        size_t n = strlen(s);
        if (n >= 2 && !strcmp(s + n - 2, ".0")) s[n - 2] = 0;
        put_html(b, strcmp(s, "-0") ? s : "0");
        return;
    }
    snprintf(tmp, sizeof tmp, "%.*f", places, v);
    char *s = tmp;
    if (*s == '-' && strspn(s, "-0.") == strlen(s)) s++;       /* -0.00 -> 0.00 */
    put_html(b, pl_group_digits(s));
    put_html(b, tail);
}

static void put_num(Buf *b, const char *format, double v) {
    char tmp[512];
    snprintf(tmp, sizeof tmp, format, v);
    buf_puts(b, tmp);
}

static int64_t chart_points(List *l, Point **out) {
    Point *ps = pl_alloc((size_t)(l->len + 1) * sizeof(Point));
    int64_t n = 0;
    for (int64_t i = 0; i < l->len; i++) {
        const char *text = part(l, i), *tab = strrchr(text, '\t');
        char *label;
        if (tab) {
            label = pl_alloc_text((size_t)(tab - text) + 1);
            memcpy(label, text, (size_t)(tab - text));
            label[tab - text] = 0;
        } else label = (char *)text;
        Point p;
        chart_number(tab ? tab + 1 : "", &p);
        int64_t j = 0;
        while (j < n && strcmp(ps[j].label, label)) j++;
        if (j < n) ps[j].v += p.v;
        else {
            p.label = label;
            ps[n++] = p;
        }
    }
    *out = ps;
    return n;
}

/* the step between the lines of a chart: 1, 2, 2.5 or 5 times a power of ten, at least raw */
static double nice_step(double raw) {
    double mag = 1.0;
    while (mag * 10 <= raw && mag < 1e300) mag *= 10;
    while (mag > raw && mag > 1e-300) mag /= 10;
    static const double ms[] = {1, 2, 2.5, 5};
    for (int i = 0; i < 4; i++)
        if (ms[i] * mag >= raw) return ms[i] * mag;
    return 10 * mag;
}

static void bar_chart(Buf *b, Point *ps, int64_t n) {
    double top = ps[0].v;
    for (int64_t i = 1; i < n; i++)
        if (ps[i].v > top) top = ps[i].v;
    buf_puts(b, "<div class=\"bars\">");
    for (int64_t i = 0; i < n; i++) {
        double w = top > 0 && ps[i].v > 0 ? ps[i].v / top * 100 : 0;
        buf_puts(b, "<div><span>");
        put_html(b, ps[i].label);
        buf_puts(b, "</span><span class=\"track\">");
        if (w > 0) put_num(b, "<i style=\"width:max(4px,%.2f%%)\"></i>", w);
        buf_puts(b, "</span><b>");
        put_chart_text(b, ps[i].v, ps[i].tail, ps[i].places);
        buf_puts(b, "</b></div>");
    }
    buf_puts(b, "</div>");
}

static void line_chart(Buf *b, Point *ps, int64_t n) {
    double lo = ps[0].v, hi = ps[0].v;     /* a line shows change, so it need not start at 0 (bars do) */
    for (int64_t i = 1; i < n; i++) {
        if (ps[i].v < lo) lo = ps[i].v;
        if (ps[i].v > hi) hi = ps[i].v;
    }
    if (hi == lo) lo = lo - 1, hi = hi + 1;
    double step = nice_step((hi - lo) / 4);
    lo = floor(lo / step) * step, hi = ceil(hi / step) * step;
    int compact = (lo < 0 ? -lo : lo) >= 10000 || (hi < 0 ? -hi : hi) >= 10000;
    double *xs = pl_alloc((size_t)n * sizeof(double)), *ys = pl_alloc((size_t)n * sizeof(double));
    for (int64_t i = 0; i < n; i++) {
        xs[i] = n == 1 ? 300.0 : (double)(i * 600) / (double)(n - 1);
        ys[i] = (hi - ps[i].v) / (hi - lo) * 200;
    }
    int64_t count = (int64_t)((hi - lo) / step + 0.5) + 1;
    Buf line = {0};
    buf_puts(&line, "");
    for (int64_t i = 0; i < n; i++) {
        if (i) buf_puts(&line, " ");
        put_num(&line, "%.2f", xs[i]);
        buf_puts(&line, ",");
        put_num(&line, "%.2f", ys[i]);
    }
    buf_puts(b, "<div class=\"line\"><div class=\"plot\"><svg viewBox=\"0 0 600 200\" "
                "preserveAspectRatio=\"none\" aria-hidden=\"true\">");
    for (int64_t k = 0; k < count; k++) {
        double y = (hi - (lo + (double)k * step)) / (hi - lo) * 200;
        put_num(b, "<line x1=\"0\" x2=\"600\" y1=\"%.2f\"", y);
        put_num(b, " y2=\"%.2f\"/>", y);
    }
    put_num(b, "<path class=\"area\" d=\"M%.2f,200.00", xs[0]);
    for (int64_t i = 0; i < n; i++) {
        put_num(b, "L%.2f", xs[i]);
        put_num(b, ",%.2f", ys[i]);
    }
    put_num(b, "L%.2f,200.00Z\"/><polyline points=\"", xs[n - 1]);
    buf_puts(b, line.p);
    buf_puts(b, "\"/></svg><div class=\"marks\" aria-hidden=\"true\">");
    for (int64_t k = 0; k < count; k++) {
        double t = lo + (double)k * step;
        put_num(b, "<span class=\"tick\" style=\"top:%.2f%%\">", (hi - t) / (hi - lo) * 100);
        if (compact) put_html(b, pl_format_number(t, 0, 0, 3));
        else put_chart_text(b, t, "", 0);
        buf_puts(b, "</span>");
    }
    put_num(b, "<i class=\"end\" style=\"left:%.2f%%", xs[n - 1] / 6);
    put_num(b, ";top:%.2f%%\"></i>", ys[n - 1] / 2);
    double width = n == 1 ? 100.0 : 100.0 / (double)(n - 1);
    for (int64_t i = 0; i < n; i++) {
        put_num(b, "<span class=\"hit\" style=\"left:%.2f%%", xs[i] / 6);
        put_num(b, ";width:%.2f%%", width);
        put_num(b, ";--y:%.2f%%\"><i></i><span class=\"tip\">", ys[i] / 2);
        put_html(b, ps[i].label);
        buf_puts(b, " <b>");
        put_chart_text(b, ps[i].v, ps[i].tail, ps[i].places);
        buf_puts(b, "</b></span></span>");
    }
    buf_puts(b, "</div></div><div class=\"xs\" aria-hidden=\"true\">");
    int64_t shown[3] = {0, (n - 1) / 2, n - 1}, m = n == 1 ? 1 : n >= 3 ? 3 : 2;
    if (n == 2) shown[1] = 1;
    for (int64_t j = 0; j < m; j++) {
        put_num(b, "<span style=\"left:%.2f%%\">", xs[shown[j]] / 6);
        put_html(b, ps[shown[j]].label);
        buf_puts(b, "</span>");
    }
    buf_puts(b, "</div><table class=\"sr\">");
    for (int64_t i = 0; i < n; i++) {
        buf_puts(b, "<tr><th>");
        put_html(b, ps[i].label);
        buf_puts(b, "</th><td>");
        put_chart_text(b, ps[i].v, ps[i].tail, ps[i].places);
        buf_puts(b, "</td></tr>");
    }
    buf_puts(b, "</table></div>");
}

#define CHART_COLORS 8      /* a pie shows at most this many slices; the rest are added up as "Other" */

static void pie_chart(Buf *b, Point *all, int64_t n) {
    Point *ps = pl_alloc((size_t)(n + 1) * sizeof(Point));
    int64_t k = 0;
    for (int64_t i = 0; i < n; i++) {           /* the positive ones, largest first (in order when the same) */
        if (!(all[i].v > 0)) continue;
        int64_t j = k;
        while (j > 0 && ps[j - 1].v < all[i].v) {
            ps[j] = ps[j - 1];
            j--;
        }
        ps[j] = all[i];
        k++;
    }
    if (k == 0) {
        buf_puts(b, "<p class=\"chart-none\">Nothing to show yet.</p>");
        return;
    }
    if (k > CHART_COLORS) {
        Point other = ps[CHART_COLORS - 1];
        other.label = "Other";
        other.v = 0;
        for (int64_t i = CHART_COLORS - 1; i < k; i++) other.v += ps[i].v;
        ps[CHART_COLORS - 1] = other;
        k = CHART_COLORS;
    }
    double total = 0, at = 0, gap = k > 1 ? 0.6 : 0.0;
    for (int64_t i = 0; i < k; i++) total += ps[i].v;
    buf_puts(b, "<div class=\"pie\"><div class=\"donut\"><svg viewBox=\"0 0 42 42\" aria-hidden=\"true\">");
    for (int64_t i = 0; i < k; i++) {
        double share = ps[i].v / total * 100, dash = share - gap > 0.2 ? share - gap : 0.2;
        char tmp[64];
        snprintf(tmp, sizeof tmp, "<circle class=\"c%d\"", (int)i + 1);
        buf_puts(b, tmp);
        put_num(b, " cx=\"21\" cy=\"21\" r=\"15.915\" stroke-dasharray=\"%.2f", dash);
        put_num(b, " %.2f\"", 100 - dash);
        put_num(b, " stroke-dashoffset=\"%.2f\"/>", 100 - at);
        at += share;
    }
    buf_puts(b, "</svg><div class=\"total\"><b>");
    if ((total < 0 ? -total : total) >= 100000) {        /* in short form, to fit in the ring */
        put_html(b, pl_format_number(total, 0, 0, 3));
        put_html(b, ps[0].tail);
    } else put_chart_text(b, total, ps[0].tail, ps[0].places);
    buf_puts(b, "</b><small>Total</small></div></div><ul class=\"legend\">");
    for (int64_t i = 0; i < k; i++) {
        char tmp[64];
        snprintf(tmp, sizeof tmp, "<li><i class=\"c%d\"></i><span>", (int)i + 1);
        buf_puts(b, tmp);
        put_html(b, ps[i].label);
        buf_puts(b, "</span><b>");
        put_chart_text(b, ps[i].v, ps[i].tail, ps[i].places);
        put_num(b, "</b><small>%.0f%%</small></li>", ps[i].v / total * 100);
    }
    buf_puts(b, "</ul></div>");
}

static void chart(Buf *b, const char *kind, List *l) {
    Point *ps;
    int64_t n = chart_points(l, &ps), finite = 1;
    for (int64_t i = 0; i < n; i++)
        if (!isfinite(ps[i].v)) finite = 0;
    if (n == 0 || !finite) buf_puts(b, "<p class=\"chart-none\">Nothing to show yet.</p>");
    else if (kind[0] == 'b') bar_chart(b, ps, n);
    else if (kind[0] == 'l') line_chart(b, ps, n);
    else pie_chart(b, ps, n);
}

#include "rest_api.h"
#undef nfields
#include "owned_records.h"
#define nfields (rq->nfields)
#include "typed_request.h"

static int route_coord(const char *s, double bound) {
    s += strspn(s, " \t\r\n");
    const char *start=s;
    if (*s=='+' || *s=='-') s++;
    size_t whole=strspn(s,"0123456789");
    s+=whole;
    if (*s=='.') {
        size_t frac=strspn(++s,"0123456789");
        if (!frac) return 0;
        s+=frac;
    } else if (!whole) return 0;
    if (s-start>64 || s[strspn(s," \t\r\n")]) return 0;
    double value=strtod(start,NULL);
    return value>=-bound && value<=bound;
}

char *pl_app_piece(const char *kind, List *l) {
    Buf b = {0};
    buf_puts(&b, "");
    kind = nz(kind);
    if (!strcmp(kind, "typed check")) return typed_check(part(l, 0), part(l, 1));
    if (!strcmp(kind, "websocket room")) {
        if (mfa_profile) { status = 404; return ""; }
        return ws_open(part(l, 0), !strcmp(part(l, 1), "account"));
    }
    if (!strcmp(kind, "websocket denied")) return ws_error(403,"{\"error\":\"Forbidden\"}");
    if (!strcmp(kind, "rest resource")) return rest_resource((char*)part(l, 0), part(l, 1));
    if (!strcmp(kind, "rest denied")) { rest_reply(403,"{\"error\":\"Forbidden\"}");return pl_strdup(""); }
    if (!strcmp(kind, "api json")) {
        forced_type = api_json_type;
        const char *data = part(l, 0);
        if (!strcmp(data, "null")) {
            status = 404;
            return pl_strdup("{\"error\":\"Not found\"}");
        }
        return pl_strdup(data);
    } else if (!strcmp(kind, "page start")) {
        buf_puts(&b, "<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">"
                     "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\"><title>");
        put_html(&b, part(l, 1));
        buf_puts(&b, " \xc2\xb7 ");
        put_html(&b, part(l, 0));
        buf_puts(&b, "</title><link rel=\"manifest\" href=\"/manifest.webmanifest\"><link rel=\"icon\" href=\"/icon.svg\"><style nonce=\"");
        buf_puts(&b, rq->nonce);
        buf_puts(&b, "\">");
        buf_puts(&b, APP_CSS);
        buf_puts(&b, "</style><style nonce=\"");
        buf_puts(&b, rq->nonce);
        buf_puts(&b, "\">:root{--accent:");
        put_html(&b, part(l, 3));
        buf_puts(&b, ";--ink:");
        put_html(&b, part(l, 4));
        buf_puts(&b, "}");
        buf_puts(&b, part(l, 8));
        buf_puts(&b, "</style>");
        if (*part(l, 7)) {
            buf_puts(&b, "<link rel=\"stylesheet\" href=\"");
            put_html(&b, part(l, 7));
            buf_puts(&b, "\">");
        }
        if (*part(l, 10)) {
            buf_puts(&b, "<script defer data-plain-components src=\"/components/");
            put_html(&b, part(l, 10));
            buf_puts(&b, "\"></script>");
        }
        buf_puts(&b, "</head><body class=\"");
        put_html(&b, part(l, 2));
        char live[48];
        snprintf(live, sizeof live, "\" data-live=\"%lld\"><main>", (long long)__atomic_load_n(&live_version, __ATOMIC_SEQ_CST));
        buf_puts(&b, live);
        is_app = 1;
        if (*part(l, 6)) {
            buf_puts(&b, "<div class=\"popup\" role=\"status\">");
            put_html(&b, part(l, 6));
            buf_puts(&b, "</div>");
        }
        buf_puts(&b, "<form method=\"post\"");
        if (*part(l, 9)) buf_puts(&b, " enctype=\"multipart/form-data\"");
        buf_puts(&b, " action=\"");
        put_html(&b, part(l, 5));
        buf_puts(&b, "\"><input type=\"hidden\" name=\"_back\" value=\"");
        put_html(&b, part(l, 5));
        buf_puts(&b, "\"><input type=\"hidden\" name=\"_csrf\" value=\"");
        buf_puts(&b, rq->token);
        buf_puts(&b, "\">");
    } else if (!strcmp(kind, "file box")) {
        const char *name = part(l, 1), *allowed = part(l, 3);
        buf_puts(&b, "<label for=\"");
        put_html(&b, name);
        buf_puts(&b, "\">");
        put_html(&b, part(l, 0));
        buf_puts(&b, "</label><input type=\"file\" id=\"");
        put_html(&b, name);
        buf_puts(&b, "\" name=\"");
        put_html(&b, name);
        buf_puts(&b, "\" accept=\".");
        for (; *allowed; allowed++) {
            buf_putc(&b, *allowed);
            if (*allowed == ',') buf_putc(&b, '.');
        }
        buf_puts(&b, "\" data-file-limit=\"");
        put_html(&b, part(l, 2));
        buf_puts(&b, "\">");
    } else if (!strcmp(kind, "fragment start")) {
        rq->fragment_page = 1;
        buf_puts(&b, "<div data-plain-fragment=\"");
        put_html(&b, part(l, 0));
        buf_puts(&b, "\">");
    } else if (!strcmp(kind, "fragment end")) {
        buf_puts(&b, "</div><!--plain-fragment-end-->");
    } else if (!strcmp(kind, "page end")) {
        int64_t n = atoll(part(l, 1)), icons = l->len == 3 + 3 * n;     /* when a screen has an icon */
        buf_puts(&b, "</form></main>");
        if (n > 0) {
            buf_puts(&b, "<nav class=\"bar\" aria-label=\"Screens\">");
            if (*part(l, l->len - 1)) {
                buf_puts(&b, "<b class=\"brand\">");
                put_html(&b, part(l, l->len - 1));
                buf_puts(&b, "</b>");
            }
            for (int64_t i = 0; i < n; i++) {
                buf_puts(&b, "<a href=\"");
                put_html(&b, part(l, 2 + n + i));
                buf_puts(&b, "\"");
                if (!strcmp(part(l, 2 + n + i), part(l, 0))) buf_puts(&b, " class=\"here\" aria-current=\"page\"");
                buf_puts(&b, ">");
                if (icons) put_icon(&b, part(l, 2 + 2 * n + i));
                put_html(&b, part(l, 2 + i));
                buf_puts(&b, "</a>");
            }
            buf_puts(&b, "</nav>");
        }
        if (rq->visitor_zone) buf_puts(&b, "<span id=\"plain-zone-needed\" hidden></span>");
        buf_puts(&b, "<script nonce=\"");
        buf_puts(&b, rq->nonce);
        buf_puts(&b, "\">");
        buf_puts(&b, APP_JS);
        buf_puts(&b, "</script></body></html>");
    } else if (!strcmp(kind, "table start") || !strcmp(kind, "list start")) {
        int list = kind[0] == 'l';
        if (list)
            buf_puts(&b, "<div class=\"table\" data-table data-record-list><input type=\"search\" class=\"search\" placeholder=\"Search\" "
                         "aria-label=\"Search the list\" hidden><div class=\"scroll\"><div class=\"list-heads\">");
        else
        buf_puts(&b, "<div class=\"table\" data-table><input type=\"search\" class=\"search\" placeholder=\"Search\" "
                     "aria-label=\"Search the table\" hidden><div class=\"scroll\"><table><thead><tr>");
        for (int64_t i = 0; i < l->len; i++) {
            buf_puts(&b, list ? "<span><button type=\"button\">" : "<th scope=\"col\"><button type=\"button\">");
            put_html(&b, part(l, i));
            buf_puts(&b, list ? "</button></span>" : "</button></th>");
        }
        buf_puts(&b, list ? "</div><ul aria-label=\"Records\">" : "</tr></thead><tbody>");
        rq->table_count = 0;
        rq->table_offset = page.n + (replies != 0) + b.n;
    } else if (!strcmp(kind, "table row") || !strcmp(kind, "list row")) {
        int list = kind[0] == 'l';
        rq->table_count++;
        const char *kinds = part(l, 0);
        buf_puts(&b, list ? "<li>" : "<tr>");
        for (int64_t i = 1; i < l->len; i++) {
            if ((size_t)(i - 1) < strlen(kinds) && kinds[i - 1] == 'b') {
                buf_puts(&b, list ? "<span>" : "<td>");
                put_badge(&b, part(l, i));
            } else {
                buf_puts(&b, is_numeral(part(l, i)) ? (list ? "<span class=\"num\">" : "<td class=\"num\">") : (list ? "<span>" : "<td>"));
                put_html(&b, part(l, i));
            }
            buf_puts(&b, list ? "</span>" : "</td>");
        }
        buf_puts(&b, list ? "</li>" : "</tr>");
    } else if (!strcmp(kind, "table link row") || !strcmp(kind, "list link row")) {   /* the first cell is the link; app.js lets the row open it */
        int list = kind[0] == 'l';
        rq->table_count++;
        const char *kinds = part(l, 1);
        buf_puts(&b, list ? "<li class=\"opens-row\">" : "<tr class=\"opens-row\">");
        for (int64_t i = 2; i < l->len; i++) {
            int bad = (size_t)(i - 2) < strlen(kinds) && kinds[i - 2] == 'b';
            buf_puts(&b, !bad && is_numeral(part(l, i)) ? (list ? "<span class=\"num\">" : "<td class=\"num\">") : (list ? "<span>" : "<td>"));
            if (i == 2) {
                buf_puts(&b, "<a class=\"row-link\" href=\"");
                put_html(&b, part(l, 0));
                buf_puts(&b, "\">");
            }
            if (bad) put_badge(&b, part(l, i));
            else put_html(&b, part(l, i));
            if (i == 2) buf_puts(&b, "</a>");
            buf_puts(&b, list ? "</span>" : "</td>");
        }
        buf_puts(&b, list ? "</li>" : "</tr>");
    } else if (!strcmp(kind, "not found")) {        /* the screen for a thing that is not there */
        status = 404;
    } else if (!strcmp(kind, "not allowed")) {      /* a screen the visitor's role may not open */
        status = 403;
    } else if (!strcmp(kind, "table end") || !strcmp(kind, "list end")) {
        /* Only the escaped table pieces can occur here. Keep large bodies inert until windowed. */
        if (rq->table_count > 100 && rq->table_offset <= page.n) {
            const char *open = "<noscript data-plain-records>";
            size_t start = rq->table_offset, end = page.n;
            buf_puts(&page, open);
            memmove(page.p + start + strlen(open), page.p + start, end - start);
            memcpy(page.p + start, open, strlen(open));
            buf_puts(&b, "</noscript>");
        }
        if (kind[0] == 'l') buf_puts(&b, "</ul>");
        else buf_puts(&b, "</tbody></table>");
        buf_puts(&b, "</div><p class=\"none\" hidden>Nothing matches the search.</p></div>");
    } else if (!strcmp(kind, "dependent start")) {
        buf_puts(&b, "<fieldset data-repeat-controller=\"");
        put_html(&b, part(l, 0));
        buf_puts(&b, "\" data-repeat-when=\"");
        put_html(&b, part(l, 1));
        buf_puts(&b, l->len > 2 ? "\" hidden disabled>" : "\">");
    } else if (!strcmp(kind, "dependent end")) {
        buf_puts(&b, "</fieldset>");
    } else if (!strcmp(kind, "choice refresh")) {
        buf_puts(&b, "<button type=\"submit\" formaction=\"");
        put_html(&b, part(l, 0));
        buf_puts(&b, "\" formnovalidate data-repeat-refresh>Show fields</button>");
    } else if (!strcmp(kind, "group start")) {
        buf_puts(&b, "<div class=\"");
        put_html(&b, part(l, 0));
        buf_puts(&b, "\">");
    } else if (!strcmp(kind, "group end") || !strcmp(kind, "tabs end")) {
        buf_puts(&b, "</div>");
    } else if (!strcmp(kind, "tabs start")) {           /* app.js moves between the tabs and keeps the choice */
        buf_puts(&b, "<div class=\"tabs\"><div class=\"tablist\" role=\"tablist\">");
        for (int64_t i = 0; i < l->len; i++) {
            buf_puts(&b, i == 0 ? "<button type=\"button\" role=\"tab\" aria-selected=\"true\">"
                                : "<button type=\"button\" role=\"tab\" aria-selected=\"false\" tabindex=\"-1\">");
            put_html(&b, part(l, i));
            buf_puts(&b, "</button>");
        }
        buf_puts(&b, "</div>");
    } else if (!strcmp(kind, "tab start")) {
        buf_puts(&b, *part(l, 0) ? "<section class=\"panel\" role=\"tabpanel\">" : "<section class=\"panel\" role=\"tabpanel\" hidden>");
    } else if (!strcmp(kind, "tab end")) {
        buf_puts(&b, "</section>");
    } else if (!strcmp(kind, "fold start")) {
        buf_puts(&b, "<details class=\"fold\"><summary>");
        put_html(&b, part(l, 0));
        buf_puts(&b, "</summary><div class=\"fold-body\">");
    } else if (!strcmp(kind, "fold end")) {
        buf_puts(&b, "</div></details>");
    } else if (!strcmp(kind, "dialog start")) {         /* the button that opens it, then the dialog */
        buf_puts(&b, "<button type=\"button\" class=\"opens\">");
        put_icon(&b, part(l, 1));
        put_html(&b, part(l, 0));
        buf_puts(&b, "</button><dialog class=\"dialog\" aria-label=\"");
        put_html(&b, part(l, 0));
        buf_puts(&b, "\"><header><h2>");
        put_html(&b, part(l, 0));
        buf_puts(&b, "</h2><button type=\"button\" class=\"close\" aria-label=\"Close\">");
        put_icon(&b, "close");
        buf_puts(&b, "</button></header>");
    } else if (!strcmp(kind, "dialog end")) {
        buf_puts(&b, "</dialog>");
    } else if (!strcmp(kind, "screen name")) {      /* a screen without a heading: its name, for screen readers */
        buf_puts(&b, "<h1 class=\"sr\">");
        put_html(&b, part(l, 0));
        buf_puts(&b, "</h1>");
    } else if (!strcmp(kind, "heading") || !strcmp(kind, "title") || !strcmp(kind, "text")) {
        const char *tag = kind[0] == 'h' ? "h1" : kind[1] == 'i' ? "h2" : "p";
        buf_puts(&b, "<"), buf_puts(&b, tag), buf_puts(&b, ">");
        put_icon(&b, part(l, 1));
        put_html(&b, part(l, 0));
        buf_puts(&b, "</"), buf_puts(&b, tag), buf_puts(&b, ">");
    } else if (!strcmp(kind, "card") || !strcmp(kind, "link card")) {
        List rest = *l;                     /* a link card: its address, then the parts of a card */
        int link = kind[0] == 'l';
        if (link) {
            buf_puts(&b, "<a class=\"card link-card\" href=\"");
            put_html(&b, part(l, 0));
            buf_puts(&b, "\">");
            rest.items = l->items + 1, rest.len = l->len - 1;
            l = &rest;
        }
        const char *kinds = part(l, 0), *bar = strchr(kinds, '|');     /* "tb|server": the lines, then the icon */
        const char *sign = bar ? bar + 1 : "";
        size_t nk = bar ? (size_t)(bar - kinds) : strlen(kinds);
        if (!link) buf_puts(&b, "<div class=\"card\">");
        if (l->len == 1 || (nk > 0 && kinds[0] == 'b')) put_icon(&b, sign);
        for (int64_t i = 1; i < l->len; i++) {
            if ((size_t)(i - 1) < nk && kinds[i - 1] == 'b') {
                put_badge(&b, part(l, i));
                continue;
            }
            buf_puts(&b, i == 1 ? "<strong>" : "<span>");
            if (i == 1) put_icon(&b, sign);
            put_html(&b, part(l, i));
            buf_puts(&b, i == 1 ? "</strong>" : "</span>");
        }
        buf_puts(&b, link ? "</a>" : "</div>");
    } else if (!strcmp(kind, "badge")) {
        put_badge(&b, part(l, 0));
    } else if (!strcmp(kind, "bar chart") || !strcmp(kind, "line chart") || !strcmp(kind, "pie chart")) {
        chart(&b, kind, l);
    } else if (!strcmp(kind, "chart start")) {
        buf_puts(&b, "<figure class=\"chart\">");
        if (*part(l, 0)) {
            buf_puts(&b, "<figcaption>");
            put_html(&b, part(l, 0));
            buf_puts(&b, "</figcaption>");
        }
    } else if (!strcmp(kind, "chart end")) {
        buf_puts(&b, "</figure>");
    } else if (!strcmp(kind, "ring")) {
        double v = number_of(part(l, 0)), t = number_of(part(l, 1));
        int64_t done = t <= 0 ? 0 : (int64_t)(v / t * 1000);
        if (done < 0) done = 0;
        if (done > 1000) done = 1000;
        int64_t dash = done * 32673 / 1000;
        char tmp[64];
        snprintf(tmp, sizeof tmp, "%lld.%02lld", (long long)(dash / 100), (long long)(dash % 100));
        buf_puts(&b, "<div class=\"ring\"><svg viewBox=\"0 0 120 120\" aria-hidden=\"true\"><circle class=\"track\" cx=\"60\" cy=\"60\" r=\"52\"/>"
                     "<circle class=\"done\" cx=\"60\" cy=\"60\" r=\"52\" stroke-dasharray=\"");
        buf_puts(&b, tmp);
        buf_puts(&b, " 326.73\"/></svg><div><b>");
        put_html(&b, part(l, 0));
        buf_puts(&b, "</b><small>/ ");
        put_html(&b, part(l, 1));
        buf_puts(&b, "</small>");
        if (*part(l, 2)) {
            buf_puts(&b, "<span>");
            put_html(&b, part(l, 2));
            buf_puts(&b, "</span>");
        }
        buf_puts(&b, "</div></div>");
    } else if (!strcmp(kind, "stat")) {
        buf_puts(&b, "<div class=\"stat\"><span>");
        put_icon(&b, part(l, 2));
        put_html(&b, part(l, 0));
        buf_puts(&b, "</span><b>");
        put_html(&b, part(l, 1));
        buf_puts(&b, "</b></div>");
    } else if (!strcmp(kind, "picture")) {
        buf_puts(&b, "<img src=\"");
        put_html(&b, part(l, 0));
        buf_puts(&b, "\" alt=\"");
        put_html(&b, part(l, 1));
        buf_puts(&b, "\">");
    } else if (!strcmp(kind, "link")) {
        buf_puts(&b, "<a class=\"link\" href=\"");
        put_html(&b, part(l, 1));
        buf_puts(&b, "\">");
        put_icon(&b, part(l, 2));
        put_html(&b, part(l, 0));
        buf_puts(&b, "</a>");
    } else if (!strcmp(kind, "button")) {
        buf_puts(&b, "<button type=\"submit\" formaction=\"");
        put_html(&b, part(l, 1));
        if (*part(l, 3)) {                              /* ask "..." first: app.js asks before sending */
            buf_puts(&b, "\" data-ask=\"");
            put_html(&b, part(l, 3));
        }
        buf_puts(&b, "\"");
        if (!strcmp(part(l, 4), "none")) {               /* the boxes its tap uses that check themselves */
            buf_puts(&b, " formnovalidate");
        } else if (*part(l, 4)) {
            buf_puts(&b, " data-checks=\"");
            put_html(&b, part(l, 4));
            buf_puts(&b, "\"");
        }
        if (!strcmp(part(l, 5), "danger")) buf_puts(&b, " class=\"danger\"");   /* its tap removes the thing of its screen */
        buf_puts(&b, ">");
        put_icon(&b, part(l, 2));
        put_html(&b, part(l, 0));
        buf_puts(&b, "</button>");
    } else if (!strcmp(kind, "text box") || !strcmp(kind, "number box") || !strcmp(kind, "decimal box") ||
               !strcmp(kind, "password box")) {
        const char *value = part(l, 2);
        const char *typ = kind[0] == 't' ? "" : kind[0] == 'n' ? " type=\"number\" inputmode=\"numeric\""
                                                               : " type=\"number\" inputmode=\"decimal\" step=\"any\"";
        if (kind[0] == 'p') {          /* never written back into the page; a box with a length is for a new one */
            int fresh = 0;
            for (int64_t i = 4; i < l->len;) {
                const char *r = part(l, i);
                fresh |= !strcmp(r, "letters");
                i += !strcmp(r, "required") || !strcmp(r, "number") ? 2 : !strcmp(r, "like") ? 3 : 4;
            }
            typ = fresh ? " type=\"password\" autocomplete=\"new-password\""
                        : " type=\"password\" autocomplete=\"current-password\"";
            value = "";
        }
        if (kind[0] != 't' && kind[0] != 'p' && (!strcmp(value, "0") || !strcmp(value, "0.0"))) value = ""; /* empty */
        buf_puts(&b, "<label>");
        put_html(&b, part(l, 0));
        buf_puts(&b, "<input name=\"");
        put_html(&b, part(l, 1));
        buf_puts(&b, "\"");
        buf_puts(&b, typ);
        for (int64_t i = 4; i < l->len;) {              /* what it checks: each rule, then its message */
            const char *r = part(l, i);
            if (!strcmp(r, "required") || !strcmp(r, "number")) {
                buf_puts(&b, r[0] == 'r' ? " required data-required=\"" : " data-number=\"");
                put_html(&b, part(l, i + 1));
                buf_puts(&b, "\"");
                i += 2;
            } else if (!strcmp(r, "matching")) {
                buf_puts(&b, " data-matching=\"");
                put_html(&b, part(l, i + 1));
                buf_puts(&b, "\" data-matching-message=\"");
                put_html(&b, part(l, i + 2));
                buf_puts(&b, "\"");
                i += 3;
            } else if (!strcmp(r, "like")) {
                buf_puts(&b, " data-like=\"");
                put_html(&b, part(l, i + 1));
                buf_puts(&b, "\" data-like-message=\"");
                put_html(&b, part(l, i + 2));
                buf_puts(&b, "\"");
                i += 3;
            } else {
                buf_puts(&b, !strcmp(r, "from") ? " min=\"" : " minlength=\"");
                put_html(&b, part(l, i + 1));
                buf_puts(&b, !strcmp(r, "from") ? "\" max=\"" : "\" maxlength=\"");
                put_html(&b, part(l, i + 2));
                buf_puts(&b, "\" data-range=\"");
                put_html(&b, part(l, i + 3));
                buf_puts(&b, "\"");
                i += 4;
            }
        }
        if (l->len > 3) {
            buf_puts(&b, " aria-describedby=\"m-");
            put_html(&b, part(l, 1));
            buf_puts(&b, *part(l, 3) ? "\" aria-invalid=\"true\"" : "\"");
        }
        buf_puts(&b, " value=\"");
        put_html(&b, value);
        buf_puts(&b, "\"></label>");
        if (l->len > 3) {                                /* the message of a wrong tap, or of app.js */
            buf_puts(&b, "<small class=\"problem\" id=\"m-");
            put_html(&b, part(l, 1));
            buf_puts(&b, "\" aria-live=\"polite\">");
            put_html(&b, part(l, 3));
            buf_puts(&b, "</small>");
        }
    } else if (!strcmp(kind, "routemap")) {
        buf_puts(&b, "<section data-route-map aria-label=\"Route map and stops\"><div data-route-visual hidden></div>"
                     "<p data-route-note role=\"status\" hidden></p><h2>Route stops</h2><ol>");
        for(int64_t i=0;i+3<pl_list_len(l);i+=4){
            buf_puts(&b,"<li data-lat=\"");put_html(&b,part(l,i+1));
            buf_puts(&b,"\" data-lon=\"");put_html(&b,part(l,i+2));
            buf_puts(&b,"\"><a href=\"");put_html(&b,part(l,i+3));
            buf_puts(&b,"\">");put_html(&b,part(l,i));buf_puts(&b,"</a> <span>(");
            put_html(&b,part(l,i+1));buf_puts(&b,", ");put_html(&b,part(l,i+2));
            buf_puts(&b,")</span>");
            if(!route_coord(part(l,i+1),90)||!route_coord(part(l,i+2),180))
                buf_puts(&b," <strong>Invalid coordinates. Latitude must be -90 to 90 and longitude -180 to 180.</strong>");
            buf_puts(&b,"</li>");
        }
        buf_puts(&b,"</ol></section>");
    } else if (!strcmp(kind, "keyedpicker")) {
        buf_puts(&b, "<div data-keyed-picker=\"");
        put_html(&b, part(l, 0));
        buf_puts(&b, "\" data-picker-event=\"");
        put_html(&b, part(l, 3));
        buf_puts(&b, "\">");
        const char *optimistic = getenv("PLAIN_EXPERIMENTAL_OPTIMISTIC_PICKER");
        if (optimistic && !strcmp(optimistic, "1") && !strncmp(part(l, 3), "optimistic-", 11)) {
            buf_puts(&b, "<p>Current: <strong data-picker-display>");
            put_html(&b, part(l, 1));
            buf_puts(&b, "</strong></p>");
        }
        buf_puts(&b, "<label>");
        put_html(&b, part(l, 2));
        buf_putc(&b, ' ');
        put_html(&b, part(l, 0));
        buf_puts(&b, "<select>");
        for (int64_t i = 4; i < l->len; ++i) {
            buf_puts(&b, strcmp(part(l, 1), part(l, i)) ? "<option value=\"" : "<option selected value=\"");
            put_html(&b, part(l, i));
            buf_puts(&b, "\">");
            put_html(&b, part(l, i));
            buf_puts(&b, "</option>");
        }
        buf_puts(&b, "</select></label><button type=\"button\" data-picker-save>Save choice</button>"
                     "<output aria-live=\"polite\"></output></div>");
    } else if (!strcmp(kind, "choice")) {
        buf_puts(&b, "<label>");
        put_html(&b, part(l, 0));
        buf_puts(&b, "<select name=\"");
        put_html(&b, part(l, 1));
        buf_puts(&b, "\">");
        for (int64_t i = 3; i < l->len; i++) {
            buf_puts(&b, strcmp(part(l, i), part(l, 2)) ? "<option>" : "<option selected>");
            put_html(&b, part(l, i));
            buf_puts(&b, "</option>");
        }
        buf_puts(&b, "</select></label>");
    }
    return buf_take(&b);
}
