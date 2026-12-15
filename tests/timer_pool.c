/* Linux: run with PLAIN_WORKERS=1 and a process timeout. */
#include <pthread.h>
#include <errno.h>
static int reject_monotonic_clock;
static int test_condattr_setclock(pthread_condattr_t *attr, clockid_t clock) {
    return reject_monotonic_clock ? EINVAL : pthread_condattr_setclock(attr, clock);
}
static _Thread_local struct timespec *controlled_now;
static int test_clock_gettime(clockid_t clock, struct timespec *out) {
    if (controlled_now && clock == CLOCK_MONOTONIC) {
        *out = *controlled_now;
        return 0;
    }
    return clock_gettime(clock, out);
}
#define clock_gettime test_clock_gettime
#define pthread_condattr_setclock test_condattr_setclock
#include "../runtime/core.c"
#undef clock_gettime
#undef pthread_condattr_setclock
#include <assert.h>

static int calls;
static int64_t evaluate(void *p) {
    ++calls;
    return *(int *)p;
}
static int64_t legacy(void *p) { return -1; }
static int64_t nested(void *p) {
    return pl_job_wait(pl_job_start_timer(legacy, p, evaluate, 500), "nested");
}
static int64_t fail(void *p) {
    pl_fail_kind("test", "argument failed");
    return 0;
}
static int64_t join_previous(void *p) {
    return pl_job_wait(p, "previous") + 2;
}
static pthread_mutex_t gate_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t gate_changed = PTHREAD_COND_INITIALIZER;
static int gate_entered, gate_open;
static int64_t block_worker(void *p) {
    pthread_mutex_lock(&gate_mu);
    gate_entered = 1;
    pthread_cond_signal(&gate_changed);
    while (!gate_open) pthread_cond_wait(&gate_changed, &gate_mu);
    pthread_mutex_unlock(&gate_mu);
    return 18;
}
static int64_t quick(void *p) {
    GC_gcollect();
    pthread_mutex_lock(&pool_mu);
    assert(timers && timer_count == 1 && !timers->done);
    pthread_mutex_unlock(&pool_mu);
    return 17;
}
int main(int argc, char **argv) {
    pl_init(argc, argv);
    int value = 42;
    if (argc > 2) {
        reject_monotonic_clock = 1;
        assert(pl_job_wait(pl_job_start_timer(legacy, &value, evaluate, 500), "fallback") == -1);
        assert(pl_job_wait(pl_job_start(legacy, NULL), "ordinary") == -1);
        assert(pool_work == &default_work && pool_size == 1 && !calls);
        puts("condattr clock failure: default worker and blocking callback OK");
        return 0;
    }
    BgJob *slow = pl_job_start_timer(legacy, &value, evaluate, 500);
    assert(pl_job_wait(pl_job_start(quick, NULL), "quick") == 17);
    assert(pl_job_wait(pl_job_start(nested, &value), "parent") == -1);
    assert(pl_job_wait(pl_job_start_timer(legacy, NULL, evaluate, 0), "zero") == -1);
    BgJob *bad = pl_job_start_timer(legacy, NULL, fail, 500);
    BgJob *shorter = pl_job_start_timer(legacy, &value, evaluate, 10);
    assert(pl_job_wait(shorter, "short") == 42);
    pthread_mutex_lock(&pool_mu);
    assert(bad->done && bad->failed && !strcmp(bad->err_kind, "test"));
    assert(!slow->done && timers == slow && timer_count == 1);
    struct timespec deadline = slow->wake_at;
    pthread_mutex_unlock(&pool_mu);
    assert(pl_job_wait(slow, "slow") == 42);
    struct timespec now;
    assert(monotonic_now(&now) && !earlier(now, deadline));
    assert(pl_job_wait(slow, "again") == 42 && calls == 2);
    pthread_mutex_lock(&pool_mu);
    assert(!timers && !timer_count && !queue_waiting);
    pthread_mutex_unlock(&pool_mu);
    /* The only worker cannot depend on an idle peer to publish a timer. */
    BgJob *previous = pl_job_start_timer(legacy, &value, evaluate, 50);
    BgJob *dependent = pl_job_start(join_previous, previous);
    assert(pl_job_wait(dependent, "dependent") == 44);
    assert(pl_job_wait(previous, "again") == 42 && calls == 3);
    /* A foreground waiter must publish a prepared value even while the only
     * worker is blocked in unrelated work. Release that work only after join. */
    BgJob *foreground = pl_job_start_timer(legacy, &value, evaluate, 50);
    BgJob *blocked = pl_job_start(block_worker, NULL);
    pthread_mutex_lock(&gate_mu);
    while (!gate_entered) pthread_cond_wait(&gate_changed, &gate_mu);
    pthread_mutex_unlock(&gate_mu);
    assert(pl_job_wait(foreground, "foreground") == 42 && calls == 4);
    pthread_mutex_lock(&gate_mu);
    gate_open = 1;
    pthread_cond_signal(&gate_changed);
    pthread_mutex_unlock(&gate_mu);
    assert(pl_job_wait(blocked, "blocked") == 18);
    /* FIFO submission and one worker are the gate: the sentinel is
     * evaluated only after all slots were reserved. No duration-based sleep. */
    BgJob *retained = NULL;
    for (int i = 0; i < TIMER_LIMIT; i++) {
        BgJob *item = pl_job_start_timer(legacy, &value, evaluate, 60000);
        if (!retained) retained = item;
    }
    assert(pl_job_wait(pl_job_start_timer(legacy, &value, evaluate, 60000), "overflow") == -1);
    pthread_mutex_lock(&pool_mu);
    assert(calls == 4 + TIMER_LIMIT && timer_count == TIMER_LIMIT && timers == retained);
    pthread_mutex_unlock(&pool_mu);
    gate_entered = gate_open = 0;
    blocked = pl_job_start(block_worker, NULL);
    pthread_mutex_lock(&gate_mu);
    while (!gate_entered) pthread_cond_wait(&gate_changed, &gate_mu);
    pthread_mutex_unlock(&gate_mu);

    BgJob *late = retained->next;
    BgJob *middle = late->next;
    pl_job_cancel(middle, "middle");
    pl_job_cancel(retained, "head");
    pl_job_cancel(retained, "head again");
    pthread_mutex_lock(&pool_mu);
    assert(timers == late && timer_count == TIMER_LIMIT - 2 && !queue_waiting);
    assert(retained->done && retained->cancelled && !retained->next && !retained->env);
    assert(middle->done && middle->cancelled && !middle->next && !middle->env);
    /* The sole worker is gated. Make two adjacent timers due at exactly
     * the same instant; one cancellation must publish both under the lock. */
    BgJob *tied = late->next;
    struct timespec tick = {1, 0};
    controlled_now = &tick;
    late->wake_at = tied->wake_at = (struct timespec){1, 1};
    resume_due(); /* One nanosecond early. */
    assert(timers == late && late->next == tied && timer_count == TIMER_LIMIT - 2);
    assert(!late->done && !late->cancelled && !tied->done && !tied->cancelled);
    pthread_mutex_unlock(&pool_mu);
    for (int i = 0; i < 2; i++) {
        if (setjmp(*(jmp_buf *)pl_try_push()) == 0) {
            pl_job_wait(retained, "head");
            assert(0 && "cancelled result returned");
        }
        assert(!strcmp(error_kind, "cancelled"));
    }
    tick.tv_nsec++;
    pl_job_cancel(late, "late");
    controlled_now = NULL;
    pthread_mutex_lock(&pool_mu);
    assert(late->done && !late->cancelled && !late->next);
    assert(tied->done && !tied->cancelled && !tied->next);
    assert(timer_count == TIMER_LIMIT - 4);
    pthread_mutex_unlock(&pool_mu);
    pl_job_cancel(tied, "same deadline");
    assert(pl_job_wait(tied, "same deadline") == 42);
    assert(pl_job_wait(late, "late") == 42);
    BgJob *queued = pl_job_start_timer(legacy, &value, evaluate, 60000);
    pl_job_cancel(queued, "queued");
    assert(queued->done && queued->cancelled && !queued->env);
    pthread_mutex_lock(&gate_mu);
    gate_open = 1;
    pthread_cond_signal(&gate_changed);
    pthread_mutex_unlock(&gate_mu);
    assert(pl_job_wait(blocked, "blocked") == 18);
    BgJob *replacement = pl_job_start_timer(legacy, &value, evaluate, 10);
    assert(pl_job_wait(replacement, "reclaimed timer slot") == 42);
    assert(calls == 5 + TIMER_LIMIT);
    pool_stop();
    pthread_mutex_lock(&pool_mu);
    assert(!timers && !timer_count && !queue_waiting);
    pthread_mutex_unlock(&pool_mu);
    puts("queued, head, middle, repeated, and late cancellation; timer slot reclaimed");
    puts("capacity fallback and shutdown unlink OK");
    puts("one worker: quick, nested, zero, failure, short, slow, repeated join OK");
}
