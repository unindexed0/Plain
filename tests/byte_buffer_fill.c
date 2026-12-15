#include <assert.h>
#include <stdio.h>
#include <setjmp.h>
#include <stdlib.h>
#include <string.h>
#include "plain_rt.h"
typedef struct ByteBuffer ByteBuffer;
extern ByteBuffer *pl_buffer_new(int64_t);
extern int64_t pl_buffer_get(const ByteBuffer *, int64_t);
extern ByteBuffer *pl_buffer_set(const ByteBuffer *, int64_t, int64_t);
extern ByteBuffer *pl_buffer_slice(const ByteBuffer *, int64_t, int64_t);
static size_t zeroed, atomic;
static int expecting_error;
static jmp_buf fail_target;
#define INVALID(expr) do { \
    size_t before = atomic; \
    expecting_error = 1; \
    if (!setjmp(fail_target)) { (void)(expr); abort(); } \
    expecting_error = 0; \
    assert(atomic == before); \
} while (0)
void *pl_alloc(int64_t n) { return malloc(n); }
char *pl_alloc_text(size_t n) {
    atomic++;
    char *p = malloc(n ? n : 1);
    assert(p);
    /* Do not rely on the allocator zeroing atomic byte storage. */
    memset(p, 42, n);
    return p;
}
_Noreturn void pl_fail_kind(const char *k, const char *fmt, ...) {
    (void)fmt;
    assert(expecting_error && strcmp(k, "buffer") == 0);
    longjmp(fail_target, 1);
}
void *__real_memset(void *, int, size_t);
void *__wrap_memset(void *p, int v, size_t n) {
    if (v == 0) zeroed += n;
    return __real_memset(p, v, n);
}
int main(void) {
    ByteBuffer *empty = pl_buffer_new(0);
    INVALID(pl_buffer_get(empty, 1));
    INVALID(pl_buffer_slice(empty, 1, 1));
    INVALID(pl_buffer_set(empty, 1, 0));
    INVALID(pl_buffer_new(-1));
    INVALID(pl_buffer_new(1048577));
    ByteBuffer *a=pl_buffer_new(1048576);
    assert(zeroed==1048576 && pl_buffer_get(a,1)==0 && pl_buffer_get(a,1048576)==0);
    INVALID(pl_buffer_slice(a, 0, 1));
    INVALID(pl_buffer_slice(a, 2, 1));
    INVALID(pl_buffer_slice(a, 1048576, 1048577));
    INVALID(pl_buffer_set(a, 1, 256));
    zeroed=0;
    ByteBuffer *b=pl_buffer_set(a,1048576,255);
    ByteBuffer *c=pl_buffer_slice(b,2,1048576);
    assert(pl_buffer_get(a,1048576)==0 && pl_buffer_get(b,1048576)==255);
    for (int64_t i = 1; i < 1048576; i++) {
        assert(pl_buffer_get(a, i) == 0 && pl_buffer_get(b, i) == 0);
        assert(pl_buffer_get(c, i) == (i == 1048575 ? 255 : 0));
    }
    ByteBuffer *edge=pl_buffer_slice(c,1048575,1048575);
    assert(pl_buffer_get(edge,1)==255);
    INVALID(pl_buffer_get(edge,2));
    printf("explicit zero-fill bytes: %zu\n", zeroed);
    return zeroed != 0;
}
