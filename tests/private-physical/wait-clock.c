/* A CPU-heavy wait stub proves the boundary without relying on elapsed time. */
#define _POSIX_C_SOURCE 200809L
#include <assert.h>
#include <time.h>
static long tick;
static int break_clock;
static int clock_probe(clockid_t id, struct timespec *out) {
    assert(id==CLOCK_THREAD_CPUTIME_ID);
    if (break_clock) return -1;
    *out=(struct timespec){0,tick};
    return 0;
}
#define clock_gettime clock_probe
#include "probe.c"
const uint64_t pl_probe_count=1;
const void *const pl_probe_addrs[]={0};
const char *const pl_probe_names[]={"main"};
void pl_wait(double ms) { (void)ms; tick+=100; }
int main(int argc, char **argv) {
    (void)argv;
    if (argc > 1) {
        break_clock=1;
        pl_cpu_start();
        assert(failed && !active);
        return 0;
    }
    active=1;
    last=(Stack){.n=1,.id={0}};
    tick=10;
    pl_probe_wait(1);
    assert(accounted==10 && at==110);
    tick=130;
    charge();
    assert(accounted==30 && entries[0].time==30);
}
