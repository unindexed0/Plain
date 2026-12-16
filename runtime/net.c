/* HTTP requests over libcurl: "fetch ... into page" and "send ... to ...". */
#ifdef PL_HTTP_PRIVATE
#define GC_THREADS
#include <gc.h>
#define PL_WITH_CURL_MULTI
#endif
#define PL_WITH_CURL
#include "libs.h"
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include "plain_rt.h"

static size_t on_data(char *p, size_t size, size_t n, void *ud) {
    buf_put(ud, p, size * n);
    return size * n;
}

static int have_curl;
static pthread_once_t curl_once = PTHREAD_ONCE_INIT;

static void net_start(void) {
    have_curl = pl_load_curl();
    if (have_curl) curl_global_init(CURL_GLOBAL_DEFAULT);
}

static int loopback(const char *p) {
    if (!strncmp(p, "localhost", 9) || !strncmp(p, "127.0.0.1", 9)) p += 9;
    else return 0;
    if (*p == ':') {
        p++;
        size_t digits = strspn(p, "0123456789");
        if (!digits) return 0;
        p += digits;
    }
    return !*p || strchr("/?#", *p) != NULL;
}

static int header_destination(const char *url) {
    return !strncmp(url, "https://", 8) || (!strncmp(url, "http://", 7) && loopback(url + 7));
}

/* No curl handles survive into result processing. Keep this record and the
 * URL rooted until finish_response runs inside the calling job's error trap.
 * The custom-header path must never disclose a URL in diagnostics. */
typedef struct {
    Buf body;
    CURLcode rc;
    long status;
} HttpResponse;

static char *finish_response(HttpResponse *response, const char *url, int custom_header) {
    if (custom_header) {
        if (response->rc != CURLE_OK) pl_fail_kind("network", "I couldn't finish the request with a custom header.");
        if (response->status >= 300) pl_fail_kind("network", "The request with a custom header failed with status %ld.", response->status);
    }
    if (response->rc != CURLE_OK) pl_fail_kind("network", "I couldn't reach %s.", url);
    if (response->status >= 400) pl_fail_kind("network", "The request to %s failed with status %ld.", url, response->status);
    return buf_take(&response->body);
}

/* Caller owns both records and must keep them, along with borrowed POST data,
 * at stable addresses for the entire transfer. The multi owner must detach
 * the easy handle before calling release_request. */
typedef struct {
    CURL *easy;
    struct curl_slist *headers;
} HttpTransfer;

static void release_request(HttpTransfer *transfer) {
    curl_easy_cleanup(transfer->easy);
    curl_slist_free_all(transfer->headers);
    *transfer = (HttpTransfer){0};
}

/* Validated inputs, fresh easy handle. The caller owns partial state on failure. */
static int stage_request(HttpTransfer *transfer, HttpResponse *response, const char *url,
                         const char *body, const char *type, long timeout,
                         const char *name, const char *value) {
    CURL *c = transfer->easy;
    Buf header = {0};
    struct curl_slist *h = NULL;
    if (curl_easy_setopt(c, CURLOPT_URL, url) != CURLE_OK) return 0;
    if (curl_easy_setopt(c, CURLOPT_FOLLOWLOCATION, name ? 0L : 1L) != CURLE_OK) return 0;
    if (curl_easy_setopt(c, CURLOPT_WRITEFUNCTION, on_data) != CURLE_OK) return 0;
    if (curl_easy_setopt(c, CURLOPT_WRITEDATA, &response->body) != CURLE_OK) return 0;
    if (curl_easy_setopt(c, CURLOPT_TIMEOUT, timeout) != CURLE_OK) return 0;
    if (curl_easy_setopt(c, CURLOPT_NOSIGNAL, 1L) != CURLE_OK) return 0;
    if (body) {
        buf_puts(&header, "Content-Type: ");
        buf_puts(&header, type);
        transfer->headers = h = curl_slist_append(NULL, header.p);
        if (!h) return 0;
        if (curl_easy_setopt(c, CURLOPT_POSTFIELDS, body) != CURLE_OK) return 0;
        if (curl_easy_setopt(c, CURLOPT_POSTFIELDSIZE, (long)strlen(body)) != CURLE_OK) return 0;
    }
    if (name) {
        header.n = 0;
        if (header.p) header.p[0] = 0;
        buf_puts(&header, name);
        buf_puts(&header, *value ? ": " : ";");
        buf_puts(&header, value);
        struct curl_slist *extended = curl_slist_append(h, header.p);
        if (!extended) return 0;
        transfer->headers = h = extended;
    }
    if (h && curl_easy_setopt(c, CURLOPT_HTTPHEADER, h) != CURLE_OK) return 0;
    return 1;
}

static HttpTransfer prepare_request(HttpResponse *response, const char *url, const char *body,
                                    const char *type, long timeout, const char *name, const char *value) {
    pthread_once(&curl_once, net_start);
    if (!have_curl) pl_fail_kind("network", PL_NO_CURL);
    if (name) {
        if (!header_destination(url))
            pl_fail_kind("network", "A request with a custom header needs HTTPS or a loopback HTTP address.");
        for (const unsigned char *p = (const unsigned char *)value; *p; p++) {
            if (*p < 32 || *p > 126) pl_fail_kind("network", "A request header value must use printable ASCII.");
        }
    }
    CURL *c = curl_easy_init();
    if (!c) {
        if (name) pl_fail_kind("network", "I couldn't finish the request with a custom header.");
        pl_fail_kind("network", "I couldn't reach %s.", url);
    }
    HttpTransfer transfer = {c, NULL};
    if (!stage_request(&transfer, response, url, body, type, timeout, name, value)) {
        release_request(&transfer);
        if (name) pl_fail_kind("network", "I couldn't finish the request with a custom header.");
        pl_fail_kind("network", "I couldn't prepare the request to %s.", url);
    }
    return transfer;
}

static void capture_response(HttpResponse *response, CURL *easy, CURLcode result) {
    response->rc = result;
    response->status = 0;
    curl_easy_getinfo(easy, CURLINFO_RESPONSE_CODE, &response->status);
}

static char *request(const char *url, const char *body, const char *type, long timeout, int attempts,
                     const char *name, const char *value) {
    url = nz(url);
    HttpResponse response = {0};
    HttpTransfer transfer = prepare_request(&response, url, body, type, timeout, name, value);
    CURL *c = transfer.easy;
    PlTrace trace = {0};
    pl_trace_begin(&trace, PL_TRACE_CLIENT, NULL);
    /* Custom-header requests already refuse redirects. Add our context only
     * on direct IPv4 loopback, never forward it through a proxy or override
     * a traceparent the author deliberately supplied. */
    if (trace.op && name && strcasecmp(name, "traceparent") &&
        !strncmp(url, "http://127.0.0.1", 16) && loopback(url + 7) &&
        curl_easy_setopt(c, CURLOPT_PROXY, "") == CURLE_OK) {
        char header[80];
        snprintf(header, sizeof header, "traceparent: %s", trace.context);
        struct curl_slist *extended = curl_slist_append(transfer.headers, header);
        if (extended) {
            transfer.headers = extended;
            curl_easy_setopt(c, CURLOPT_HTTPHEADER, extended);
        }
    }
    for (int attempt = 0; ; attempt++) {
        response.body.n = 0;
        if (response.body.p) response.body.p[0] = 0;
        capture_response(&response, c, curl_easy_perform(c));
        /* libcurl transient errors: proxy/host lookup, connect, interrupted transfer,
           timeout, empty response, send/receive failure, and an HTTP/2 stream reset. */
        int retry = response.rc == 0 ? response.status == 429 || (response.status >= 500 && response.status <= 599) :
                    response.rc == 5 || response.rc == 6 || response.rc == 7 || response.rc == 18 || response.rc == 28 ||
                    response.rc == 52 || response.rc == 55 || response.rc == 56 || response.rc == 92;
        if (!retry || attempt + 1 >= attempts) break;
        unsigned jitter;
        pl_random_bytes(&jitter, sizeof jitter);
        unsigned ms = (50 + jitter % 51) * (1u << attempt);
        struct timespec pause = {.tv_sec = ms / 1000, .tv_nsec = (long)(ms % 1000) * 1000000};
        while (nanosleep(&pause, &pause) < 0 && errno == EINTR) {}
    }
    release_request(&transfer);
    pl_trace_end(&trace, response.rc != CURLE_OK || response.status >= (name ? 300 : 400));
    return finish_response(&response, url, name != NULL);
}

char *pl_fetch_with(const char *url, int64_t timeout, int64_t attempts) {
    return request(url, NULL, NULL, (long)timeout, (int)attempts, NULL, NULL);
}

char *pl_fetch_header(const char *url, int64_t timeout, int64_t attempts, const char *name, const char *value) {
    return request(url, NULL, NULL, (long)timeout, (int)attempts, name, value);
}

char *pl_fetch(const char *url) { return pl_fetch_with(url, 60, 1); }

/* json: 1 always JSON, 2 JSON if the text looks like it */
char *pl_post_header(const char *body, const char *url, int32_t json, int64_t timeout, int64_t attempts,
                     const char *name, const char *value) {
    body = nz(body);
    const char *p = body;
    while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') p++;
    int is_json = json == 1 || (json == 2 && (*p == '{' || *p == '['));
    return request(url, body, is_json ? "application/json" : "text/plain; charset=utf-8", (long)timeout, (int)attempts,
                   name, value);
}

char *pl_post_with(const char *body, const char *url, int32_t json, int64_t timeout, int64_t attempts) {
    return pl_post_header(body, url, json, timeout, attempts, NULL, NULL);
}

char *pl_post(const char *body, const char *url, int32_t json) { return pl_post_with(body, url, json, 60, 1); }

char *pl_new_id(const char *prefix);

static int letter_or_digit(unsigned char c) {
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9');
}

static int mailbox(const char *address) {
    const char *at = strchr(address, '@');
    if (!at || at == address || at - address > 64 || strlen(address) > 254) return 0;
    int dot = 1;
    for (const unsigned char *p = (const unsigned char *)address; p < (const unsigned char *)at; p++) {
        if (*p == '.') {
            if (dot) return 0;
            dot = 1;
        } else {
            if (!letter_or_digit(*p) && !strchr("_%+-", *p)) return 0;
            dot = 0;
        }
    }
    if (dot) return 0;
    for (const char *p = at + 1; ; ) {
        const char *end = p + strcspn(p, ".");
        if (p == end || end - p > 63 || !letter_or_digit(*p) || !letter_or_digit(end[-1])) return 0;
        for (const char *q = p; q < end; q++) if (!letter_or_digit(*q) && *q != '-') return 0;
        if (!*end) return 1;
        p = end + 1;
    }
}

static void base64(Buf *out, const unsigned char *text, size_t n) {
    static const char chars[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    for (size_t i = 0; i < n; i += 3) {
        unsigned a = text[i], b = i + 1 < n ? text[i + 1] : 0, c = i + 2 < n ? text[i + 2] : 0;
        buf_putc(out, chars[a >> 2]);
        buf_putc(out, chars[(a & 3) << 4 | b >> 4]);
        buf_putc(out, i + 1 < n ? chars[(b & 15) << 2 | c >> 6] : '=');
        buf_putc(out, i + 2 < n ? chars[c & 63] : '=');
    }
}

static void write_outbox(const Buf *message) {
    const char *error = "The program couldn't write the email to the outbox.";
    if (mkdir(".plain-outbox", 0700) && errno != EEXIST) pl_fail_kind("email", "%s", error);
    char filename[64];
    snprintf(filename, sizeof filename, ".plain-outbox/%s.eml", pl_new_id(""));
    int fd = open(filename, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, 0600);
    if (fd < 0) pl_fail_kind("email", "%s", error);
    size_t n = 0;
    while (n < message->n) {
        ssize_t written = write(fd, message->p + n, message->n - n);
        if (written < 0 && errno == EINTR) continue;
        if (written <= 0) break;
        n += (size_t)written;
    }
    if (close(fd) || n != message->n) {
        unlink(filename);
        pl_fail_kind("email", "%s", error);
    }
    fputs("Email written to .plain-outbox.\n", stderr);
}

typedef struct { const char *next; size_t left; } MailBody;

static size_t mail_read(char *dst, size_t unit, size_t count, void *source) {
    MailBody *body = source;
    size_t n = unit * count < body->left ? unit * count : body->left;
    memcpy(dst, body->next, n);
    body->next += n;
    body->left -= n;
    return n;
}

static void deliver_mail(const char *url, const char *sender, const char *recipient, const Buf *message) {
    const char *error = "The program couldn't deliver the email. Check SMTP_URL and the mail server.";
    int implicit_tls = !strncmp(url, "smtps://", 8);
    if (!implicit_tls && strncmp(url, "smtp://", 7)) pl_fail_kind("email", "%s", error);
    pthread_once(&curl_once, net_start);
    if (!have_curl) pl_fail_kind("email", PL_NO_CURL);
    CURL *c = curl_easy_init();
    if (!c) pl_fail_kind("email", "%s", error);
    struct curl_slist *to = curl_slist_append(NULL, recipient);
    if (!to) {
        curl_easy_cleanup(c);
        pl_fail_kind("email", "%s", error);
    }
    MailBody source = {message->p, message->n};
    curl_easy_setopt(c, CURLOPT_URL, url);
    curl_easy_setopt(c, CURLOPT_TIMEOUT, 30L);
    curl_easy_setopt(c, CURLOPT_NOSIGNAL, 1L);
    if (implicit_tls || !loopback(url + 7)) curl_easy_setopt(c, CURLOPT_USE_SSL, CURLUSESSL_ALL);
    curl_easy_setopt(c, CURLOPT_MAIL_FROM, sender);
    curl_easy_setopt(c, CURLOPT_MAIL_RCPT, to);
    curl_easy_setopt(c, CURLOPT_READFUNCTION, mail_read);
    curl_easy_setopt(c, CURLOPT_READDATA, &source);
    curl_easy_setopt(c, CURLOPT_UPLOAD, 1L);
    CURLcode outcome = curl_easy_perform(c);
    curl_slist_free_all(to);
    curl_easy_cleanup(c);
    if (outcome != CURLE_OK) pl_fail_kind("email", "%s", error);
}

void pl_email(const char *to, const char *subject, const char *text) {
    if (!mailbox(to)) pl_fail_kind("email", "The email recipient must be one valid address.");
    const char *from = getenv("SMTP_FROM"), *url = getenv("SMTP_URL");
    if (!from || !*from) from = "plain@localhost";
    if (!mailbox(from)) pl_fail_kind("email", "SMTP_FROM must be one valid email address.");
    size_t sn = strlen(subject), tn = strlen(text);
    if (sn > 180) pl_fail_kind("email", "An email subject must have at most 180 bytes and no control characters.");
    for (size_t i = 0; i < sn; i++) {
        unsigned char c = subject[i];
        if (c < 32 || c == 127) pl_fail_kind("email", "An email subject must have at most 180 bytes and no control characters.");
    }
    if (tn > 1000000) pl_fail_kind("email", "An email body must have at most 1 MB.");
    Buf b = {0};
    buf_puts(&b, "From: ");
    buf_puts(&b, from);
    buf_puts(&b, "\r\nTo: ");
    buf_puts(&b, to);
    buf_puts(&b, "\r\nSubject: ");
    for (size_t i = 0; i < sn; ) {
        size_t n = sn - i < 42 ? sn - i : 42;
        while (i + n < sn && ((unsigned char)subject[i + n] & 0xc0) == 0x80) n--;
        if (!n) pl_fail_kind("email", "An email subject must be valid UTF-8.");
        if (i) buf_puts(&b, "\r\n ");
        buf_puts(&b, "=?UTF-8?B?");
        base64(&b, (const unsigned char *)subject + i, n);
        buf_puts(&b, "?=");
        i += n;
    }
    buf_puts(&b, "\r\nMIME-Version: 1.0\r\nContent-Type: text/plain; charset=UTF-8\r\n"
                 "Content-Transfer-Encoding: base64\r\n\r\n");
    for (size_t i = 0; i < tn; i += 57) {
        base64(&b, (const unsigned char *)text + i, tn - i < 57 ? tn - i : 57);
        buf_puts(&b, "\r\n");
    }
    if (url && *url) deliver_mail(url, from, to, &b);
    else write_outbox(&b);
}

#include "s3_upload.h"

#ifdef PL_HTTP_PRIVATE
#include "http_preview.inc"
#endif
