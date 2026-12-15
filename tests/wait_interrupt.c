/* Linux-only fixture. Arm the alarm at the first real sleep, not at process launch. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <signal.h>
#include <time.h>
#include <unistd.h>

static void alarm_handler(int signo) { (void)signo; }

int nanosleep(const struct timespec *request, struct timespec *remaining) {
    static int tested;
    int (*real_sleep)(const struct timespec *, struct timespec *) =
        dlsym(RTLD_NEXT, "nanosleep");
    if (!real_sleep) _exit(2);
    if (tested) return real_sleep(request, remaining);
    tested = 1;
    struct sigaction action = {.sa_handler = alarm_handler};
    sigemptyset(&action.sa_mask);
    if (sigaction(SIGALRM, &action, NULL) != 0) _exit(2);
    ualarm(20000, 0);
    int result = real_sleep(request, remaining);
    if (result != -1 || errno != EINTR) _exit(3);
    return result;
}
