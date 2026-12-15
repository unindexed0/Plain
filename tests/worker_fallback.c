/* Force both thread-creation fallbacks without relying on resource exhaustion. */
#define GC_THREADS
#include <gc.h>
#include <pthread.h>
#undef pthread_create
static int attempts;
#define pthread_create(thread, attr, fn, arg) (++attempts, 1)
#include "../runtime/core.c"
#include <assert.h>

static int64_t twice(void *env, int64_t value) {
    if (env && !strcmp(env, "typed")) {
        int64_t *record = pl_obj_new(0);
        record[1] = 51;
        pl_raise_record("typed decline", record);
    }
    if (env) pl_fail_kind("payment", "declined");
    return value * 2;
}

static int64_t calculate(void *env) {
    List *items = pl_list_of("i");
    pl_list_add(items, 21);
    return pl_par_map(items, env, twice, NULL, NULL, "i")->items[0];
}

static void exercise(void) {
    Caught *cell = error_cell;
    Buf *buf = cat_buf;
    last_error = pl_strdup("earlier");
    error_kind = "previous";
    pl_line = 10;
    pl_file = "caller";
    unsigned long long seed = rng_state;
    if (setjmp(*(jmp_buf *)pl_try_push()) == 0) {
        Trap *outer = traps;
        assert(calculate(NULL) == 42);
        assert(traps == outer);
        void *ok = pl_job_start(calculate, NULL);
        assert(pl_job_wait(ok, "ok") == 42);
        void *bad = pl_job_start(calculate, "bad");
        GC_gcollect();
        assert(traps == outer && cell == error_cell && buf == cat_buf);
        assert(pl_line == 10 && !strcmp(pl_file, "caller") && seed == rng_state);
        assert(!strcmp(pl_error_text(), "earlier") && !strcmp(pl_error_kind(), "previous"));
        pl_job_wait(bad, "bad");
        abort();
    }
    assert(!traps && cell == error_cell && buf == cat_buf);
    assert(!strcmp(pl_error_text(), "declined") && !strcmp(pl_error_kind(), "payment"));
    if (setjmp(*(jmp_buf *)pl_try_push()) == 0) {
        calculate("bad");
        abort();
    }
    assert(!traps && !strcmp(pl_error_kind(), "payment"));
    if (setjmp(*(jmp_buf *)pl_try_push()) == 0) {
        void *typed = pl_job_start(calculate, "typed");
        GC_gcollect();
        assert(!caught.payload);
        pl_job_wait(typed, "typed");
        abort();
    }
    GC_gcollect();
    assert(!traps && pl_catch_record(0)[1] == 51);
    if (setjmp(*(jmp_buf *)pl_try_push()) == 0) {
        pl_fail("ordinary");
        abort();
    }
    assert(!caught.payload);
}

/* No scheduler owns these frames. Even a nested I/O job must finish on
 * its caller before start returns, with no second read on another wait. */
#include <unistd.h>

typedef struct {
    pthread_t caller;
    int fd, reads;
} InlineRead;

static int debug_depth(void) { return 0; }

static int64_t read_byte(void *env) {
    InlineRead *r = env;
    assert(pthread_equal(r->caller, pthread_self()));
    unsigned char byte;
    assert(read(r->fd, &byte, 1) == 1);
    r->reads++;
    return byte;
}

static int64_t nested_read(void *env) {
    InlineRead *r = env;
    void *child = pl_job_start(read_byte, r);
    assert(r->reads == 1);
    return pl_job_wait(child, "child");
}

static void inline_read(void) {
    int fds[2];
    assert(pipe(fds) == 0);
    assert(write(fds[1], "*", 1) == 1);
    close(fds[1]);
    InlineRead r = {pthread_self(), fds[0], 0};
    void *parent = pl_job_start(nested_read, &r);
    assert(r.reads == 1 && !in_background);
    close(fds[0]);
    GC_gcollect();
    assert(pl_job_wait(parent, "parent") == 42);
    assert(pl_job_wait(parent, "parent") == 42);
    assert(r.reads == 1 && !queue_waiting);
}

int main(int argc, char **argv) {
    pl_init(argc, argv);
    const char *fields[] = {"code"}, *descs[] = {"i"};
    const Kind table[] = {{"payment", 1, fields, descs, -1}};
    pl_register_kinds(table, 1);
    pl_debug_depth = debug_depth;
    inline_read();
    assert(!attempts);
    pl_debug_depth = NULL;
    inline_read();
    assert(attempts && !pool_size);
    exercise();
    pl_thread_begin("site");
    exercise();
    return 0;
}
