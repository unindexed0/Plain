/*
 * Internal native scalar step adapter. Include after BgJob and pool_unlink.
 * Only a compiler-authorized tail-returning worker may call prepare.
 * Initial step must have unwound before publish. Pool extensions call all
 * transition functions while holding pool_mu. Frame is scanned by libgc.
 */
typedef int64_t (*ScalarFinish)(int64_t result, int64_t live);
typedef struct {
    BgJob *child;
    const char *what;
    int64_t live;
    ScalarFinish finish;
} ScalarFrame;

int64_t pl_job_wait(void *, const char *);
static BgJob *step_pending;

static int64_t scalar_resume(void *opaque) {
    ScalarFrame *f = opaque;
    return f->finish(pl_job_wait(f->child, f->what), f->live);
}

static __attribute__((unused)) void scalar_prepare(BgJob *parent, BgJob *child, const char *what,
                           int64_t live, ScalarFinish finish) {
    ScalarFrame *f = GC_MALLOC(sizeof *f);
    *f = (ScalarFrame){child, what, live, finish};
    parent->env = f;
    parent->outcome = SUSPENDED;
}

static void scalar_untrack(BgJob *parent) {
    BgJob **slot = &step_pending;
    while (*slot && *slot != parent) slot = &(*slot)->pending_resume;
    assert(*slot == parent);
    *slot = parent->pending_resume;
    parent->pending_resume = NULL;
}

static void scalar_cancel(BgJob *parent) {
    ScalarFrame *frame = parent->env;
    if (frame->child->owner == parent) frame->child->owner = NULL;
    if (parent->queued) pool_unlink(parent);
    scalar_untrack(parent);
    parent->env = NULL;
    parent->cancelled = parent->done = 1;
}

static void scalar_append(BgJob *parent) {
    assert(!parent->queued && !parent->done && !pool_stopping);
    parent->queued = 1;
    parent->prev = pool_tail;
    parent->next = NULL;
    if (pool_tail) pool_tail->next = parent;
    else pool_head = parent;
    pool_tail = parent;
    queue_waiting++;
    pthread_cond_signal(pool_work);
}

static void scalar_enqueue(BgJob *parent) {
    parent->fn = scalar_resume;
    scalar_append(parent);
}

enum ScalarPublication { SCALAR_STOPPED, SCALAR_OBSERVED, SCALAR_REGISTERED };

static enum ScalarPublication scalar_publish(BgJob *parent) {
    ScalarFrame *frame = parent->env;
    BgJob *child = frame->child;
    assert(!child->owner);
    parent->pending_resume = step_pending;
    step_pending = parent;
    if (pool_stopping) {
        scalar_cancel(parent);
        return SCALAR_STOPPED;
    }
    if (child->done) {
        scalar_enqueue(parent);
        return SCALAR_OBSERVED;
    }
    child->owner = parent;
    return SCALAR_REGISTERED;
}

static BgJob *scalar_child_terminal(BgJob *child) {
    BgJob *parent = child->owner;
    if (parent) {
        child->owner = NULL;
        scalar_enqueue(parent);
    }
    return parent;
}

static void scalar_stop(void) {
    while (step_pending) scalar_cancel(step_pending);
}
