/* Linux physical probe backend; only linked by profile --physical. */
#define _POSIX_C_SOURCE 200809L
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unwind.h>
extern const uint64_t pl_probe_count;
extern const void *const pl_probe_addrs[];
extern const char *const pl_probe_names[];
extern void pl_wait(double);
enum { FRAMES=16, BUCKETS=128, SYMBOLS=1024, PERIOD=128, SOURCE_ROWS=12 };
typedef struct { unsigned n, scanned, truncated; uint16_t id[FRAMES]; } Stack;
typedef struct { Stack stack; uint64_t time; } Entry;
static Entry entries[BUCKETS];
static Stack last;
static uint64_t at, accounted, unattributed, overflow, inclusive[SYMBOLS], self[SYMBOLS];
static unsigned nentries, countdown;
static const char *last_file, *last_function;
static int last_line;
static struct { const char *file, *function; int line; uint64_t ns; } lines[BUCKETS];
static _Thread_local int active;
static int failed;

static uint64_t now(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_THREAD_CPUTIME_ID, &t) != 0) {
        failed=1; active=0;
        return 0;
    }
    return ((uint64_t)t.tv_sec * 1000000000u) + (uint64_t)t.tv_nsec;
}

static _Unwind_Reason_Code frame(struct _Unwind_Context *ctx, void *opaque) {
    Stack *s=opaque;
    if (s->scanned++ == FRAMES) { s->truncated=1; return _URC_NORMAL_STOP; }
    uintptr_t pc=_Unwind_GetRegionStart(ctx);
    for (unsigned i=0;i<pl_probe_count;++i) {
        if (pc == (uintptr_t)pl_probe_addrs[i]) { s->id[s->n++]=i; break; }
    }
    return _URC_NO_REASON;
}

static void charge(void) {
    uint64_t end=now();
    if (!active || end < at) return;
    uint64_t dt=end-at;
    accounted+=dt;
    if (last_file) {
        for (unsigned k=0;k<BUCKETS;++k) {
            if (!lines[k].file || (lines[k].file==last_file && lines[k].line==last_line &&
                                  lines[k].function==last_function)) {
                lines[k].file=last_file; lines[k].function=last_function;
                lines[k].line=last_line; lines[k].ns+=dt;
                break;
            }
        }
    }
    if (!last.n) { unattributed+=dt; return; }
    unsigned i=0;
    for (; i<nentries; ++i) {
        const Stack *s=&entries[i].stack;
        if (s->n == last.n && s->truncated == last.truncated &&
            !memcmp(s->id,last.id,last.n*sizeof(last.id[0]))) break;
    }
    if (i==nentries) {
        if (i==BUCKETS) { overflow+=dt; return; }
        entries[nentries++].stack=last;
    }
    entries[i].time+=dt;
}

void pl_cpu_at(const char *file,int line,const char *fn,int wait) {
    (void)wait;
    if (!active || countdown--) return;
    charge();
    last=(Stack){0};
    _Unwind_Backtrace(frame,&last);
    last_file=file; last_line=line; last_function=fn;
    countdown=PERIOD-1;
    at=now();  /* do not charge unwind/aggregation overhead */
}

void pl_probe_wait(double ms) {
    if (!active) { pl_wait(ms); return; }
    charge();        /* close the previous interval immediately before wait */
    pl_wait(ms);     /* do not measure any CPU inside this call */
    at=now();
    countdown=0;    /* resample at the next authored statement */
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

static void report(void) {
    if (active) charge();
    if (failed) { fputs("physical probe unavailable\n",stderr); return; }
    active=0;
    fprintf(stderr,"physical CPU estimate: %llu ns (%u stacks), unattributed=%llu overflow=%llu\n",
            (unsigned long long)accounted,nentries,(unsigned long long)unattributed,(unsigned long long)overflow);
    unsigned sorted[SOURCE_ROWS]={0};
    unsigned nsites=0;
    for (unsigned i=0;i<BUCKETS && lines[i].file;++i) {
        unsigned rank=0;
        while (rank<nsites && lines[sorted[rank]].ns>=lines[i].ns) ++rank;
        if (rank==SOURCE_ROWS) continue;
        if (nsites<SOURCE_ROWS) ++nsites;
        for (unsigned j=nsites-1;j>rank;--j) sorted[j]=sorted[j-1];
        sorted[rank]=i;
    }
    for (unsigned rank=0;rank<nsites;++rank) {
        const unsigned site=sorted[rank];
        fputs(rank==0 ? "hottest sampled source: " : "source: ", stderr);
        label(lines[site].file);
        fprintf(stderr, ":%d (%llu ns) ", lines[site].line, (unsigned long long)lines[site].ns);
        label(lines[site].function);
        fputc('\n', stderr);
    }
    for (unsigned i=0;i<nentries;++i) {
        const Stack *s=&entries[i].stack;
        self[s->id[0]]+=entries[i].time;
        fprintf(stderr,"stack%s",s->truncated?" partial":"");
        for (unsigned j=0;j<s->n;++j) {
            fprintf(stderr," %s",pl_probe_names[s->id[j]]);
            unsigned k=0;
            while (k<j && s->id[k]!=s->id[j]) ++k;
            if (k==j) inclusive[s->id[j]]+=entries[i].time;
        }
        fputc('\n',stderr);
    }
    for (unsigned i=0;i<pl_probe_count;++i)
        if (inclusive[i]) fprintf(stderr,"function %s self=%llu inclusive=%llu\n",pl_probe_names[i],
                                 (unsigned long long)self[i],(unsigned long long)inclusive[i]);
}

void pl_cpu_start(void) {
    if (pl_probe_count>SYMBOLS || atexit(report)) {
        fputs("physical probe unavailable\n",stderr);
        return;
    }
    active=1;
    at=now();
}
