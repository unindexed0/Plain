/* Deterministic GC pause admission regression; no real collection is run. */
#define _POSIX_C_SOURCE 200809L
#include <assert.h>
#include <time.h>
static unsigned ticks, fail;
static int fake_clock(clockid_t id, struct timespec *t) {
    assert(id == CLOCK_MONOTONIC);
    if (++ticks == fail) return -1;
    *t = (struct timespec){ .tv_nsec = 100 * ticks };
    return 0;
}
#define clock_gettime fake_clock
#define main benchmark_main
#include "gc-list-slice.c"
#undef main
static void cycle(int skip_stop) {
    if (!skip_stop) on_event(GC_EVENT_PRE_STOP_WORLD);
    on_event(GC_EVENT_POST_STOP_WORLD);
    on_event(GC_EVENT_PRE_START_WORLD);
    on_event(GC_EVENT_POST_START_WORLD);
}
int main(void) {
    cycle(0);
    assert(used == 1 && bad == 0 && samples[0].pause == 100);
    for (unsigned i = 1; i <= 4; ++i) {
        fail = ticks + i;
        cycle(0);
        assert(used == 1 && bad == i && dropped == 0);
    }
    fail = 0;
    cycle(1);
    assert(used == 1 && bad == 5);
    cycle(0);
    assert(used == 2 && bad == 5 && !dropped && samples[1].pause == 100);
}
