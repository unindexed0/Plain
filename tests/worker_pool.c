/* Count running work, not creation attempts or elapsed time. */
#include "../runtime/core.c"
#include <assert.h>

static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t gate = PTHREAD_COND_INITIALIZER;
static int open_gate, active, peak, executions[100], distinct;
static pthread_t workers[100];

static int64_t child(void *p) {
    return *(int *)p + 1;
}

static int64_t item(void *p, int64_t value) {
    void *j = pl_job_start(child, p);
    return value + pl_job_wait(j, "child");
}

static int64_t parent(void *p) {
    int i = *(int *)p;
    pthread_mutex_lock(&mu);
    int n = 0;
    while (n < distinct && !pthread_equal(workers[n], pthread_self())) n++;
    if (n == distinct) workers[distinct++] = pthread_self();
    executions[i]++;
    active++;
    if (active > peak) peak = active;
    pthread_cond_broadcast(&gate);
    while (!open_gate) pthread_cond_wait(&gate, &mu);
    pthread_mutex_unlock(&mu);

    /* The entire pool can be in this block at once. A queued-and-waited
     * child or a map that sends children to the same pool would deadlock. */
    void *j = pl_job_start(child, p);
    assert(pl_job_wait(j, "child") == i + 1);
    List *items = pl_list_of("i");
    pl_list_add(items, 1);
    int64_t answer = pl_par_map(items, p, item, NULL, NULL, "i")->items[0];

    pthread_mutex_lock(&mu);
    active--;
    pthread_mutex_unlock(&mu);
    return answer;
}

static void *waiter(void *p) {
    assert(pl_job_wait(p, "shared") == 101);
    return NULL;
}

int main(int argc, char **argv) {
    pl_init(argc, argv);
    int limit = atoi(argv[1]);
    void *jobs[100];
    for (int i = 0; i < 100; i++) {
        int *arg = GC_MALLOC(sizeof *arg);
        *arg = i;
        jobs[i] = pl_job_start(parent, arg);
    }
    pthread_mutex_lock(&mu);
    while (active < limit) pthread_cond_wait(&gate, &mu);
    assert(peak == limit);
    pthread_mutex_unlock(&mu);
    if (argc > 2) return 0;  /* ignored jobs still blocked: exit must not join them */
    GC_gcollect();
    pthread_t waiters[2];
    for (int i = 0; i < 2; i++) assert(!pthread_create(&waiters[i], NULL, waiter, jobs[99]));
    pthread_mutex_lock(&mu);
    open_gate = 1;
    pthread_cond_broadcast(&gate);
    pthread_mutex_unlock(&mu);
    for (int i = 99; i >= 0; i--) {
        assert(pl_job_wait(jobs[i], "parent") == i + 2);
        assert(pl_job_wait(jobs[i], "parent") == i + 2);
        assert(executions[i] == 1);
    }
    for (int i = 0; i < 2; i++) pthread_join(waiters[i], NULL);
    assert(!active && peak == limit && distinct == limit);
    printf("100 jobs, peak %d, workers %d\n", peak, distinct);
}
