#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/time.h>
#include <time.h>

static long seconds(void) {
    const char *file = getenv("PLAIN_TEST_AUTH_CLOCK");
    if (!file) return 0;
    FILE *f = fopen(file, "r");
    long delta = 0;
    if (f) { if (fscanf(f, "%ld", &delta) != 1) delta = 0; fclose(f); }
    return delta;
}
int gettimeofday(struct timeval *tv, void *zone) {
    int (*real)(struct timeval *, void *) = dlsym(RTLD_NEXT, "gettimeofday");
    int rc = real(tv, zone);
    if (rc == 0) tv->tv_sec += seconds();
    return rc;
}
int clock_gettime(clockid_t clock, struct timespec *tp) {
    int (*real)(clockid_t, struct timespec *) = dlsym(RTLD_NEXT, "clock_gettime");
    int rc = real(clock, tp);
    if (rc == 0 && clock == CLOCK_REALTIME) tp->tv_sec += seconds();
    return rc;
}
