/* A failed job must not replace the caller's handler state until wait. */
#include "../runtime/core.c"
#include "../runtime/debug.c"
#include <assert.h>

static int debugging;
static pthread_t caller;

/* Both the main thread and a job must retain nested handlers across a collection. */
static void check_handlers(void) {
    Trap *before = traps;
    if (setjmp(*(jmp_buf *)pl_try_push()) == 0) {
        if (setjmp(*(jmp_buf *)pl_try_push()) == 0) {
            GC_gcollect();
            pl_try_pop();
        } else abort();
        GC_gcollect();
        int64_t *payload = pl_obj_new(0);
        pl_obj_set(payload, 0, 0, 17);
        pl_raise_record("typed", payload);
        abort();
    }
    assert(traps == before);
    GC_gcollect();
    assert(!strcmp(pl_error_kind(), "problem"));
    assert(pl_obj_get(pl_catch_record(0), 0, 0) == 17);
}

static int64_t leaf(void *env) {
    if (debugging) {
        pl_debug_enter("leaf", NULL, 0);
    }
    pl_line = 72;
    pl_file = "leaf.eng";
    if (debugging) pl_debug_at(pl_line, pl_file, 0, "leaf");
    int64_t *record = pl_obj_new(0);
    pl_obj_set(record, 0, 0, 42);
    return pl_raise_record("inner", record);
}

static int64_t outer(void *env) {
    int64_t score = 37;
    Name local = {"score", "i", &score};
    if (debugging) {
        pl_debug_enter("outer", &local, 1);
    } else {
        assert(!pthread_equal(caller, pthread_self()));
    }
    check_handlers();
    pl_line = 29;
    pl_file = "outer.eng";
    if (debugging) pl_debug_at(pl_line, pl_file, 0, "outer");
    void *child = pl_job_start(leaf, NULL);
    if (debugging) {
        assert(depth == 2 && frames[1].locals == &local);
        assert(*(int64_t *)frames[1].locals->address == 37);
        assert(!strcmp(current_reading, "outer"));
    }
    assert(pl_line == 29 && !strcmp(pl_file, "outer.eng"));
    if (debugging) pl_debug_at(30, pl_file, 0, "before wait");
    return pl_job_wait(child, "child");
}

static void check_wait(void *job) {
    if (setjmp(*(jmp_buf *)pl_try_push()) == 0) {
        pl_job_wait(job, "outer");
        abort();
    }
    assert(pl_line == 72 && !strcmp(pl_file, "leaf.eng"));
    assert(!strcmp(pl_error_text(), "inner"));
    assert(!strcmp(pl_error_kind(), "problem"));
    int64_t *record = pl_catch_record(0);
    assert(pl_obj_get(record, 0, 0) == 42);
    pl_obj_set(record, 0, 0, 99);  /* Must not change the next wait. */
    if (debugging) assert(depth == 1 && !strcmp(current_reading, "root"));
}

int main(int argc, char **argv) {
    pl_init(argc, argv);
    const char *fields[] = {"code"}, *descs[] = {"i"};
    const Kind problem = {"problem", 1, fields, descs, -1};
    pl_register_kinds(&problem, 1);
    check_handlers();
    assert(!traps);
    caller = pthread_self();
    debugging = argc > 1;
    if (debugging) {
        static const Line source[] = {{"start", "top level"}};
        pl_debug_begin(source, 1, NULL, 0);
        mode = CONTINUE;
        pl_debug_at(1, "root.eng", 1, NULL);
        /* One throw discards two frames, all the way to the main source. */
        if (setjmp(*(jmp_buf *)pl_try_push()) == 0) {
            pl_debug_enter("first", NULL, 0);
            pl_debug_at(2, "first.eng", 0, "first reading");
            pl_debug_enter("second", NULL, 0);
            pl_debug_at(3, "second.eng", 0, "second reading");
            pl_raise_kind("nested", "test");
        }
        assert(depth == 0 && !strcmp(current_reading, "top level"));
        pl_debug_enter("root", NULL, 0);
        current_reading = "root";
        mode = STEP;
    }
    pl_line = 4;
    pl_file = "root.eng";
    if (setjmp(*(jmp_buf *)pl_try_push()) == 0) pl_raise_kind("prior", "caller");
    void *job = pl_job_start(outer, NULL);
    assert(pl_line == 4 && !strcmp(pl_file, "root.eng"));
    assert(!strcmp(pl_error_text(), "prior") && !strcmp(pl_error_kind(), "caller"));
    assert(!caught.payload && caught.line == 4 && !strcmp(caught.file, "root.eng"));
    if (debugging) assert(depth == 1 && !strcmp(current_reading, "root"));
    check_wait(job);
    check_wait(job);
    assert(!traps);
    return 0;
}
