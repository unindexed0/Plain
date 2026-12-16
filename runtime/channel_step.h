/* Experimental compiled-channel scheduler ABI (internal).
 * Every state transition, including queue publication, holds pool_mu.
 * The first step must unwind before publish. No authored callback runs locked.
 */
enum ChanStatus { CHAN_OK, CHAN_END, CHAN_CLOSED, CHAN_NOT_OWNER };
enum ChanType { CHAN_INT, CHAN_BOOL, CHAN_TEXT };
typedef struct Channel Channel;
typedef struct ChanClose ChanClose;
typedef struct ChanFrame ChanFrame;
typedef int64_t (*ChanResume)(void *, enum ChanStatus, int64_t);
typedef struct { ChanFrame *head, *tail; } ChanQueue;

struct ChanClose { Channel *channel; };
struct Channel {
    enum ChanType type;
    size_t cap, size, head;
    int closed;
    ChanClose *owner;
    ChanQueue readq, writeq;
    int64_t *slots;
};
struct ChanFrame {
    BgJob *job;
    Channel *channel;
    ChanResume resume;
    void *live;
    int send, attached;
    enum ChanStatus status;
    int64_t value;
    ChanFrame *wait_next, *all_next;
};

static ChanFrame *channel_pending;

static Channel *channel_new(enum ChanType type, int64_t capacity, ChanClose **owner) {
    if (capacity < 1 || capacity > 1048576)
        pl_fail_kind("channel", "Channel capacity must be from 1 to 1048576.");
    if (type < CHAN_INT || type > CHAN_TEXT)
        pl_fail_kind("channel", "Unsupported channel element type.");
    Channel *c = GC_MALLOC(sizeof *c);
    c->type = type;
    c->cap = (size_t)capacity;
    c->slots = GC_MALLOC(c->cap * sizeof *c->slots);
    c->owner = GC_MALLOC(sizeof *c->owner);
    *c->owner = (ChanClose){c};
    *owner = c->owner;
    return c;
}

static int64_t channel_resume(void *env) {
    ChanFrame *f = env;
    return f->resume(f->live, f->status, f->value);
}

static void channel_enqueue(ChanFrame *f, enum ChanStatus status, int64_t result) {
    assert(!f->attached && !f->job->queued);
    f->status = status;
    f->value = result;
    f->job->fn = channel_resume;
    scalar_append(f->job);
}

static void channel_link(ChanQueue *q, ChanFrame *f) {
    assert(!f->attached && !f->wait_next);
    if (q->tail) q->tail->wait_next = f;
    else q->head = f;
    q->tail = f;
    f->attached = 1;
}

static ChanFrame *channel_take(ChanQueue *q) {
    ChanFrame *f = q->head;
    assert(f && f->attached);
    q->head = f->wait_next;
    if (!q->head) q->tail = NULL;
    f->wait_next = NULL;
    f->attached = 0;
    return f;
}

static void channel_pump(Channel *c) {
    if (c->closed) {
        while (c->writeq.head) channel_enqueue(channel_take(&c->writeq), CHAN_CLOSED, 0);
    }
    for (;;) {
        if (c->readq.head && c->size) {
            int64_t value = c->slots[c->head];
            c->slots[c->head] = 0;  /* do not retain consumed pointer payloads */
            c->head = (c->head+1)%c->cap;
            c->size--;
            channel_enqueue(channel_take(&c->readq), CHAN_OK, value);
        } else if (!c->closed && c->writeq.head && c->size<c->cap) {
            ChanFrame *f = channel_take(&c->writeq);
            c->slots[(c->head+c->size)%c->cap] = f->value;
            c->size++;
            channel_enqueue(f, CHAN_OK, 0);
        } else break;
    }
    if (c->closed && !c->size) {
        while (c->readq.head) channel_enqueue(channel_take(&c->readq), CHAN_END, 0);
    }
}

static enum ChanStatus channel_close(Channel *c, const ChanClose *owner) {
    if (c->owner != owner) return CHAN_NOT_OWNER;
    pthread_mutex_lock(&pool_mu);
    if (c->closed || pool_stopping) {
        pthread_mutex_unlock(&pool_mu);
        return CHAN_CLOSED;
    }
    c->closed = 1;
    channel_pump(c);
    pthread_mutex_unlock(&pool_mu);
    return CHAN_OK;
}

static void channel_untrack(ChanFrame *f) {
    ChanFrame **slot = &channel_pending;
    while (*slot && *slot != f) slot = &(*slot)->all_next;
    assert(*slot == f);
    *slot = f->all_next;
    f->all_next = NULL;
}

static void channel_cancel(ChanFrame *f) {
    BgJob *j = f->job;
    if (f->attached) {
        ChanQueue *q = f->send ? &f->channel->writeq : &f->channel->readq;
        ChanFrame *prev = NULL, *it = q->head;
        while (it && it != f) { prev = it; it = it->wait_next; }
        assert(it == f);
        if (prev) prev->wait_next = f->wait_next;
        else q->head = f->wait_next;
        if (q->tail == f) q->tail = prev;
        f->wait_next = NULL;
        f->attached = 0;
    }
    if (j->queued) pool_unlink(j);
    channel_untrack(f);
    j->env = NULL;
    j->cancelled = j->done = 1;
}

static void channel_publish(BgJob *j) {
    ChanFrame *f = j->env;
    Channel *c = f->channel;
    f->all_next = channel_pending;
    channel_pending = f;
    if (pool_stopping) {
        channel_cancel(f);
        return;
    }
    channel_link(f->send ? &c->writeq : &c->readq, f);
    channel_pump(c);
}

static void channel_stop(void) {
    while (channel_pending) channel_cancel(channel_pending);
}

/* A tail ABI called only from authorized compiled worker steps. The
 * compiler must select source-live captures for 'live'; no C stack is saved.
 */
static int64_t channel_step(Channel *c, enum ChanType type, int send, int64_t value,
                            ChanResume resume, void *live) {
    if (!scalar_current || in_background != 1 || pl_debug_depth)
        pl_fail_kind("channel", "Channel step requires a pooled background worker.");
    if (type != c->type) pl_fail_kind("channel type", "Channel payload type does not match.");
    ChanFrame *f = GC_MALLOC(sizeof *f);
    *f = (ChanFrame){.job=scalar_current, .channel=c, .resume=resume, .live=live,
                     .send=send, .value=value};
    scalar_current->env = f;
    scalar_current->outcome = CHANNEL_SUSPENDED;
    return 0;
}

/* Stable LLVM-facing internal symbols. Only the opt-in runtime exports them.
 * The generated owner binding retains the close token separately from the
 * shareable channel pointer. type/status are signed i32 ABI values.
 */
void *pl_channel_new(int32_t type, int64_t capacity, void **owner_out) {
    ChanClose *owner;
    Channel *c = channel_new((enum ChanType)type, capacity, &owner);
    *owner_out = owner;
    return c;
}

int32_t pl_channel_close(void *channel, const void *close_token) {
    return channel_close(channel, close_token);
}

int64_t pl_channel_arm(void *channel, int32_t type, int32_t sending, int64_t value,
                       ChanResume resume, void *live) {
    return channel_step(channel, (enum ChanType)type, sending != 0, value, resume, live);
}

void *pl_job_start(JobFn fn, void *env);
/* Compiled preview recipes; the only frontend-exposed operations are
 * the checked sender/drain unit. Neither job gets the close token. */
typedef struct {
    Channel *c;
    int64_t count, index;
    int64_t *items;
    List *seen;
} ChanRecipe;

static int64_t channel_send_more(void *env, enum ChanStatus status, int64_t ignored) {
    (void)ignored;
    ChanRecipe *r = env;
    if (status != CHAN_OK) pl_fail_kind("channel closed", "Cannot send to a closed channel.");
    if (r->index == r->count) return r->count;
    return channel_step(r->c, CHAN_INT, 1, r->items[r->index++], channel_send_more, r);
}
static int64_t channel_send_start(void *env) { return channel_send_more(env, CHAN_OK, 0); }

static int64_t channel_drain_more(void *env, enum ChanStatus status, int64_t value) {
    ChanRecipe *r = env;
    if (status == CHAN_END) return (int64_t)(intptr_t)r->seen;
    assert(status == CHAN_OK);
    pl_list_add(r->seen, value);
    return channel_step(r->c, CHAN_INT, 0, 0, channel_drain_more, r);
}
static int64_t channel_drain_start(void *env) {
    ChanRecipe *r = env;
    return channel_step(r->c, CHAN_INT, 0, 0, channel_drain_more, r);
}

void *pl_channel_send_ints(void *channel, const int64_t *values, int64_t count) {
    assert(count >= 0 && count <= 1048576);
    ChanRecipe *r = GC_MALLOC(sizeof *r);
    r->c = channel;
    r->count = count;
    r->items = count ? GC_MALLOC_ATOMIC((size_t)count * sizeof *r->items) : NULL;
    if (count) memcpy(r->items, values, (size_t)count * sizeof *r->items);
    return pl_job_start(channel_send_start, r);
}
void *pl_channel_drain_ints(void *channel) {
    ChanRecipe *r = GC_MALLOC(sizeof *r);
    r->c = channel;
    r->seen = pl_list_of("i");
    return pl_job_start(channel_drain_start, r);
}
void pl_channel_print_ints(void *job) {
    List *values = (List *)(intptr_t)pl_job_wait(job, "channel drain");
    for (int64_t i = 0; i < values->len; i++) {
        pl_out_int(values->items[i]);
        pl_out_print();
    }
    puts("end");
}
