/* Benchmark actual runtime/list.c slices with Boehm allocation. */
#define _POSIX_C_SOURCE 200809L
#include <gc/gc.h>
#include "plain_rt.h"
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>

enum { CAP = 4096, ROUNDS = 4096, ITEMS = 4096 };
typedef struct { uint64_t pause, envelope; int forced; } Sample;
static Sample samples[CAP];
static unsigned used, dropped, bad;
static unsigned state;
static int malformed;
static int forced;
static uint64_t stop_begin, stopped, pause, started;
static List *retained;
static uint64_t requested;

List *pl_list_of(const char *);
void pl_list_add(List *, int64_t);
List *pl_list_slice(List *, int64_t, int64_t);

void *pl_alloc(int64_t n) {
    requested += (uint64_t)n;
    void *p = GC_MALLOC((size_t)n);
    if (!p) abort();
    return p;
}

char *pl_alloc_text(size_t n) {
    requested += n;
    char *p = GC_MALLOC_ATOMIC(n);
    if (!p) abort();
    return p;
}

static uint64_t now(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) return 0;
    return (uint64_t)t.tv_sec * UINT64_C(1000000000) + (uint64_t)t.tv_nsec;
}

static int elapsed(uint64_t begin, uint64_t end, uint64_t *result) {
    if (!begin || end < begin) {
        fputs("Benchmark timing unavailable: monotonic clock could not be read.\n", stderr);
        return 0;
    }
    *result = end - begin;
    return 1;
}

/* GC holds its allocator lock here. Only sample the clock and write to
 * bounded static storage. Ignore unrelated events, including reclaim. */
static void on_event(GC_EventType event) {
    uint64_t stamp;
    switch (event) {
    case GC_EVENT_PRE_STOP_WORLD:
        malformed = state != 0;
        state = 1;
        stop_begin = now();
        break;
    case GC_EVENT_POST_STOP_WORLD:
        stopped = now();
        malformed |= state != 1 || !stop_begin || !stopped || stopped < stop_begin;
        state = 2;
        break;
    case GC_EVENT_PRE_START_WORLD:
        started = now();
        malformed |= state != 2 || !stopped || !started || started < stopped;
        if (!malformed) pause = started - stopped;
        state = 3;
        break;
    case GC_EVENT_POST_START_WORLD:
        stamp = now();
        if (malformed || state != 3 || !stamp || stamp < started || stamp - stop_begin < pause) ++bad;
        else if (used == CAP) ++dropped;
        else samples[used++] = (Sample){pause, stamp - stop_begin, forced};
        state = 0;
        break;
    default:
        break;
    }
}

static int cmp(const void *a, const void *b) {
    uint64_t x = *(const uint64_t *)a, y = *(const uint64_t *)b;
    return (x > y) - (x < y);
}

static void report(int phase, const char *mode) {
    static uint64_t pauses[CAP], envelopes[CAP];
    unsigned n = 0;
    for (unsigned i = 0; i < used; ++i)
        if (samples[i].forced == phase) {
            pauses[n] = samples[i].pause;
            envelopes[n++] = samples[i].envelope;
        }
    qsort(pauses, n, sizeof *pauses, cmp);
    qsort(envelopes, n, sizeof *envelopes, cmp);
    if (!n) printf("%s count=0 p95_ns=NA envelope_p95_ns=NA\n", mode);
    else {
        unsigned i = (n * 95 + 99) / 100 - 1;
        printf("%s count=%u p95_ns=%" PRIu64 " envelope_p95_ns=%" PRIu64 "\n",
               mode, n, pauses[i], envelopes[i]);
    }
}

int main(int argc, char **argv) {
    if (argc != 2 || (strcmp(argv[1], "natural") && strcmp(argv[1], "checkpoint"))) {
        fprintf(stderr, "Use natural or checkpoint.\n");
        return 2;
    }
    GC_INIT();
    List *input = pl_list_of("i");
    for (unsigned i = 0; i < ITEMS + 32; i++) pl_list_add(input, i);
    requested = 0;
    size_t initial_allocated = GC_get_total_bytes();
    GC_set_on_collection_event(on_event);
    const uint64_t begin = now();
    uint64_t sum = 0;
    for (unsigned i = 0; i < ROUNDS; ++i) {
        unsigned first = 1 + i % 32;
        List *a = pl_list_slice(input, first, first + ITEMS - 1);
        if (a->len != ITEMS) return 2;
        if (i == 0) retained = a;
        sum += a->items[i % ITEMS];
    }
    uint64_t workload;
    if (!elapsed(begin, now(), &workload)) return 2;
    uint64_t checkpoint = 0;
    if (!strcmp(argv[1], "checkpoint")) {
        uint64_t mark = now();
        forced = 1;
        GC_gcollect();
        forced = 0;
        if (!elapsed(mark, now(), &checkpoint)) return 2;
    }
    GC_set_on_collection_event(NULL);
    GC_word heap, free_bytes, allocated;
    GC_get_heap_usage_safe(&heap, &free_bytes, NULL, NULL, &allocated);
    struct rusage usage;
    if (getrusage(RUSAGE_SELF, &usage)) return 2;
    printf("checksum=%" PRIu64 " requested_bytes=%zu gc_allocated_bytes=%" PRIuMAX
           " heap_in_use_estimate_bytes=%" PRIuMAX " retained_input_bytes=%zu peak_rss_kib=%ld"
           " workload_ns=%" PRIu64 " checkpoint_ns=%" PRIu64 " bad=%u dropped=%u\n",
           sum + retained->items[ITEMS - 1], (size_t)requested, (uintmax_t)(allocated - initial_allocated),
           (uintmax_t)(heap - free_bytes), ITEMS * sizeof *retained->items, usage.ru_maxrss,
           workload, checkpoint, bad + (state != 0), dropped);
    report(0, "natural");
    report(1, "checkpoint");
    return (bad || state || dropped || !used) ? 1 : 0;
}
