/* Test-only adapter. Production requests still perform synchronously. */
#include "../runtime/net.c"
#include <assert.h>

static char *prepare_buffer;
static int preparing;

typedef struct {
    HttpTransfer transfer;
    HttpResponse response;
    const char *url;
} Pending;

void *prepare(const char *url, void **handle) {
    Pending *p = calloc(1, sizeof *p);
    assert(p);
    p->url = url;
    preparing = 1;
    p->transfer = prepare_request(&p->response, url, NULL, NULL, 2, "X-Fixture", "yes");
    preparing = 0;
    free(prepare_buffer);
    prepare_buffer = NULL;
    *handle = p->transfer.easy;
    return p;
}

void complete(void *data, int result) {
    Pending *p = data;
    capture_response(&p->response, p->transfer.easy, result);
    release_request(&p->transfer);
    assert(!p->transfer.easy && !p->transfer.headers);
    puts(finish_response(&p->response, p->url, 1));
    fflush(stdout);
    free(p->response.body.p);
    free(p);
}

/* Runtime substitutes used only by this isolated lifetime test. */
void pl_fail_kind(const char *kind, const char *fmt, ...) {
    fprintf(stderr, "%s: %s\n", kind, fmt);
    abort();
}

void buf_put(Buf *b, const char *s, size_t n) {
    char *p = realloc(b->p, b->n + n + 1);
    assert(p);
    if (preparing) prepare_buffer = p;
    b->p = p;
    memcpy(p + b->n, s, n);
    b->n += n;
    p[b->n] = 0;
}

void buf_puts(Buf *b, const char *s) { buf_put(b, s, strlen(s)); }
char *buf_take(Buf *b) { return b->p; }
