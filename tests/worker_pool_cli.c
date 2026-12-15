/* Test-only FFI oracle: hold the four workers, count real callback entries. */
#include <assert.h>
#include <pthread.h>
#include <stdint.h>

static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t changed = PTHREAD_COND_INITIALIZER;
static int active, released, peak, seen[100], distinct;
static pthread_t workers[100];

int64_t poolprobe(int64_t job) {
    pthread_mutex_lock(&lock);
    int64_t result = job;
    if (job == -1) {
        while (active < 4) pthread_cond_wait(&changed, &lock);
        released = 1;
        pthread_cond_broadcast(&changed);
    } else if (job == -2) {
        assert(active == 0 && peak == 4 && distinct == 4);
        for (int i = 0; i < 100; ++i) assert(seen[i] == 1);
        result = peak;
    } else {
        assert(job >= 0 && job < 100);
        assert(++seen[job] == 1);
        int index = 0;
        while (index < distinct && !pthread_equal(workers[index], pthread_self())) ++index;
        if (index == distinct) workers[distinct++] = pthread_self();
        ++active;
        if (active > peak) peak = active;
        assert(active <= 4 && distinct <= 4);
        pthread_cond_broadcast(&changed);
        while (!released) pthread_cond_wait(&changed, &lock);
        --active;
        result = job + 1000;
    }
    pthread_mutex_unlock(&lock);
    return result;
}
