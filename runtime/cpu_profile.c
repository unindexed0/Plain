/* Cooperative, main-thread-only statement sampling. Linked only by plain profile.
 * No signal handlers, external process access, wall time or allocations on the hot path. */
#define _POSIX_C_SOURCE 200809L
#ifdef __linux__
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include <string.h>

enum { CAPACITY = 2048, LIMIT = 20 };
typedef struct {
    const char *file, *function;
    int line;
    uint64_t ns, samples;
} Site;

static Site sites[CAPACITY], last;
static uint64_t baseline, total, samples, overflow;
static uint32_t remaining, seed = 0x91572a3u;
static _Thread_local int enabled;
static int waiting, failed;

static uint64_t cpu_now(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_THREAD_CPUTIME_ID, &t) != 0) {
        failed = 1;
        enabled = 0;
        return 0;
    }
    return (uint64_t)t.tv_sec * 1000000000u + (uint64_t)t.tv_nsec;
}

/* Estimate each interval by its most recent statement. Jitter avoids aligning
 * every observation with the same instruction in regular loops. */
static void sample(void) {
    uint64_t now = cpu_now();
    if (!enabled || now < baseline) return;
    uint64_t delta = now - baseline;
    baseline = now;
    seed = 1664525u * seed + 1013904223u;
    remaining = 128u + (seed >> 24);
    if (!last.file) return;
    total += delta;
    samples++;
    unsigned index = (unsigned)(last.line * 2654435761u) % CAPACITY;
    for (unsigned n = 0; n < CAPACITY; ++n) {
        Site *site = &sites[(index + n) % CAPACITY];
        if (!site->file) *site = last;
        if (site->line == last.line && site->file == last.file && site->function == last.function) {
            site->samples++;
            site->ns += delta;
            return;
        }
    }
    overflow += delta;
}

void pl_cpu_at(const char *file, int line, const char *function, int wait) {
    if (!enabled) return;
    if (waiting || wait || remaining == 0) sample();
    else remaining--;
    last.file = file;
    last.function = function;
    last.line = line;
    waiting = wait;
}

static int order(const void *a, const void *b) {
    uint64_t x = ((const Site *)a)->ns, y = ((const Site *)b)->ns;
    return (x < y) - (x > y);
}

/* Keep names on a single bounded line even for unusual source paths. */
static void label(const char *s) {
    size_t length = strnlen(s, 160);
    if (length == 160)
        while (length && ((unsigned char)s[length] & 0xc0) == 0x80) --length;
    for (size_t i = 0; i < length; ++i) {
        unsigned char c = (unsigned char)s[i];
        /* UTF-8 next line, line separator and paragraph separator. */
        if (c == 0xc2 && i + 1 < length && (unsigned char)s[i + 1] == 0x85) {
            c = '?';
            i++;
        } else if (c == 0xe2 && i + 2 < length && (unsigned char)s[i + 1] == 0x80 &&
                   ((unsigned char)s[i + 2] == 0xa8 || (unsigned char)s[i + 2] == 0xa9)) {
            c = '?';
            i += 2;
        }
        fputc(c < 32 || c == 127 ? '?' : c, stderr);
    }
}

static void finish(void) {
    if (enabled) sample();
    if (failed || !enabled) {
        fputs("CPU profile unavailable: main-thread clock could not be read.\n", stderr);
        return;
    }
    enabled = 0;
    qsort(sites, CAPACITY, sizeof(Site), order);
    fprintf(stderr, "CPU profile (partial; cooperative main-thread estimates): %llu ns, %llu samples\n",
            (unsigned long long)total, (unsigned long long)samples);
    uint64_t omitted = overflow;
    for (int i = 0; i < CAPACITY && sites[i].ns; ++i) {
        Site *s = sites + i;
        if (i >= LIMIT) { omitted += s->ns; continue; }
        fprintf(stderr, "  %llu ns  %llu samples  ", (unsigned long long)s->ns, (unsigned long long)s->samples);
        label(s->file);
        fprintf(stderr, ":%d  ", s->line);
        label(s->function);
        fputc('\n', stderr);
    }
    if (omitted) fprintf(stderr, "  %llu ns omitted\n", (unsigned long long)omitted);
}

void pl_cpu_start(void) {
    if (atexit(finish) != 0) {
        fputs("CPU profile unavailable: could not install report.\n", stderr);
        return;
    }
    enabled = 1;
    baseline = cpu_now();
}
#endif
