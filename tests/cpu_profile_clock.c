/* Drive the cooperative CPU reporter with a deterministic thread clock. */
#define _POSIX_C_SOURCE 200809L
#include <assert.h>
#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <time.h>

void pl_cpu_start(void);
void pl_cpu_at(const char *, int, const char *, int);

static unsigned reads, fail_on;

int __wrap_clock_gettime(clockid_t id, struct timespec *out) {
    assert(id == CLOCK_THREAD_CPUTIME_ID);
    if (++reads == fail_on) {
        errno = EIO;
        return -1;
    }
    *out = (struct timespec){.tv_nsec = 100 * reads};
    return 0;
}

int main(int argc, char **argv) {
    assert(argc == 2);
    if (!strcmp(argv[1], "startup")) fail_on = 1;
    else if (!strcmp(argv[1], "after-sample")) fail_on = 4;
    else assert(!strcmp(argv[1], "control"));

    pl_cpu_start();
    pl_cpu_at("task.eng", 3, "<main>", 1);
    pl_cpu_at("task.eng", 4, "<main>", 1);
    pl_cpu_at("task.eng", 5, "<main>", 1);
    assert(reads == (fail_on == 1 ? 1 : 4));
    puts("Program result");
    fputs("Program diagnostic\n", stderr);
    return 7;
}
