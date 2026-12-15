/* Linux: PLAIN_WORKERS=2 timeout 8 ./timer_cancel_joiners */
#include <pthread.h>
#include <assert.h>

static int observe_wait(pthread_cond_t *, pthread_mutex_t *, const struct timespec *);
#define pthread_cond_timedwait observe_wait
#include "../runtime/core.c"
#undef pthread_cond_timedwait

/* Count current waits under pool_mu. The main thread cannot acquire
 * that mutex until each joiner atomically drops it to wait. */
static pthread_cond_t changed = PTHREAD_COND_INITIALIZER;
static _Thread_local BgJob *joining;
static int waiting, released;
static int observe_wait(pthread_cond_t *cond, pthread_mutex_t *mu,
                        const struct timespec *deadline) {
    if (!joining) return pthread_cond_timedwait(cond, mu, deadline);
    assert(cond == pool_done && mu == &pool_mu);
    ++waiting;
    pthread_cond_signal(&changed);
    int rc = pthread_cond_timedwait(cond, mu, deadline);
    --waiting;
    assert(rc == 0);
    if (joining->done) {
        /* Neither joiner can finish its own job and accidentally wake
         * the other through a second pool_done broadcast. */
        joining = NULL;
        ++released;
        pthread_cond_broadcast(&changed);
        while (released < 2) pthread_cond_wait(&changed, mu);
    }
    return rc;
}

static int64_t prepared(void *p) { return 42; }
static int64_t fallback(void *p) { return -1; }
static int64_t join_timer(void *p) {
    joining = p;
    return pl_job_wait(p, "shared timer");
}

static void expect_cancelled(BgJob *job) {
    if (setjmp(*(jmp_buf *)pl_try_push()) == 0) {
        pl_job_wait(job, "read");
        assert(0 && "cancelled work returned a value");
    }
    assert(!strcmp(error_kind, "cancelled"));
}

int main(int argc, char **argv) {
    pl_init(argc, argv);
    BgJob *target = pl_job_start_timer(fallback, NULL, prepared, 60000);
    pthread_mutex_lock(&pool_mu);
    assert(pool_size == 2 && pool_work == &timer_work);
    while (!timers && !target->done) pthread_cond_wait(pool_done, &pool_mu);
    assert(timers == target && timer_count == 1);
    pthread_mutex_unlock(&pool_mu);

    BgJob *first = pl_job_start(join_timer, target);
    BgJob *second = pl_job_start(join_timer, target);
    pthread_mutex_lock(&pool_mu);
    while (waiting < 2) pthread_cond_wait(&changed, &pool_mu);
    assert(!target->done && !queue_waiting);
    pthread_mutex_unlock(&pool_mu);

    pl_job_cancel(target, "shared timer");
    expect_cancelled(first);
    expect_cancelled(second);
    expect_cancelled(target);
    pthread_mutex_lock(&pool_mu);
    assert(released == 2 && !waiting);
    assert(!timers && !timer_count && !target->next && !target->env);
    pthread_mutex_unlock(&pool_mu);

    /* A later publication must not resurrect the removed prepared value. */
    BgJob *next = pl_job_start_timer(fallback, NULL, prepared, 1);
    assert(pl_job_wait(next, "next") == 42);
    pl_job_cancel(target, "again");
    pl_job_cancel(first, "failed joiner");
    assert(first->failed && !first->cancelled);
    expect_cancelled(first);
    expect_cancelled(second);
    expect_cancelled(target);
    puts("both waiting workers saw stable cancellation");
}
