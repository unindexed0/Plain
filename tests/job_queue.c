/* Make admission deterministic by holding the only worker at two gates. */
#include "../runtime/core.c"
#include <assert.h>

static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t gate = PTHREAD_COND_INITIALIZER;
static int entered, released, ran[5], execution_order[5], nstarted;

static int64_t nested(void *env) {
    return *(int *)env * 10;
}

static int64_t controlled(void *env) {
    int id = *(int *)env;
    pthread_mutex_lock(&mu);
    ran[id]++;
    assert(nstarted < 5);
    execution_order[nstarted++] = id;
    entered = id;
    pthread_cond_broadcast(&gate);
    while (released < id) pthread_cond_wait(&gate, &mu);
    pthread_mutex_unlock(&mu);
    /* At the first gate the queue is still full: inline work must not reject. */
    return pl_job_wait(pl_job_start(nested, env), "nested");
}

static void advance(int release, int wait_for) {
    pthread_mutex_lock(&mu);
    released = release;
    pthread_cond_broadcast(&gate);
    while (entered < wait_for) pthread_cond_wait(&gate, &mu);
    pthread_mutex_unlock(&mu);
}

static void check_metrics(int waiting, int rejected) {
    Buf out = {0};
    pl_job_queue_metrics(&out);
    char expected[256];
    snprintf(expected, sizeof expected,
             "# TYPE plain_background_queue_length gauge\nplain_background_queue_length %d\n"
             "# TYPE plain_background_rejections_total counter\nplain_background_rejections_total %d\n",
             waiting, rejected);
    assert(!strcmp(out.p, expected));
}

static void reject(int *id) {
    pl_line = 21;
    if (setjmp(*(jmp_buf *)pl_try_push()) == 0) {
        pl_job_start(controlled, id);
        abort();
    }
    assert(!strcmp(pl_error_kind(), "overload"));
    assert(!strcmp(pl_error_text(), "The background queue is full."));
    assert(!caught.payload && caught.line == 21);
}

static void expect_cancelled(void *job) {
    if (setjmp(*(jmp_buf *)pl_try_push()) == 0) {
        pl_job_wait(job, "removed");
        abort();
    }
    assert(!strcmp(pl_error_kind(), "cancelled"));
    assert(!strcmp(pl_error_text(), "The background work was cancelled."));
}

/* Hold the sole worker while multiple producers compete for one free slot. */
enum { PRODUCERS = 8 };
static int ready, start;
static void *admitted[PRODUCERS];
static int producer_id = 2;

static void *submit(void *arg) {
    int index = *(int *)arg;
    error_cell = GC_MALLOC_UNCOLLECTABLE(sizeof *error_cell);
    *error_cell = (Caught){.message = ""};

    pthread_mutex_lock(&mu);
    ready++;
    pthread_cond_broadcast(&gate);
    while (!start) pthread_cond_wait(&gate, &mu);
    pthread_mutex_unlock(&mu);

    pl_line = 100 + index;
    if (setjmp(*(jmp_buf *)pl_try_push()) == 0) {
        admitted[index] = pl_job_start(controlled, &producer_id);
        pl_try_pop();
    } else {
        assert(!strcmp(pl_error_kind(), "overload"));
        assert(!strcmp(pl_error_text(), "The background queue is full."));
        assert(caught.line == 100 + index && !caught.payload);
    }
    GC_FREE(error_cell);
    error_cell = NULL;
    return NULL;
}

static void contention(int cancel_winner) {
    int ids[] = {0, 1, 2, 3, 4};
    void *first = pl_job_start(controlled, &ids[1]);
    advance(0, 1);
    check_metrics(0, 0);
    pthread_t producers[PRODUCERS];
    int indices[PRODUCERS];
    for (int i = 0; i < PRODUCERS; i++) {
        indices[i] = i;
        assert(!pthread_create(&producers[i], NULL, submit, &indices[i]));
    }
    pthread_mutex_lock(&mu);
    while (ready != PRODUCERS) pthread_cond_wait(&gate, &mu);
    start = 1;
    pthread_cond_broadcast(&gate);
    pthread_mutex_unlock(&mu);
    void *winner = NULL;
    for (int i = 0; i < PRODUCERS; i++) {
        assert(!pthread_join(producers[i], NULL));
        if (admitted[i]) {
            assert(!winner);
            winner = admitted[i];
        }
    }
    assert(winner);
    check_metrics(1, PRODUCERS - 1);
    void *accepted = winner;
    if (cancel_winner) {
        pl_job_cancel(winner, "winner");
        pl_job_cancel(winner, "winner");
        expect_cancelled(winner);
        expect_cancelled(winner);
        check_metrics(0, PRODUCERS - 1);
        accepted = pl_job_start(controlled, &ids[4]);
        check_metrics(1, PRODUCERS - 1);
    }
    /* Observe actual dispatch, not simply an ID passing a >= threshold. */
    int next = cancel_winner ? 4 : 2;
    advance(1, next);
    check_metrics(0, PRODUCERS - 1);
    void *later = pl_job_start(controlled, &ids[3]);
    check_metrics(1, PRODUCERS - 1);
    advance(4, 3);
    assert(pl_job_wait(first, "first") == 10);
    assert(pl_job_wait(accepted, "accepted") == 10 * next);
    assert(pl_job_wait(later, "later") == 30);
    check_metrics(0, PRODUCERS - 1);
    assert(nstarted == 3 && execution_order[0] == 1 &&
           execution_order[1] == next && execution_order[2] == 3);
}

static void *shutdown_head, *shutdown_tail;

static void check_shutdown_handles(void) {
    /* atexit callbacks run in reverse order; pool_stop has already run.
     * This callback uses the same job handles and metric API as a caller. */
    pl_job_cancel(shutdown_head, "retained shutdown head");
    pl_job_cancel(shutdown_tail, "retained shutdown tail");
    check_metrics(0, 0);
}

static void shutdown_with_outstanding_handles(void) {
    static int ids[] = {1, 2, 3};
    assert(atexit(check_shutdown_handles) == 0);
    pl_job_start(controlled, &ids[0]);
    advance(0, 1);
    shutdown_head = pl_job_start(controlled, &ids[1]);
    shutdown_tail = pl_job_start(controlled, &ids[2]);
    check_metrics(2, 0);
    /* Leave the worker blocked. Exiting still must not wait. */
}

int main(int argc, char **argv) {
    pl_init(argc, argv);
    if (argc > 1 && !strcmp(argv[1], "shutdown")) {
        shutdown_with_outstanding_handles();
        return 0;
    }
    if (argc > 1 && !strcmp(argv[1], "contention")) {
        contention(0);
        return 0;
    }
    if (argc > 1 && !strcmp(argv[1], "contention-cancel")) {
        contention(1);
        return 0;
    }
    int ids[] = {0, 1, 2, 3, 4};
    check_metrics(0, 0);
    void *first = pl_job_start(controlled, &ids[1]);
    advance(0, 1);
    check_metrics(0, 0);
    pl_job_cancel(first, "running");
    void *removed = pl_job_start(controlled, &ids[4]);
    pl_job_cancel(removed, "removed");
    pl_job_cancel(removed, "removed");
    check_metrics(0, 0);
    expect_cancelled(removed);
    expect_cancelled(removed);
    void *second = pl_job_start(controlled, &ids[2]);
    if (argc > 1) {
        void *middle = pl_job_start(controlled, &ids[4]);
        void *third = pl_job_start(controlled, &ids[3]);
        void *tail = pl_job_start(controlled, &ids[4]);
        check_metrics(4, 0);
        pl_job_cancel(middle, "middle");
        pl_job_cancel(tail, "tail");
        check_metrics(2, 0);
        advance(3, 3);
        assert(pl_job_wait(third, "third") == 30);
        check_metrics(0, 0);
    } else {
        check_metrics(1, 0);
        reject(&ids[4]);
        check_metrics(1, 1);
        reject(&ids[4]);
        check_metrics(1, 2);
        GC_gcollect();
        advance(1, 2);
        check_metrics(0, 2);
        void *third = pl_job_start(controlled, &ids[3]);
        check_metrics(1, 2);
        advance(4, 3);
        assert(pl_job_wait(third, "third") == 30);
        check_metrics(0, 2);
    }
    assert(pl_job_wait(first, "first") == 10);
    pl_job_cancel(first, "finished");
    assert(pl_job_wait(first, "first") == 10);
    assert(pl_job_wait(second, "second") == 20);
    assert(pl_job_wait(second, "second") == 20);
    assert(ran[1] == 1 && ran[2] == 1 && ran[3] == 1 && !ran[4]);
    assert(nstarted == 3 && execution_order[0] == 1 &&
           execution_order[1] == 2 && execution_order[2] == 3);
    return 0;
}
