/* Start-up, errors, printing, numbers, input and command-line arguments, work done at the same time. */
#define GC_THREADS
#include <errno.h>
#include <gc.h>
#include <pthread.h>
#include <math.h>
#include <setjmp.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/time.h>
#if !defined(__wasi__) && !defined(_WIN32)
#include <sys/wait.h>
#endif
#ifdef _WIN32
#include <windows.h>
#define LOCALTIME(t, out) localtime_s((out), (t))
static long CORES(void) {
    SYSTEM_INFO si;
    GetSystemInfo(&si);
    return (long)si.dwNumberOfProcessors;
}
#else
#define LOCALTIME(t, out) localtime_r((t), (out))
#define CORES() sysconf(_SC_NPROCESSORS_ONLN)
#endif
#include <time.h>
#include <unistd.h>

#include "plain_rt.h"
#include "trace_runtime.h"

/* Each thread has its own place in the program, its own "try" blocks and its own last error. */
_Thread_local int pl_line;
_Thread_local const char *pl_file = "";
void (*pl_debug_finished)(void), (*pl_debug_failed)(void), (*pl_debug_unwind)(int);
int (*pl_debug_depth)(void);

static int g_argc;
static char **g_argv;
static _Thread_local unsigned long long rng_state;

#if defined(__linux__) && !defined(__wasi__)
static pthread_t profile_main;
#endif

static _Thread_local int main_errors;

void pl_init(int argc, char **argv) {
    main_errors = 1;
    trace_adopt_environment();
#if defined(__linux__) && !defined(__wasi__)
    profile_main = pthread_self();
#endif
    GC_set_all_interior_pointers(1);   /* texts that grow in place are pointed to past their header */
    GC_INIT();
    g_argc = argc;
    g_argv = argv;
#ifdef __wasi__
    rng_state = (unsigned long long)time(NULL) ^ 0x9E3779B97F4A7C15ULL;
#else
    rng_state = (unsigned long long)time(NULL) ^ ((unsigned long long)getpid() << 32) ^ 0x9E3779B97F4A7C15ULL;
#endif
}

void pl_exit(void) {
    fflush(stdout);
    if (pl_debug_finished) pl_debug_finished();
    exit(0);
}

/* "try the following": a stack of places to jump back to when something goes wrong */
typedef struct Trap {
    jmp_buf jb;
    struct Trap *prev;
    int debug_depth;
} Trap;

static _Thread_local const char *error_kind = "failure";   /* what sort of thing went wrong; always a constant */
/* The garbage collector does not look into thread-local memory, so what a thread keeps there lives in
   memory it does look at: static memory for the main thread, uncollectable cells for the others. */
typedef struct {
    char *message;
    int64_t *payload;
    int line;
    const char *file;
    Trap *active;   /* root the chain of heap jump buffers, not just the error */
} Caught;
static Caught main_error = {.message = ""};
static _Thread_local Caught *error_cell;
/* Unregistered threads must never jump into another thread. As before,
   running authored code with GC roots requires pl_init or worker setup. */
static _Thread_local Caught local_error = {.message = ""};
#define caught (*(error_cell ? error_cell : main_errors ? &main_error : &local_error))
#define traps (caught.active)
#define last_error (caught.message)

void *pl_try_push(void) {
    Trap *t = GC_MALLOC(sizeof *t);
    t->prev = traps;
    t->debug_depth = pl_debug_depth ? pl_debug_depth() : 0;
    traps = t;
    return t->jb;
}

void pl_try_pop(void) {
    if (traps) traps = traps->prev;
}

char *pl_error_text(void) { return last_error; }

static void fail_with(int64_t *payload, const char *kind, const char *fmt, va_list ap) __attribute__((noreturn));

static void fail_with(int64_t *payload, const char *kind, const char *fmt, va_list ap) {
    char msg[4096];
    vsnprintf(msg, sizeof msg, fmt, ap);
    if (traps) {
        Trap *t = traps;
        caught = (Caught){pl_strdup(msg), payload, pl_line, pl_file, t->prev};
        error_kind = kind;
        if (pl_debug_unwind) pl_debug_unwind(t->debug_depth);
        longjmp(t->jb, 1);
    }
    fflush(stdout);
    fprintf(stderr, "%s, line %d:\n%s\n", pl_file, pl_line, msg);
    if (pl_debug_failed) pl_debug_failed();
    exit(1);
}

void pl_fail(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    fail_with(NULL, "failure", fmt, ap);
}

void pl_fail_kind(const char *kind, const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    fail_with(NULL, kind, fmt, ap);
}

char *pl_error_kind(void) { return (char *)error_kind; }

/* "fail with ... as "payment"" */
void pl_raise_kind(const char *text, const char *kind) { pl_fail_kind(nz(kind), "%s", nz(text)); }   /* kind: a constant */

void pl_raise(const char *text) { pl_fail("%s", nz(text)); }

/* the error that was caught goes on, as it was (after a change made as one was undone) */
static void propagate(int64_t *payload, const char *kind, const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    fail_with(payload, kind, fmt, ap);
}

void pl_fail_again(void) { propagate(caught.payload, error_kind, "%s", last_error); }

/* "f applied to x" where f was never given a function */
void pl_no_function(const char *what) { pl_fail_kind("function", "\"%s\" holds no function yet.", what); }

#if defined(__wasi__) && defined(PLAIN_WASI_REGIONS)
#include <stddef.h>

/* No scanning of the Wasm stack or compiler locals. The compiler proves that
 * only the scalar result of this region survives; all allocation is private. */
typedef union WasmBlock WasmBlock;
union WasmBlock {
    max_align_t alignment;
    WasmBlock *next;
};
static WasmBlock *wasm_temporary;
static int wasm_region;

void pl_wasi_region_begin(void) {
    if (wasm_region || wasm_temporary) abort();
    wasm_region = 1;
}

void pl_wasi_region_end(void) {
    if (!wasm_region) abort();
    while (wasm_temporary) {
        WasmBlock *block = wasm_temporary;
        wasm_temporary = block->next;
        free(block);
    }
    wasm_region = 0;
}

static void *wasm_region_alloc(size_t size, int clear) {
    if (size > SIZE_MAX - sizeof(WasmBlock)) abort();
    WasmBlock *block = malloc(sizeof *block + size);
    if (!block) abort();
    block->next = wasm_temporary;
    wasm_temporary = block;
    return clear ? memset(block + 1, 0, size) : block + 1;
}
#endif

void *pl_alloc(int64_t n) {   /* 64-bit on every platform, as generated code calls it */
#if defined(__wasi__) && defined(PLAIN_WASI_REGIONS)
    if (wasm_region) {
        if (n < 0 || (uint64_t)n > SIZE_MAX) abort();
        return wasm_region_alloc(n ? (size_t)n : 1, 1);
    }
#endif
    return GC_MALLOC(n ? (size_t)n : 1);
}
char *pl_alloc_text(size_t n) {
#if defined(__wasi__) && defined(PLAIN_WASI_REGIONS)
    if (wasm_region) return wasm_region_alloc(n ? n : 1, 0);
#endif
    return GC_MALLOC_ATOMIC(n ? n : 1);
}
const char *nz(const char *s) { return s ? s : ""; }

char *pl_strdup(const char *s) {
    s = nz(s);
    size_t n = strlen(s);
    char *p = pl_alloc_text(n + 1);
    memcpy(p, s, n + 1);
    return p;
}

/* ── growable text ── */

void buf_put(Buf *b, const char *s, size_t n) {
    if (b->n + n + 1 > b->cap) {
        size_t cap = (b->n + n + 1) * 2;
        char *p = pl_alloc_text(cap);
        if (b->p) memcpy(p, b->p, b->n);
        b->p = p;
        b->cap = cap;
    }
    memcpy(b->p + b->n, s, n);
    b->n += n;
    b->p[b->n] = 0;
}

void buf_putc(Buf *b, char c) { buf_put(b, &c, 1); }
void buf_puts(Buf *b, const char *s) { buf_put(b, nz(s), strlen(nz(s))); }

char *buf_take(Buf *b) {
    char *p = b->p ? b->p : pl_strdup("");
    b->p = NULL;
    b->n = b->cap = 0;
    return p;
}

static int is_space(char c) { return c == ' ' || c == '\t' || c == '\r' || c == '\n'; }

/* parts of a line are joined with one space, except around spaces and before punctuation */
void buf_piece(Buf *b, const char *s) {
    if (!s || !*s) return;
    if (b->n && !is_space(b->p[b->n - 1]) && !strchr("([", b->p[b->n - 1]) && !is_space(s[0]) &&
        !strchr(".,!?;:)]", s[0]))
        buf_putc(b, ' ');
    buf_puts(b, s);
}

/* ── formatting values ── */

void pl_format_float(char *out, size_t size, double x) {
    snprintf(out, size, "%.12g", x);
    if (!strpbrk(out, ".eni")) strncat(out, ".0", size - strlen(out) - 1);
}

int pl_desc_boxed(const char *d) { return *d == 'i' || *d == 'f' || *d == 'b' || *d == 'C'; }

void *pl_box(int64_t v) {
    int64_t *p = GC_MALLOC_ATOMIC(sizeof(int64_t));
    *p = v;
    return p;
}

int64_t pl_unbox_or(void *box, int64_t otherwise) { return box ? *(int64_t *)box : otherwise; }

const char *pl_skip_desc(const char *d) {
    if (*d == 'L' || *d == '?') return pl_skip_desc(d + 1);
    if (*d == 'M') return pl_skip_desc(pl_skip_desc(d + 1));
    if (*d == 'K' || *d == 'C') return strchr(d, '.') + 1;
    return d + 1;
}

/* ── things of declared kinds: a row of slots, one per field ── */

static const Kind *kinds;
static int nkinds;

void pl_register_kinds(const Kind *table, int32_t n) {
    kinds = table;
    nkinds = n;
}

const Kind *pl_kind(const char *desc) { return &kinds[atoi(desc + 1)]; }
const Kind *pl_kind_at(int32_t id) { return &kinds[id]; }

int64_t *pl_obj_new(int32_t id) {
    const Kind *k = &kinds[id];
    int64_t *o = pl_alloc((k->nfields + 1) * sizeof(int64_t));
    o[0] = id;
    for (int i = 0; i < k->nfields; i++) o[i + 1] = pl_zero_slot(k->descs[i]);
    return o;
}

static int64_t *object(int64_t *o, int32_t id) {
    if (!o) pl_fail_kind("nothing", "There is no %s here: it is nothing.", kinds[id].name);
    return o;
}

int64_t pl_obj_get(int64_t *o, int32_t id, int32_t field) { return object(o, id)[field + 1]; }
void pl_obj_set(int64_t *o, int32_t id, int32_t field, int64_t v) { object(o, id)[field + 1] = v; }

/* "pet is a dog": the thing's kind is that kind or a kind of it */
int32_t pl_is_kind(int64_t *o, int32_t id) {
    for (int32_t k = o ? (int32_t)o[0] : -1; k >= 0; k = kinds[k].parent)
        if (k == id) return 1;
    return 0;
}

/* A typed handler matches the record itself, never a user-supplied string tag. */
int64_t *pl_catch_record(int32_t id) {
    if (!pl_is_kind(caught.payload, id)) {
        pl_line = caught.line;
        pl_file = caught.file;
        pl_fail_again();
    }
    return caught.payload;
}

/* "pet as a dog" */
int64_t *pl_as_kind(int64_t *o, int32_t id, const char *what) {
    if (!pl_is_kind(o, id)) {
        if (!o) pl_fail_kind("kind", "\"%s\" is nothing, not a %s.", what, kinds[id].name);
        pl_fail_kind("kind", "\"%s\" is a %s, not a %s.", what, kinds[o[0]].name, kinds[id].name);
    }
    return o;
}

char *pl_kind_name(int64_t *o) { return pl_strdup(o ? kinds[o[0]].name : "nothing"); }

static _Thread_local int format_depth;

const char *pl_format(Buf *b, int64_t v, const char *d) {
    char tmp[64];
    double x;
    switch (*d) {
    case 'i':
        snprintf(tmp, sizeof tmp, "%lld", (long long)v);
        buf_puts(b, tmp);
        return d + 1;
    case 'f':
        memcpy(&x, &v, sizeof x);
        pl_format_float(tmp, sizeof tmp, x);
        buf_puts(b, tmp);
        return d + 1;
    case 's':
        buf_puts(b, (const char *)(intptr_t)v);
        return d + 1;
    case 'b':
        buf_puts(b, v ? "true" : "false");
        return d + 1;
    case 'F':
        buf_puts(b, "function");
        return d + 1;
    case 'J':
        buf_puts(b, "background work");
        return d + 1;
    case 'R':
        pl_ratio_text(b, (Ratio *)(intptr_t)v);
        return d + 1;
    case 'C':
        pl_money_text(b, v, d);
        return pl_skip_desc(d);
    case '?':
        if (!v) buf_puts(b, "nothing");
        else pl_format(b, pl_desc_boxed(d + 1) ? *(int64_t *)(intptr_t)v : v, d + 1);
        return pl_skip_desc(d);
    case 'L': {
        List *l = (List *)(intptr_t)v;
        if (!l || l->len == 0) buf_puts(b, "nothing");
        for (int64_t i = 0; l && i < l->len; i++) {
            if (i) buf_puts(b, i == l->len - 1 ? " and " : ", ");
            pl_format(b, l->items[i], d + 1);
        }
        return pl_skip_desc(d);
    }
    case 'K': {
        int64_t *o = (int64_t *)(intptr_t)v;
        const Kind *k = o ? &kinds[o[0]] : pl_kind(d);   /* the kind it really is */
        if (!o) buf_puts(b, "nothing");
        else if (format_depth >= 3) {
            buf_puts(b, k->name);
            buf_puts(b, " (...)");
        } else {
            format_depth++;
            buf_puts(b, k->name);
            buf_puts(b, " (");
            for (int i = 0; i < k->nfields; i++) {
                if (i) buf_puts(b, ", ");
                buf_puts(b, k->fields[i]);
                buf_puts(b, ": ");
                pl_format(b, o[i + 1], k->descs[i]);
            }
            buf_putc(b, ')');
            format_depth--;
        }
        return pl_skip_desc(d);
    }
    default: { /* 'M' */
        Map *m = (Map *)(intptr_t)v;
        const char *kd = d + 1, *vd = pl_skip_desc(kd);
        List *keys = m ? pl_map_keys(m) : NULL;
        if (!keys || keys->len == 0) buf_puts(b, "nothing");
        for (int64_t i = 0; keys && i < keys->len; i++) {
            if (i) buf_puts(b, ", ");
            pl_format(b, keys->items[i], kd);
            buf_puts(b, ": ");
            pl_format(b, pl_map_value_at(m, keys->items[i]), vd);
        }
        return pl_skip_desc(d);
    }
    }
}

char *pl_to_text(int64_t v, const char *desc) {
    Buf b = {0};
    pl_format(&b, v, desc);
    return buf_take(&b);
}

static Buf main_out, main_cat;   /* out: the line being said; cat: text being glued for "and then" values */
static _Thread_local Buf *cat_buf, *out_buf;
void (*pl_log_say)(const char *, int);
#define cat (*(cat_buf ? cat_buf : &main_cat))
#define said (*(out_buf ? out_buf : &main_out))

/* A thread that runs a site's rules: its own line being said, text being glued, error and random numbers, kept
   where the collector looks (it does not look into thread-local memory). */
void pl_thread_begin(const char *file) {
    cat_buf = GC_MALLOC_UNCOLLECTABLE(sizeof(Buf));
    out_buf = GC_MALLOC_UNCOLLECTABLE(sizeof(Buf));
    error_cell = GC_MALLOC_UNCOLLECTABLE(sizeof *error_cell);
    *error_cell = (Caught){.message = ""};
    pl_file = file;
    pl_random_bytes(&rng_state, sizeof rng_state);
}

static void piece_value(Buf *b, int64_t v, const char *desc) {
    Buf tmp = {0};
    pl_format(&tmp, v, desc);
    buf_piece(b, tmp.p);
}

void pl_out_text(const char *s) { buf_piece(&said, s); }
void pl_out_value(int64_t v, const char *desc) { piece_value(&said, v, desc); }

void pl_out_int(int64_t v) {
    char tmp[32];
    snprintf(tmp, sizeof tmp, "%lld", (long long)v);
    buf_piece(&said, tmp);
}

void pl_out_float(double x) {
    char tmp[64];
    pl_format_float(tmp, sizeof tmp, x);
    buf_piece(&said, tmp);
}

void pl_out_print(void) {
    if (pl_log_say) pl_log_say(said.p ? said.p : "", pl_line);
    else {
#if !defined(__wasi__) && !defined(_WIN32)
        flockfile(stdout);
#endif
        fwrite(said.p ? said.p : "", 1, said.n, stdout);
        fputc('\n', stdout);
#if !defined(__wasi__) && !defined(_WIN32)
        funlockfile(stdout);
#endif
    }
    said.n = 0;
    if (said.p) said.p[0] = 0;
}

/* the text of the line being built, for replies; the buffer is reset */
char *pl_out_take(void) {
    char *s = pl_strdup(said.p ? said.p : "");
    said.n = 0;
    if (said.p) said.p[0] = 0;
    return s;
}

void pl_cat_begin(void) {
    cat.n = 0;
    if (cat.p) cat.p[0] = 0;
}

void pl_cat_text(const char *s) { buf_piece(&cat, s); }
void pl_cat_value(int64_t v, const char *desc) { piece_value(&cat, v, desc); }

void pl_cat_int(int64_t v) {
    char tmp[32];
    snprintf(tmp, sizeof tmp, "%lld", (long long)v);
    buf_piece(&cat, tmp);
}

void pl_cat_float(double x) {
    char tmp[64];
    pl_format_float(tmp, sizeof tmp, x);
    buf_piece(&cat, tmp);
}

char *pl_cat_end(void) { return pl_strdup(cat.p ? cat.p : ""); }

/* ── slots ── */

int pl_slot_equal(int64_t a, int64_t b, char kind) {
    if (kind == 'R') return pl_ratio_cmp((Ratio *)(intptr_t)a, (Ratio *)(intptr_t)b) == 0;
    if (kind == 'f') {
        double x, y;
        memcpy(&x, &a, sizeof x);
        memcpy(&y, &b, sizeof y);
        return x == y;
    }
    if (kind == 's') return strcmp(nz((const char *)(intptr_t)a), nz((const char *)(intptr_t)b)) == 0;
    return a == b;
}

int pl_slot_compare(int64_t a, int64_t b, char kind) {
    if (kind == 'R') return pl_ratio_cmp((Ratio *)(intptr_t)a, (Ratio *)(intptr_t)b);
    if (kind == 'f') {
        double x, y;
        memcpy(&x, &a, sizeof x);
        memcpy(&y, &b, sizeof y);
        return (x > y) - (x < y);
    }
    if (kind == 's') return strcmp(nz((const char *)(intptr_t)a), nz((const char *)(intptr_t)b));
    return (a > b) - (a < b);
}

int64_t pl_zero_slot(const char *desc) {
    switch (*desc) {
    case 's': return (int64_t)(intptr_t)pl_strdup("");
    case 'L': return (int64_t)(intptr_t)pl_list_of(desc + 1);
    case 'M': return (int64_t)(intptr_t)pl_map_new(desc[1] == 's');
    case 'R': return (int64_t)(intptr_t)pl_ratio_from_int(0);
    default: return 0; /* 0, 0.0 and false are all zero bits */
    }
}

/* ── numbers ── */

int64_t pl_div(int64_t a, int64_t b) {
    if (b == 0) pl_fail_kind("math", "Division by zero.");
    if (b == -1) return (int64_t)(0 - (uint64_t)a);
    return a / b;
}

int64_t pl_rem(int64_t a, int64_t b) {
    if (b == 0) pl_fail_kind("math", "Division by zero.");
    if (b == -1) return 0;
    return a % b;
}

int64_t pl_ipow(int64_t a, int64_t b) {
    if (b < 0) pl_fail_kind("math", "A whole number to a negative power is a fraction. Use a decimal, for example 2.0.");
    uint64_t r = 1, x = (uint64_t)a;
    while (b) {
        if (b & 1) r *= x;
        x *= x;
        b >>= 1;
    }
    return (int64_t)r;
}

double pl_fdiv(double a, double b) {
    if (b == 0) pl_fail_kind("math", "Division by zero.");
    return a / b;
}

double pl_fmod(double a, double b) {
    if (b == 0) pl_fail_kind("math", "Division by zero.");
    return fmod(a, b);
}

double pl_fpow(double a, double b) { return pow(a, b); }

double pl_sqrt(double x) {
    if (x < 0) pl_fail_kind("math", "I can't take the square root of a negative number.");
    return sqrt(x);
}

int64_t pl_round(double x) { return (int64_t)llround(x); }
int64_t pl_floor(double x) { return (int64_t)floor(x); }
int64_t pl_ceil(double x) { return (int64_t)ceil(x); }

/* "  -42 " is a whole number; up to 18 digits */
int pl_match_int(const char *s, int64_t *out) {
    s = nz(s);
    while (is_space(*s)) s++;
    const char *start = s;
    if (*s == '+' || *s == '-') s++;
    const char *digits = s;
    while (*s >= '0' && *s <= '9') s++;
    size_t n = s - digits;
    while (is_space(*s)) s++;
    if (*s || n == 0 || n > 18) return 0;
    if (out) *out = strtoll(start, NULL, 10);
    return 1;
}

/* "3", "-2.5"; digits are required on both sides of the point */
int pl_match_decimal(const char *s, double *out) {
    s = nz(s);
    while (is_space(*s)) s++;
    const char *start = s;
    if (*s == '+' || *s == '-') s++;
    const char *digits = s;
    while (*s >= '0' && *s <= '9') s++;
    if (s == digits) return 0;
    if (*s == '.') {
        const char *frac = ++s;
        while (*s >= '0' && *s <= '9') s++;
        if (s == frac) return 0;
    }
    const char *end = s;
    while (is_space(*s)) s++;
    if (*s) return 0;
    if (out) {
        char tmp[400];
        size_t n = end - start < 399 ? (size_t)(end - start) : 399;
        memcpy(tmp, start, n);
        tmp[n] = 0;
        *out = strtod(tmp, NULL);
    }
    return 1;
}

int64_t pl_text_to_int(const char *s) {
    int64_t v;
    if (!pl_match_int(s, &v)) pl_fail_kind("number", "\"%s\" is not a whole number.", nz(s));
    return v;
}

double pl_text_to_float(const char *s) {
    double v;
    if (!pl_match_decimal(s, &v)) pl_fail_kind("number", "\"%s\" is not a number.", nz(s));
    return v;
}

int32_t pl_text_is_number(const char *s) { return pl_match_decimal(s, NULL); }

int64_t pl_random(int64_t lo, int64_t hi) {
    if (hi < lo) {
        int64_t t = lo;
        lo = hi;
        hi = t;
    }
    rng_state ^= rng_state << 13;
    rng_state ^= rng_state >> 7;
    rng_state ^= rng_state << 17;
    unsigned long long range = (unsigned long long)(hi - lo) + 1;
    return lo + (int64_t)(range ? rng_state % range : rng_state);
}

double pl_random_float(double lo, double hi) {
    rng_state ^= rng_state << 13;
    rng_state ^= rng_state >> 7;
    rng_state ^= rng_state << 17;
    return lo + (hi - lo) * ((double)(rng_state >> 11) * (1.0 / 9007199254740992.0));
}

double pl_log(double x) {
    if (x <= 0) pl_fail_kind("math", "I can't take the logarithm of zero or a negative number.");
    return log(x);
}

/* ── time ── */

int64_t *pl_obj_new(int32_t id);

int64_t *pl_now(int32_t moment) {
    static const char *days[] = {"Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"};
    time_t t = time(NULL);
    struct tm tm;
    LOCALTIME(&t, &tm);
    int64_t *o = pl_obj_new(moment);
    o[1] = tm.tm_year + 1900, o[2] = tm.tm_mon + 1, o[3] = tm.tm_mday;   /* o[0] is the kind */
    o[4] = tm.tm_hour, o[5] = tm.tm_min, o[6] = tm.tm_sec;
    o[7] = (int64_t)(intptr_t)days[(tm.tm_wday + 6) % 7];
    return o;
}

int64_t pl_timestamp(void) { return (int64_t)time(NULL); }

int64_t pl_millis(void) {
    struct timeval tv;
    gettimeofday(&tv, NULL);
    return (int64_t)tv.tv_sec * 1000 + tv.tv_usec / 1000;
}

/* "a new id": 16 letters of Crockford's base 32, 10 for the milliseconds since 1970 and 6 random (30 bits), so
 * ids sort by when they were made. Within one program each id is greater than the one before: one made in the
 * same millisecond takes the last random part plus one. */
static pthread_mutex_t id_lock = PTHREAD_MUTEX_INITIALIZER;
static int64_t id_ms, id_rnd = -1;

char *pl_new_id(const char *prefix) {
    static const char digits[] = "0123456789ABCDEFGHJKMNPQRSTVWXYZ";
    uint32_t r;
    pl_random_bytes(&r, sizeof r);
    int64_t ms = pl_millis();
    pthread_mutex_lock(&id_lock);
    if (ms > id_ms || id_rnd < 0) id_ms = ms, id_rnd = r & 0x3FFFFFFF;
    else if (++id_rnd > 0x3FFFFFFF) id_ms++, id_rnd = 0;
    ms = id_ms, r = (uint32_t)id_rnd;
    pthread_mutex_unlock(&id_lock);
    size_t n = strlen(nz(prefix));
    char *out = pl_alloc_text(n + 17);
    memcpy(out, nz(prefix), n);
    for (int i = 9; i >= 0; i--) out[n + i] = digits[ms & 31], ms >>= 5;
    for (int i = 15; i >= 10; i--) out[n + i] = digits[r & 31], r >>= 5;
    out[n + 16] = 0;
    return out;
}

void pl_wait(double ms) {
    if (ms <= 0) return;
    fflush(stdout);
    struct timespec ts = {(time_t)(ms / 1000), (long)((ms - (double)(time_t)(ms / 1000) * 1000) * 1e6)};
    struct timespec remaining;
    while (nanosleep(&ts, &remaining) == -1 && errno == EINTR)
        ts = remaining;
}

/* ── the system: environment and other programs ── */

static int64_t exit_code;

char *pl_env(const char *name) { return pl_strdup(getenv(nz(name))); }

void pl_check_settings(const char **names, int32_t count) {
    Buf missing = {0};
    for (int32_t i = 0; i < count; i++) {
        const char *value = getenv(names[i]);
        if (value && *value) continue;
        buf_puts(&missing, missing.n ? ", " : "Missing settings: ");
        buf_puts(&missing, names[i]);
    }
    if (missing.n) {
        fprintf(stderr, "%s:\n%s.\n", pl_file, missing.p);
        if (pl_debug_failed) pl_debug_failed();
        exit(1);
    }
}

int32_t pl_secret_eq(const char *a, const char *b) {
    size_t n = strlen(a);
    if (n != strlen(b)) return 0;
    unsigned mismatch = 0;
    for (size_t i = 0; i < n; i++) mismatch |= (unsigned)(a[i] ^ b[i]);
    return mismatch == 0;
}
int64_t pl_exit_code(void) { return exit_code; }

#ifdef __wasi__
/* WebAssembly can't start other programs; "plain build --target wasm" refuses programs that do. */
int64_t pl_run(const char *cmd) { pl_fail("I couldn't run \"%s\".", nz(cmd)); }
char *pl_run_output(const char *cmd) { pl_fail("I couldn't run \"%s\".", nz(cmd)); }
#else
#ifdef _WIN32
static int64_t status_code(int status) { return status; }   /* Windows gives the exit code itself */
#else
static int64_t status_code(int status) { return WIFEXITED(status) ? WEXITSTATUS(status) : 1; }
#endif

int64_t pl_run(const char *cmd) {
    fflush(stdout);
    exit_code = status_code(system(nz(cmd)));
    return exit_code;
}

char *pl_run_output(const char *cmd) {
    fflush(stdout);
    FILE *p = popen(nz(cmd), "r");
    if (!p) pl_fail("I couldn't run \"%s\".", nz(cmd));
    Buf b = {0};
    char chunk[4096];
    size_t n;
    while ((n = fread(chunk, 1, sizeof chunk, p)) > 0) buf_put(&b, chunk, n);
    exit_code = status_code(pclose(p));
    return buf_take(&b);
}

#endif

/* ── input ── */

static char *read_answer(const char *prompt) {
    prompt = nz(prompt);
    size_t n = strlen(prompt);
    fputs(prompt, stdout);
    if (n && prompt[n - 1] != ' ' && prompt[n - 1] != '\n') fputc(' ', stdout);
    fflush(stdout);
    Buf b = {0};
    int c;
    while ((c = getchar()) != EOF && c != '\n') buf_putc(&b, (char)c);
    if (c == EOF && b.n == 0) pl_fail_kind("input", "There is no more input to read.");
    if (b.n && b.p[b.n - 1] == '\r') b.p[--b.n] = 0;
    return buf_take(&b);
}

char *pl_ask_text(const char *prompt) { return read_answer(prompt); }

int64_t pl_ask_int(const char *prompt) {
    int64_t v;
    for (;;) {
        if (pl_match_int(read_answer(prompt), &v)) return v;
        fputs("Please type a whole number.\n", stdout);
    }
}

double pl_ask_float(const char *prompt) {
    double v;
    for (;;) {
        if (pl_match_decimal(read_answer(prompt), &v)) return v;
        fputs("Please type a number.\n", stdout);
    }
}

List *pl_arguments(void) {
    List *l = pl_list_new();
    for (int i = 1; i < g_argc; i++) pl_list_add(l, (int64_t)(intptr_t)pl_strdup(g_argv[i]));
    return l;
}

/* ── "E for every x in L, at the same time": every item in its own thread, results in order ── */

typedef int64_t (*SlotFn)(void *env, int64_t item);

typedef struct {
    List *items;
    int64_t n;
    void *venv, *kenv;
    SlotFn vfn, kfn;          /* the value of an item; whether to keep it ("where"); either may be missing */
    int64_t *vals;
    char *keep;
    int64_t next, err_at;     /* the next item to work on; the first item that failed */
    char *err;
    int64_t *err_payload;
    const char *err_kind;
    int err_line, line;
    const char *err_file, *file;
    unsigned long long seed;
    pthread_mutex_t mu;
} Job;

/* No thread available: borrow this thread, not its error state. Both workers catch
 * failures locally and store them in the job before returning; the caller's traps
 * must be restored before pl_par_map or pl_job_wait propagates such a failure.
 * Keep the saved roots in this stack frame, outside the workers' setjmp frames. */
static void worker_inline(void *(*worker)(void *), void *job) {
    Caught *saved_cell = error_cell;
    const char *saved_kind = error_kind, *saved_file = pl_file;
    Buf *saved_cat = cat_buf;
    unsigned long long saved_rng = rng_state;
    int saved_line = pl_line, saved_depth = format_depth;

    /* The caller's chain stays rooted in its own cell while the worker borrows this thread. */
    error_kind = "failure";
    format_depth = 0;
    worker(job);   /* allocates and frees its own error_cell and cat_buf */

    error_cell = saved_cell;
    error_kind = saved_kind;
    cat_buf = saved_cat;
    rng_state = saved_rng;
    pl_line = saved_line;
    pl_file = saved_file;
    format_depth = saved_depth;
}

static void *par_worker(void *arg) {
    Job *j = arg;
    cat_buf = GC_MALLOC_UNCOLLECTABLE(sizeof(Buf));
    error_cell = GC_MALLOC_UNCOLLECTABLE(sizeof *error_cell);
    *error_cell = (Caught){.message = ""};
    rng_state = j->seed ^ (unsigned long long)(uintptr_t)cat_buf;
    for (;;) {
        int64_t i = __atomic_fetch_add(&j->next, 1, __ATOMIC_SEQ_CST);
        if (i >= j->n) break;
        if (i > __atomic_load_n(&j->err_at, __ATOMIC_SEQ_CST)) continue;   /* an earlier item failed */
        pl_line = j->line;
        pl_file = j->file;
        Trap t;
        t.prev = NULL;
        t.debug_depth = 0;
        traps = &t;
        if (setjmp(t.jb) == 0) {
            int64_t item = j->items->items[i];
            int64_t k = j->kfn ? j->kfn(j->kenv, item) : 1;
            j->keep[i] = (char)(k & 1);
            if (k & 1) j->vals[i] = j->vfn ? j->vfn(j->venv, item) : item;
        } else {
            pthread_mutex_lock(&j->mu);
            if (i < j->err_at) {
                __atomic_store_n(&j->err_at, i, __ATOMIC_SEQ_CST);
                j->err = last_error;
                j->err_payload = caught.payload;
                j->err_kind = error_kind;
                j->err_line = pl_line;
                j->err_file = pl_file;
            }
            pthread_mutex_unlock(&j->mu);
        }
        traps = NULL;
    }
    GC_FREE(cat_buf);
    GC_FREE(error_cell);
    cat_buf = NULL;
    error_cell = NULL;
    return NULL;
}

/* A pool job must not join map threads which can in turn wait on its pool. */
static _Thread_local int in_background;

List *pl_par_map(List *items, void *venv, SlotFn vfn, void *kenv, SlotFn kfn, const char *out_desc) {
    if (pl_debug_depth || in_background) {
        /* Keep nested work on this worker, in reference interpreter order. */
        List *out = pl_list_of(out_desc);
        int64_t count = items->len;
        for (int64_t i = 0; i < count; i++) {
            int64_t item = items->items[i];
            if (!kfn || (kfn(kenv, item) & 1))
                pl_list_add(out, vfn ? vfn(venv, item) : item);
        }
        return out;
    }
    Job *j = GC_MALLOC(sizeof *j);
    j->items = items;
    j->n = items->len;
    j->venv = venv, j->vfn = vfn, j->kenv = kenv, j->kfn = kfn;
    j->vals = GC_MALLOC((j->n ? j->n : 1) * sizeof(int64_t));
    j->keep = GC_MALLOC_ATOMIC(j->n ? j->n : 1);
    j->err_at = INT64_MAX;
    j->line = pl_line;
    j->file = pl_file;
    j->seed = rng_state ^ 0x9E3779B97F4A7C15ULL;
    pthread_mutex_init(&j->mu, NULL);
    long cores = CORES();
    int64_t nt = cores > 0 ? cores * 4 : 4;   /* waiting for the network is common: more threads than cores */
    if (nt > 64) nt = 64;
    if (nt > j->n) nt = j->n;
    pthread_t threads[64];
    int64_t started = 0;
    for (int64_t k = 0; k < nt; k++)
        if (pthread_create(&threads[started], NULL, par_worker, j) == 0) started++;
    if (j->n && !started) worker_inline(par_worker, j);      /* no threads to be had: do the work here */
    for (int64_t k = 0; k < started; k++) pthread_join(threads[k], NULL);
    pthread_mutex_destroy(&j->mu);
    if (j->err_at != INT64_MAX) {
        pl_line = j->err_line;
        pl_file = j->err_file;
        propagate(j->err_payload, j->err_kind, "%s", j->err);
    }
    List *out = pl_list_of(out_desc);
    for (int64_t i = 0; i < j->n; i++)
        if (j->keep[i]) pl_list_add(out, j->vals[i]);
    return out;
}

/* ── "E, in the background": bounded workers shared by the program ── */

#if defined(PLAIN_PRIVATE_PARALLEL_DEBUG) && (defined(PLAIN_PRIVATE_SCALAR_STEPS) || defined(PLAIN_PRIVATE_CHANNEL_STEPS) || defined(PLAIN_PRIVATE_TASK_DEADLINE))
#error "Parallel debugging and task runtime preview modes cannot be combined."
#endif

typedef int64_t (*JobFn)(void *env);
#if defined(PL_HTTP_PRIVATE) && defined(PLAIN_PRIVATE_PARALLEL_DEBUG)
#error "HTTP owner and parallel debugger require distinct runtime modes."
#endif
#ifdef PL_HTTP_PRIVATE
#include "http_preview.h"
#endif
#if defined(PLAIN_PRIVATE_CHANNEL_STEPS) && !defined(PLAIN_PRIVATE_SCALAR_STEPS)
#error "Channel steps require the scalar-step scheduler."
#endif

#ifdef PLAIN_PRIVATE_SCALAR_STEPS
enum StepOutcome { READY, SUSPENDED
#ifdef PLAIN_PRIVATE_CHANNEL_STEPS
    , CHANNEL_SUSPENDED
#endif
};
#endif
enum NestedCancelPolicy {
    NESTED_CANCEL_LEGACY,
    NESTED_CANCEL_PARENT_ONLY,
    NESTED_CANCEL_PROPAGATE
};

#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
int pl_dbg_create(const char *, int);
void pl_dbg_run(int), pl_dbg_complete(int), pl_dbg_cancel(int), pl_dbg_wait(int, int);
static unsigned debug_pool_running; /* protected by pool_mu */
#endif
typedef struct BgJob {
#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
    int debug_id;
#endif
#ifdef PLAIN_PRIVATE_SCALAR_STEPS
    enum StepOutcome outcome;
    struct BgJob *owner, *pending_resume;
    enum NestedCancelPolicy nested_cancel_policy;
    int nested_cancel_requested;
    int is_nested_timer;
#endif
#ifdef PLAIN_PRIVATE_TASK_DEADLINE
    struct timespec deadline;
    int64_t budget_first, budget_second;
    int budget_phase, budget_error;
#endif
    JobFn fn, before_wait;
    int64_t wait_ms;
    struct timespec wake_at;
    void *env;
    struct BgJob *next, *prev;
    int queued, cancelled;
    int done, failed;
#ifdef PL_HTTP_PRIVATE
    const HttpFailure *http_failure;
#endif
    int64_t value;
    char *err;
    int64_t *err_payload;
    const char *err_kind, *err_file, *file;
    int err_line, line;
    unsigned long long seed;
    char traceparent[56];
} BgJob;

/* A scanned static queue roots pending jobs. Once dequeued the worker's stack
 * keeps a job alive. Finished jobs need only their callers' handles, even when
 * several callers wait on the same job. No per-handle pthread resources. */
static pthread_mutex_t pool_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t default_work = PTHREAD_COND_INITIALIZER;
static pthread_cond_t *pool_work = &default_work;
#if defined(__linux__) && !defined(__wasi__) && !defined(_WIN32) && defined(CLOCK_MONOTONIC) && defined(_POSIX_CLOCK_SELECTION) && _POSIX_CLOCK_SELECTION >= 0
#define PL_TIMER_CLOCK 1
static pthread_cond_t timer_work, timer_done;
/* Under pool_mu: count includes workers evaluating the pre-wait argument.
 * One-shot only: the scanned list owns each parked job until publication.
 * No detached expiry events or saved worker stacks. */
enum { TIMER_LIMIT = 1024 };
static unsigned timer_count;
static BgJob *timers;
#else
#define PL_TIMER_CLOCK 0
#endif
static pthread_cond_t default_done = PTHREAD_COND_INITIALIZER;
static pthread_cond_t *pool_done = &default_done;
static pthread_once_t pool_once = PTHREAD_ONCE_INIT;
static BgJob *pool_head, *pool_tail;
static int pool_size, pool_stopping;
static unsigned long long queue_limit, queue_waiting, queue_rejected;

void pl_job_queue_metrics(Buf *out) {
    /* Take one snapshot; do not walk the queue or format under pool_mu. */
    pthread_mutex_lock(&pool_mu);
    unsigned long long waiting = queue_waiting, rejected = queue_rejected;
    pthread_mutex_unlock(&pool_mu);
    char text[256];
    snprintf(text, sizeof text,
             "# TYPE plain_background_queue_length gauge\nplain_background_queue_length %llu\n"
             "# TYPE plain_background_rejections_total counter\nplain_background_rejections_total %llu\n",
             waiting, rejected);
    buf_puts(out, text);
}

static void run_job(BgJob *j) {
    PlTrace trace = {0};
    if (j->traceparent[0]) pl_trace_begin(&trace, PL_TRACE_JOB, j->traceparent);
    /* Debug mode runs jobs in the caller's error cell. Expose failures only at wait. */
    Caught saved_error = caught;
    const char *saved_kind = error_kind;
    int line = pl_line;
    const char *file = pl_file;
    Trap t;
    t.prev = traps;
    t.debug_depth = pl_debug_depth ? pl_debug_depth() : 0;
    traps = &t;
    if (setjmp(t.jb) == 0) {
#ifdef PLAIN_PRIVATE_SCALAR_STEPS
        j->outcome = READY;
        int stop = 0;
        if (j->nested_cancel_policy != NESTED_CANCEL_LEGACY) {
            pthread_mutex_lock(&pool_mu);
            if ((stop = j->nested_cancel_requested)) {
                j->nested_cancel_requested = 0;
                j->cancelled = 1;
            }
            pthread_mutex_unlock(&pool_mu);
        }
        int64_t v = stop ? 0 : j->fn(j->env);
        if (j->outcome == READY) j->value = v;
#else
        j->value = j->fn(j->env);
#endif
    } else {
        j->failed = 1;
        j->err = last_error;
        j->err_payload = caught.payload;
        j->err_kind = error_kind;
        j->err_line = pl_line;
        j->err_file = pl_file;
    }
    caught = saved_error;
    error_kind = saved_kind;
    traps = t.prev;
    pl_line = line;
    pl_file = file;
    pl_trace_end(&trace, j->failed);
}

static void *job_worker(void *arg) {
    BgJob *j = arg;
    cat_buf = GC_MALLOC_UNCOLLECTABLE(sizeof(Buf));
    error_cell = GC_MALLOC_UNCOLLECTABLE(sizeof *error_cell);
    *error_cell = (Caught){.message = ""};
    rng_state = j->seed ^ (unsigned long long)(uintptr_t)cat_buf;
    pl_line = j->line;
    pl_file = j->file;
    in_background++;
    run_job(j);
    in_background--;
    GC_FREE(cat_buf);
    GC_FREE(error_cell);
    cat_buf = NULL;
    error_cell = NULL;
    return NULL;
}

/* Only under pool_mu: dequeue and cancellation compete for the same transition. */
static void pool_unlink(BgJob *j) {
    if (j->prev) j->prev->next = j->next;
    else pool_head = j->next;
    if (j->next) j->next->prev = j->prev;
    else pool_tail = j->prev;
    j->next = j->prev = NULL;
    j->queued = 0;
    queue_waiting--;
}

#ifdef PLAIN_PRIVATE_SCALAR_STEPS
#include <assert.h>
#include "scalar_step.h"
static _Thread_local BgJob *scalar_current;
#ifdef PLAIN_PRIVATE_CHANNEL_STEPS
#include "channel_step.h"
#endif
#endif

#ifdef PL_HTTP_PRIVATE
typedef struct { BgJob *active; int abandon; } HttpPoolSlot;
static HttpPoolSlot slots[PL_HTTP_SLOTS];
static void abandon_locked(HttpPoolSlot *s){
 if(s->active)s->abandon=1;
}
#endif

/* pool_mu is held. After pool_stop detaches the queue, retained handles
 * can still carry queued links; those jobs are no longer members. */
static int pool_withdraw_pending(BgJob *j) {
    if (pool_stopping || !j->queued) return 0;
    pool_unlink(j);
    return 1;
}

#if PL_TIMER_CLOCK
#ifdef PLAIN_PRIVATE_TASK_DEADLINE
static int budget_expire_queued(BgJob *j);
#endif
static void resume_due(void);

static int timer_unlink_locked(BgJob *j) {
    BgJob **slot = &timers;
    while (*slot && *slot != j) slot = &(*slot)->next;
    if (!*slot) return 0;
    *slot = j->next;
    j->next = NULL;
    timer_count--;
    /* Recalculate the earliest deadline if the head was removed. */
    if (slot == &timers) pthread_cond_broadcast(pool_work);
    return 1;
}

/* A reserved timer slot may still be evaluating its argument. Only
 * the parked list confers ownership to a canceller, under pool_mu. */
static int timer_withdraw_pending(BgJob *j) {
    if (pool_stopping || j->done || !timers) return 0;
#ifdef PLAIN_PRIVATE_TASK_DEADLINE
    if (!j->before_wait && j->budget_phase < 2) return 0;
#else
    if (!j->before_wait) return 0;
#endif
    /* An already elapsed wait succeeds, even if no worker published it yet. */
    resume_due();
    if (j->done) return 0;
    return timer_unlink_locked(j);
}
#endif

#if defined(PLAIN_PRIVATE_SCALAR_STEPS) && PL_TIMER_CLOCK
/* Under pool_mu. Expire due children before attempting parked withdrawal. */
static int nested_cancel_parked_parent(BgJob *parent) {
    if (!parent->nested_cancel_policy || parent->done || parent->queued || pool_stopping)
        return 0;
    resume_due();
    if (parent->queued || parent->done) return 0;
    BgJob *tracked = step_pending;
    while (tracked && tracked != parent) tracked = tracked->pending_resume;
    if (!tracked) return 0;
    BgJob *child = ((ScalarFrame *)parent->env)->child;
    if (!child->is_nested_timer || child->owner != parent || child->done) return 0;
    if (parent->nested_cancel_policy == NESTED_CANCEL_PROPAGATE) {
        if (!timer_unlink_locked(child)) return 0;
        child->owner = NULL;
        child->env = NULL;
        child->cancelled = child->done = 1;
    }
    scalar_cancel(parent);
    pthread_cond_broadcast(pool_done);
    return 1;
}
#endif

void pl_job_cancel(void *job, const char *what) {
    BgJob *j = job;
    if (!j) pl_fail_kind("function", "\"%s\" holds no background work yet.", what);
    pthread_mutex_lock(&pool_mu);
#ifdef PL_HTTP_PRIVATE
    for (int i=0;i<PL_HTTP_SLOTS;i++) {
        if (slots[i].active==j) {
            abandon_locked(&slots[i]);
            pthread_mutex_unlock(&pool_mu);
            return;
        }
    }
#endif
#if defined(PLAIN_PRIVATE_SCALAR_STEPS) && PL_TIMER_CLOCK
    if (nested_cancel_parked_parent(j)) {
        pthread_mutex_unlock(&pool_mu);
        return;
    }
#endif
#ifdef PLAIN_PRIVATE_SCALAR_STEPS
    if ((j->nested_cancel_policy == NESTED_CANCEL_LEGACY && j->fn == scalar_resume)
#ifdef PLAIN_PRIVATE_CHANNEL_STEPS
        || j->fn == channel_resume
#endif
    ) {
        pthread_mutex_unlock(&pool_mu);
        return;
    }
#endif
#ifdef PLAIN_PRIVATE_TASK_DEADLINE
    if (budget_expire_queued(j)) {
        pthread_mutex_unlock(&pool_mu);
        return;
    }
#endif
    int withdrawn = pool_withdraw_pending(j);
#if PL_TIMER_CLOCK
    if (!withdrawn) withdrawn = timer_withdraw_pending(j);
#endif
    if (withdrawn) {
#ifdef PLAIN_PRIVATE_SCALAR_STEPS
        if (j->fn == scalar_resume) scalar_untrack(j);
#endif
        j->env = NULL;
#ifdef PLAIN_PRIVATE_TASK_DEADLINE
        j->budget_phase=0;
#endif
        j->cancelled = j->done = 1;
#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
        pl_dbg_cancel(j->debug_id);
#endif
        pthread_cond_broadcast(pool_done);
    }
#ifdef PLAIN_PRIVATE_SCALAR_STEPS
    else if (j->nested_cancel_policy != NESTED_CANCEL_LEGACY && !j->done && !j->cancelled && !pool_stopping) {
        j->nested_cancel_requested = 1;
    }
#endif
    pthread_mutex_unlock(&pool_mu);
}


#if PL_TIMER_CLOCK
static int earlier(struct timespec a, struct timespec b) {
    return a.tv_sec < b.tv_sec || (a.tv_sec == b.tv_sec && a.tv_nsec < b.tv_nsec);
}

static int monotonic_now(struct timespec *now) {
#ifdef CLOCK_MONOTONIC
    return clock_gettime(CLOCK_MONOTONIC, now) == 0;
#else
    return 0;
#endif
}

#ifdef PLAIN_PRIVATE_TASK_DEADLINE
enum BudgetPhase { BUDGET_NONE, BUDGET_QUEUED, BUDGET_FIRST, BUDGET_SECOND };
enum BudgetError { BUDGET_OK, BUDGET_TIMEOUT, BUDGET_CLOCK, BUDGET_FULL };
static int budget_now(struct timespec *out) { return monotonic_now(out); }

static int budget_add(struct timespec start, int64_t ms, struct timespec *out) {
    if (ms <= 0 || ms > 60000 || start.tv_nsec < 0 || start.tv_nsec >= 1000000000) return 0;
    long ns = start.tv_nsec + (long)(ms % 1000) * 1000000;
    time_t add = (time_t)(ms / 1000 + ns / 1000000000);
    if (__builtin_add_overflow(start.tv_sec, add, &out->tv_sec)) return 0;
    out->tv_nsec = ns % 1000000000;
    return 1;
}

/* All phase, queue and terminal changes share pool_mu. Never invoke user code. */
static void budget_finish(BgJob *j, enum BudgetError error) {
    j->budget_phase = BUDGET_NONE;
    j->budget_error = error;
    j->env = NULL;
    j->done = 1;
    pthread_cond_broadcast(pool_done);
}

static void budget_insert(BgJob *j) {
    BgJob **slot=&timers;
    while (*slot && !earlier(j->wake_at, (*slot)->wake_at)) slot=&(*slot)->next;
    j->next=*slot;
    *slot=j;
    timer_count++;
    if (slot==&timers) {
        pthread_cond_broadcast(pool_done);
        pthread_cond_broadcast(pool_work);
    }
}

static void budget_schedule(BgJob *j, struct timespec now, int phase) {
    struct timespec operation_end;
    if (!earlier(now,j->deadline)) { budget_finish(j,BUDGET_TIMEOUT); return; }
    if (!budget_add(now,phase==BUDGET_FIRST ? j->budget_first : j->budget_second,&operation_end)) {
        budget_finish(j,BUDGET_CLOCK);
        return;
    }
    j->budget_phase=phase;
    j->wake_at=earlier(operation_end,j->deadline) ? operation_end : j->deadline;
    budget_insert(j);
}

static int budget_expire_queued(BgJob *j) {
    if (j->budget_phase!=BUDGET_QUEUED || !j->queued) return 0;
    struct timespec now;
    int ok=budget_now(&now);
    if (ok && earlier(now,j->deadline)) return 0;
    pool_unlink(j);
    budget_finish(j,ok ? BUDGET_TIMEOUT : BUDGET_CLOCK);
    return 1;
}
#endif

/* Publish a previously evaluated integer while holding pool_mu.
 * No user code runs here. */
static void resume_due(void) {
    struct timespec now;
#ifdef PLAIN_PRIVATE_TASK_DEADLINE
    if (!timers || !budget_now(&now) || earlier(now, timers->wake_at)) return;
#else
    if (!timers || !monotonic_now(&now) || earlier(now, timers->wake_at)) return;
#endif
    do {
        BgJob *j = timers;
        timers = j->next;
        j->next = NULL;
        timer_count--;
#ifdef PLAIN_PRIVATE_TASK_DEADLINE
        if (j->budget_phase==BUDGET_FIRST) {
            budget_schedule(j,now,BUDGET_SECOND);
            continue;
        }
        if (j->budget_phase==BUDGET_SECOND) {
            budget_finish(j,earlier(j->wake_at,j->deadline) ? BUDGET_OK : BUDGET_TIMEOUT);
            continue;
        }
#endif
        j->done = 1;
#ifdef PLAIN_PRIVATE_SCALAR_STEPS
        if (j->owner) scalar_child_terminal(j);
#endif
    } while (timers && !earlier(now, timers->wake_at));
    pthread_cond_broadcast(pool_done);
}

#endif

#if defined(PLAIN_PRIVATE_SCALAR_STEPS) && PL_TIMER_CLOCK
/* Worker has unwound, but no parent frame ownership or ready continuation
 * has been published. Only this worker may interpret its provisional frame. */
static int nested_cancel_unpublished(BgJob *parent) {
    if (!parent->nested_cancel_requested || !parent->nested_cancel_policy || pool_stopping)
        return 0;
    ScalarFrame *frame = parent->env;
    BgJob *child = frame->child;
    if (!child->is_nested_timer || child->owner) return 0;
    resume_due();
    if (parent->nested_cancel_policy == NESTED_CANCEL_PROPAGATE && !child->done) {
        if (!timer_unlink_locked(child)) return 0;
        child->env = NULL;
        child->cancelled = child->done = 1;
    }
    parent->env = NULL;
    parent->nested_cancel_requested = 0;
    parent->cancelled = parent->done = 1;
    return 1;
}
#endif

static void *pool_worker(void *unused) {
    (void)unused;
    for (;;) {
        pthread_mutex_lock(&pool_mu);
#if PL_TIMER_CLOCK
        while (!pool_stopping) {
            resume_due();
            if (pool_head) break;
            if (timers) {
                /* Another worker may remove and collect the job while asleep. */
                struct timespec deadline = timers->wake_at;
                pthread_cond_timedwait(pool_work, &pool_mu, &deadline);
            } else pthread_cond_wait(pool_work, &pool_mu);
        }
#else
        while (!pool_head && !pool_stopping) pthread_cond_wait(pool_work, &pool_mu);
#endif
        if (pool_stopping) {
            pthread_mutex_unlock(&pool_mu);
            return NULL;
        }
        BgJob *j = pool_head;
        pool_unlink(j);
#ifdef PLAIN_PRIVATE_TASK_DEADLINE
        if (j->budget_phase==BUDGET_QUEUED) {
            struct timespec now;
            if (!budget_now(&now)) budget_finish(j,BUDGET_CLOCK);
            else if (!earlier(now,j->deadline)) budget_finish(j,BUDGET_TIMEOUT);
            else if (timer_count==TIMER_LIMIT || pool_work!=&timer_work) budget_finish(j,BUDGET_FULL);
            else budget_schedule(j,now,BUDGET_FIRST);
            pthread_mutex_unlock(&pool_mu);
            continue;
        }
#endif
#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
        debug_pool_running++;
#endif
#ifdef PLAIN_PRIVATE_SCALAR_STEPS
        if (j->fn == scalar_resume) scalar_untrack(j);
#ifdef PLAIN_PRIVATE_CHANNEL_STEPS
        if (j->fn == channel_resume) channel_untrack(j->env);
#endif
#endif
#if PL_TIMER_CLOCK
        int park = j->before_wait && pool_work == &timer_work && timer_count < TIMER_LIMIT;
        if (park) {
            timer_count++;
            j->fn = j->before_wait;
        }
#endif
        pthread_mutex_unlock(&pool_mu);

        /* Fresh error slots, trap chain and formatting state for every job. */
#ifdef PLAIN_PRIVATE_SCALAR_STEPS
        scalar_current = j;
#endif
#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
        pl_dbg_run(j->debug_id);
#endif
        worker_inline(job_worker, j);
#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
        pl_dbg_complete(j->failed);
#endif
#ifdef PLAIN_PRIVATE_SCALAR_STEPS
        scalar_current = NULL;
#ifdef PLAIN_PRIVATE_CHANNEL_STEPS
        if (j->outcome == CHANNEL_SUSPENDED) {
            pthread_mutex_lock(&pool_mu);
            channel_publish(j);
            pthread_cond_broadcast(pool_done);
            pthread_mutex_unlock(&pool_mu);
            continue;
        }
#endif
        if (j->outcome == SUSPENDED) {
            pthread_mutex_lock(&pool_mu);
#if PL_TIMER_CLOCK
            if (!nested_cancel_unpublished(j))
#endif
                scalar_publish(j);
            pthread_cond_broadcast(pool_done);
            pthread_mutex_unlock(&pool_mu);
            continue;
        }
#endif
#if PL_TIMER_CLOCK
        j->env = NULL;
        int ready = 0;
        if (park && !j->failed) {
            fflush(stdout);
            ready = monotonic_now(&j->wake_at);
            if (!ready) pl_wait((double)j->wait_ms);  /* never repeat argument evaluation */
        }

        pthread_mutex_lock(&pool_mu);
        if (ready && !pool_stopping) {
            j->wake_at.tv_nsec += (long)(j->wait_ms % 1000) * 1000000;
            j->wake_at.tv_sec += j->wait_ms / 1000 + j->wake_at.tv_nsec / 1000000000;
            j->wake_at.tv_nsec %= 1000000000;
            BgJob **slot = &timers;
            while (*slot && !earlier(j->wake_at, (*slot)->wake_at)) slot = &(*slot)->next;
            j->next = *slot;
            *slot = j;
            /* Wake joiners even if the inserting worker takes another job. */
            if (slot == &timers) pthread_cond_broadcast(pool_done);
            pthread_mutex_unlock(&pool_mu);
            continue;
        }
        if (park) timer_count--;
#else
        pthread_mutex_lock(&pool_mu);
        j->env = NULL;
#endif
#ifdef PLAIN_PRIVATE_SCALAR_STEPS
        j->nested_cancel_requested = 0;
#endif
#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
        debug_pool_running--;
#endif
        j->done = 1;
#ifdef PLAIN_PRIVATE_SCALAR_STEPS
        if (j->owner) scalar_child_terminal(j);
#endif
        pthread_cond_broadcast(pool_done);
        pthread_mutex_unlock(&pool_mu);
    }
}

/* Process exit is not an implicit wait on ignored work: an outstanding read
 * could block forever. Wake idle detached workers, leaving synchronization
 * storage valid for any running worker until process teardown. */
static void pool_stop(void) {
    pthread_mutex_lock(&pool_mu);
    pool_stopping = 1;
#ifdef PL_HTTP_PRIVATE
    for(int i=0;i<PL_HTTP_SLOTS;i++)abandon_locked(&slots[i]);
#endif
#ifdef PLAIN_PRIVATE_SCALAR_STEPS
    scalar_stop();
#ifdef PLAIN_PRIVATE_CHANNEL_STEPS
    channel_stop();
#endif
    pthread_cond_broadcast(pool_done);
#endif
#if PL_TIMER_CLOCK
    while (timers) {
        BgJob *j = timers;
        timers = j->next;
        j->next = NULL;
        timer_count--;
#ifdef PLAIN_PRIVATE_TASK_DEADLINE
        if (j->budget_phase>=BUDGET_FIRST) {
            j->cancelled=1;
            budget_finish(j,BUDGET_OK);
        }
#endif
#ifdef PLAIN_PRIVATE_SCALAR_STEPS
        if (j->is_nested_timer) {
            assert(!j->owner);
            j->cancelled = j->done = 1;
        }
#endif
    }
#endif
#ifdef PLAIN_PRIVATE_TASK_DEADLINE
    for (BgJob *j=pool_head,*next; j; j=next) {
        next=j->next;
        if (j->budget_phase!=BUDGET_QUEUED) continue;
        pool_unlink(j);
        j->cancelled=1;
        budget_finish(j,BUDGET_OK);
    }
#endif
    pool_head = pool_tail = NULL;
    queue_waiting = 0;
    pthread_cond_broadcast(pool_work);
    pthread_mutex_unlock(&pool_mu);
}

static void pool_start(void) {
#if PL_TIMER_CLOCK
    pthread_condattr_t attr;
    if (!pthread_condattr_init(&attr)) {
        if (!pthread_condattr_setclock(&attr, CLOCK_MONOTONIC) &&
            !pthread_cond_init(&timer_work, &attr)) {
            if (!pthread_cond_init(&timer_done, &attr)) {
                pool_work = &timer_work;
                pool_done = &timer_done;
            } else pthread_cond_destroy(&timer_work);
        }
        pthread_condattr_destroy(&attr);
    }
#endif
    const char *queue = getenv("PLAIN_QUEUE_LIMIT");
    if (queue && *queue && !queue[strspn(queue, "0123456789")]) {
        unsigned long long n = strtoull(queue, NULL, 10);
        if (n <= INT32_MAX) queue_limit = n;  /* zero: unlimited, as before */
    }
    const char *setting = getenv("PLAIN_WORKERS");
    char *end;
    long limit = setting ? strtol(setting, &end, 10) : 4;
    if (limit < 1 || limit > 64 || (setting && *end)) limit = 4;
    for (long i = 0; i < limit; i++) {
        pthread_t worker;
        if (pthread_create(&worker, NULL, pool_worker, NULL) != 0) break;
        pthread_detach(worker);
        pool_size++;
    }
    if (pool_size) atexit(pool_stop);
}

/* Optional specialization for "wait literal milliseconds; return argument".
 * fn remains the full blocking implementation, including inline/debug paths. */
static void *nested_admit(JobFn fn, void *env, JobFn before_wait, int64_t ms, enum NestedCancelPolicy policy) {
    (void)policy;
    BgJob *j = GC_MALLOC(sizeof *j);
    j->fn = fn;
#ifdef PLAIN_PRIVATE_SCALAR_STEPS
    j->nested_cancel_policy = policy;
#endif
    if (ms > 0 && ms <= INT32_MAX) {
        j->before_wait = before_wait;
        j->wait_ms = ms;
    }
    j->env = env;
    j->line = pl_line;
    j->file = pl_file;
    j->seed = rng_state ^ 0xD1B54A32D192ED03ULL;
    const char *trace = pl_trace_context();
    if (*trace) memcpy(j->traceparent, trace, sizeof j->traceparent);
#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
    if (pl_debug_depth) j->before_wait=NULL;
    if (pl_debug_depth || !in_background) {
#else
    if (!pl_debug_depth && !in_background) {
#endif
        pthread_once(&pool_once, pool_start);
        pthread_mutex_lock(&pool_mu);
#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
        if (pool_size && !pool_stopping &&
            (!in_background || debug_pool_running + queue_waiting < (unsigned)pool_size)) {
#else
        if (pool_size && !pool_stopping) {
#endif
            if (queue_limit && queue_waiting >= queue_limit) {
#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
                if (in_background) {
                    pthread_mutex_unlock(&pool_mu);
                    goto inline_job;
                }
#endif
                queue_rejected++;
                pthread_mutex_unlock(&pool_mu);
                /* A caught failure may immediately try another submission. */
                pl_fail_kind("overload", "The background queue is full.");
            }
#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
            j->debug_id=pl_dbg_create(j->file,j->line);
#endif
            queue_waiting++;
            j->queued = 1;
            j->prev = pool_tail;
            if (pool_tail) pool_tail->next = j;
            else pool_head = j;
            pool_tail = j;
            pthread_cond_signal(pool_work);
            pthread_mutex_unlock(&pool_mu);
            return j;
        }
        pthread_mutex_unlock(&pool_mu);
    }
    /* A parent must not occupy the last worker waiting for a queued child.
     * Also covers platforms without threads and failed thread creation. */
#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
inline_job:
#endif
    if (pl_debug_depth) run_job(j);
    else worker_inline(job_worker, j);
    j->env = NULL;
    j->done = 1;  /* not shared until this function returns */
    return j;
}

#ifdef PLAIN_PRIVATE_TASK_DEADLINE
/* The compiler admits only two sequential literal waits returning the capture. */
void *pl_job_start_budget(int64_t value, int64_t first, int64_t second, int64_t ms) {
    struct timespec now, deadline;
    if (pl_debug_depth || in_background || first<=0 || first>60000 || second<=0 || second>60000)
        pl_fail_kind("function","Unsupported deadline task.");
    if (!budget_now(&now) || !budget_add(now,ms,&deadline))
        pl_fail_kind("clock","The task deadline clock is unavailable.");
    BgJob *j=GC_MALLOC(sizeof *j);
    j->deadline=deadline;
    j->value=value;
    j->budget_phase=BUDGET_QUEUED;
    j->budget_first=first;
    j->budget_second=second;
    pthread_once(&pool_once,pool_start);
    pthread_mutex_lock(&pool_mu);
    if (!pool_size || pool_stopping || pool_work!=&timer_work || (queue_limit && queue_waiting>=queue_limit)) {
        pthread_mutex_unlock(&pool_mu);
        pl_fail_kind("overload","The deadline task could not be admitted.");
    }
    queue_waiting++;
    j->queued=1;
    j->prev=pool_tail;
    if (pool_tail) pool_tail->next=j;
    else pool_head=j;
    pool_tail=j;
    pthread_cond_broadcast(pool_work);
    pthread_mutex_unlock(&pool_mu);
    return j;
}
#endif

void *pl_job_start_timer(JobFn fn, void *env, JobFn before_wait, int64_t ms) {
    return nested_admit(fn, env, before_wait, ms, NESTED_CANCEL_LEGACY);
}
#ifdef PLAIN_PRIVATE_SCALAR_STEPS
void *pl_nested_timer_parent_only(JobFn fn, void *env) { return nested_admit(fn, env, NULL, 0, NESTED_CANCEL_PARENT_ONLY); }
void *pl_nested_timer_propagate(JobFn fn, void *env) { return nested_admit(fn, env, NULL, 0, NESTED_CANCEL_PROPAGATE); }
#endif

void *pl_job_start(JobFn fn, void *env) {
    return pl_job_start_timer(fn, env, NULL, 0);
}

#ifdef PLAIN_PRIVATE_SCALAR_STEPS
typedef int64_t (*ScalarLeaf)(int64_t);
typedef struct { ScalarLeaf leaf; int64_t arg; } ScalarCall;
static int64_t scalar_leaf(void *p) {
    ScalarCall *call = p;
    return call->leaf(call->arg);
}
/* Only the compiler-generated tail worker calls this symbol. */
int64_t pl_scalar_tail(ScalarLeaf leaf, ScalarFinish finish, int64_t live,
                       int32_t start_line, int32_t resume_line) {
    pl_line = start_line;
    if (scalar_current && in_background == 1 && !pl_debug_depth) {
        ScalarCall *call = GC_MALLOC(sizeof *call);
        *call = (ScalarCall){leaf, live};
        BgJob *child = GC_MALLOC(sizeof *child);
        child->fn = scalar_leaf;
        child->env = call;
        child->line = start_line;
        child->file = pl_file;
        child->seed = rng_state ^ 0xD1B54A32D192ED03ULL;
        ScalarFrame *frame = GC_MALLOC(sizeof *frame);
        *frame = (ScalarFrame){child, "scalar child", live, finish};
        pthread_mutex_lock(&pool_mu);
        if (!pool_stopping && (!queue_limit || queue_waiting < queue_limit)) {
            scalar_append(child);
            pthread_mutex_unlock(&pool_mu);
            scalar_current->env = frame;
            scalar_current->line = resume_line;
            scalar_current->outcome = SUSPENDED;
            return 0;
        }
        pthread_mutex_unlock(&pool_mu);
    }
    int64_t value = leaf(live);
    pl_line = resume_line;
    return finish(value, live);
}
/* Existing literal timer lowering guarantees wait(ms); return live, with
 * no intervening effects. Keep the ordinary leaf for the stock fallback. */
int64_t pl_scalar_timer_tail(ScalarLeaf leaf, ScalarFinish finish, int64_t live,
                            int32_t start_line, int32_t resume_line, int64_t ms) {
    pl_line = start_line;
#if PL_TIMER_CLOCK
    if (scalar_current && in_background == 1 && !pl_debug_depth && ms > 0 && ms <= 60000) {
        BgJob *child = GC_MALLOC(sizeof *child);
        child->value = live;
        ScalarFrame *frame = GC_MALLOC(sizeof *frame);
        *frame = (ScalarFrame){child, "nested timer child", live, finish};
        pthread_mutex_lock(&pool_mu);
        if (!pool_stopping && pool_work == &timer_work && timer_count < TIMER_LIMIT
                && monotonic_now(&child->wake_at)) {
            child->wake_at.tv_nsec += (ms % 1000) * 1000000;
            child->wake_at.tv_sec += ms / 1000 + child->wake_at.tv_nsec / 1000000000;
            child->wake_at.tv_nsec %= 1000000000;
            child->is_nested_timer = 1;
            BgJob **slot = &timers;
            while (*slot && !earlier(child->wake_at, (*slot)->wake_at)) slot = &(*slot)->next;
            child->next = *slot;
            *slot = child;
            timer_count++;
            if (slot == &timers) {
                pthread_cond_broadcast(pool_done);
                pthread_cond_broadcast(pool_work);
            }
            pthread_mutex_unlock(&pool_mu);
            scalar_current->env = frame;
            scalar_current->line = resume_line;
            scalar_current->outcome = SUSPENDED;
            return 0;
        }
        pthread_mutex_unlock(&pool_mu);
    }
#endif
    int64_t value = leaf(live);
    pl_line = resume_line;
    return finish(value, live);
}

#endif

static int64_t *copy_record(int64_t *payload);

#ifdef PL_HTTP_PRIVATE
int pl_http_pool_ready(void) {
    pthread_once(&pool_once, pool_start);
    pthread_mutex_lock(&pool_mu);
    int ready = pool_size && !pool_stopping && !queue_limit;
    pthread_mutex_unlock(&pool_mu);
    return ready;
}

void *pl_http_pool_reserve(unsigned i) {
    if (i >= PL_HTTP_SLOTS) return NULL;
    BgJob *j = pl_alloc(sizeof *j);
    *j = (BgJob){0};
    pthread_mutex_lock(&pool_mu);
    HttpPoolSlot *s = &slots[i];
    if (!pool_size || pool_stopping || queue_limit || s->active) j = NULL;
    else {
        s->active = j;
        s->abandon = 0;
    }
    pthread_mutex_unlock(&pool_mu);
    return j;
}

int pl_http_pool_abandoned(unsigned i, const void *job) {
    if (i >= PL_HTTP_SLOTS) return 1;
    pthread_mutex_lock(&pool_mu);
    int stop = pool_stopping || slots[i].active != job || slots[i].abandon;
    pthread_mutex_unlock(&pool_mu);
    return stop;
}

int pl_http_pool_publish(unsigned i, void *job, char *body, const HttpFailure *failure) {
    if (i >= PL_HTTP_SLOTS || !job || (body && failure)) return 0;
    BgJob *j = job;
    pthread_mutex_lock(&pool_mu);
    HttpPoolSlot *s = &slots[i];
    if (s->active != j) {
        pthread_mutex_unlock(&pool_mu);
        return 0;
    }
    if (s->abandon || pool_stopping || (!body && !failure)) j->cancelled = 1;
    else if (failure) j->http_failure = failure;
    else j->value = (int64_t)(intptr_t)body;
    j->done = 1;
    s->active = NULL;
    pthread_cond_broadcast(pool_done);
    pthread_mutex_unlock(&pool_mu);
    return 1;
}
#endif

int64_t pl_job_wait(void *job, const char *what) {
    BgJob *j = job;
    if (!j) pl_fail_kind("function", "\"%s\" holds no background work yet.", what);
    pthread_mutex_lock(&pool_mu);

#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
    int tracked=!j->done && j->debug_id;
    if (tracked) pl_dbg_wait(j->debug_id,1);
#endif
    while (!j->done) {
#ifdef PLAIN_PRIVATE_TASK_DEADLINE
        if (budget_expire_queued(j)) break;
        if (j->budget_phase!=BUDGET_NONE) {
            struct timespec now;
            if (j->budget_phase>=BUDGET_FIRST && !budget_now(&now)) {
                if (timer_unlink_locked(j)) budget_finish(j,BUDGET_CLOCK);
                if (j->done) break;
            }
            resume_due();
            if (j->done) break;
            struct timespec next=j->deadline;
            if (timers && earlier(timers->wake_at,next)) next=timers->wake_at;
            pthread_cond_timedwait(pool_done,&pool_mu,&next);
            continue;
        }
#endif

#if PL_TIMER_CLOCK
        /* A worker may be joining a parked job, or all workers may be
         * blocked in other jobs. Any waiter can publish prepared values
         * under the same lock without callbacks or recursion. */
        if (timers) {
            resume_due();
            if (j->done) break;
            if (timers) {
                struct timespec deadline = timers->wake_at;
                pthread_cond_timedwait(pool_done, &pool_mu, &deadline);
                continue;
            }
        }
#endif
        pthread_cond_wait(pool_done, &pool_mu);
    }
    pthread_mutex_unlock(&pool_mu);
#ifdef PLAIN_PRIVATE_TASK_DEADLINE
    if (j->budget_error==BUDGET_TIMEOUT) pl_fail_kind("timeout","The background deadline expired.");
    if (j->budget_error==BUDGET_CLOCK) pl_fail_kind("clock","The task deadline clock is unavailable.");
    if (j->budget_error==BUDGET_FULL) pl_fail_kind("overload","The deadline timer capacity is full.");
#endif
#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
    if (tracked) pl_dbg_wait(j->debug_id,0);
#endif
    if (j->cancelled) pl_fail_kind("cancelled", "The background work was cancelled.");
#ifdef PL_HTTP_PRIVATE
    if (j->http_failure) {
        const HttpFailure *f=j->http_failure;
        pl_line=f->line;pl_file=f->file;
        if(f->kind==HTTP_PREPARE)pl_fail_kind("network","I couldn't prepare the request to %s.",f->url);
        if(f->kind==HTTP_TRANSPORT)pl_fail_kind("network","I couldn't reach %s.",f->url);
        pl_fail_kind("network","The request to %s failed with status %ld.",f->url,f->status);
    }
#endif
    if (j->failed) {
        pl_line = j->err_line;
        pl_file = j->err_file;
        /* A job can be waited on repeatedly. Never expose its stored record. */
        propagate(copy_record(j->err_payload), j->err_kind, "%s", j->err);
    }
    return j->value;
}

/* A copy of a value that shares nothing that can change: lists, tables, things and texts are copied all
 * the way down (a thing met again is the same copy again, so rings of things stay rings). */
typedef struct {
    int64_t *from, *to;
    int64_t n, cap;
    int containers;  /* explicit copies preserve shared containers; background capture is unchanged */
} Seen;

static void remember_copy(Seen *seen, int64_t v, void *c) {
    if (seen->n == seen->cap) {
        seen->cap = seen->cap ? seen->cap * 2 : 16;
        int64_t *f = GC_MALLOC(seen->cap * sizeof(int64_t)), *t = GC_MALLOC(seen->cap * sizeof(int64_t));
        if (seen->n) memcpy(f, seen->from, seen->n * sizeof(int64_t)), memcpy(t, seen->to, seen->n * sizeof(int64_t));
        seen->from = f, seen->to = t;
    }
    seen->from[seen->n] = v;
    seen->to[seen->n++] = (int64_t)(intptr_t)c;
}

static int64_t deep(int64_t v, const char *d, Seen *seen) {
    if (seen->containers && v && (*d == 'L' || *d == 'M'))
        for (int64_t i = 0; i < seen->n; i++)
            if (seen->from[i] == v) return seen->to[i];
    switch (*d) {
    case '?': return !v || pl_desc_boxed(d + 1) ? v : deep(v, d + 1, seen);   /* a box never changes */
    case 's': return (int64_t)(intptr_t)pl_strdup((const char *)(intptr_t)v);
    case 'L': {
        List *l = (List *)(intptr_t)v, *c = pl_list_of(d + 1);
        if (seen->containers && v) remember_copy(seen, v, c);
        for (int64_t i = 0; l && i < l->len; i++) pl_list_add(c, deep(l->items[i], d + 1, seen));
        return (int64_t)(intptr_t)c;
    }
    case 'M': {
        Map *m = (Map *)(intptr_t)v;
        Map *c = pl_map_new(d[1] == 's');
        if (seen->containers && v) remember_copy(seen, v, c);
        const char *vd = pl_skip_desc(d + 1);
        List *keys = pl_map_keys(m);
        for (int64_t i = 0; i < keys->len; i++) {
            int64_t k = keys->items[i];
            pl_map_set(c, d[1] == 's' ? deep(k, "s", seen) : k, deep(pl_map_value_at(m, k), vd, seen));
        }
        return (int64_t)(intptr_t)c;
    }
    case 'K': {
        int64_t *o = (int64_t *)(intptr_t)v;
        if (!o) return 0;
        for (int64_t i = 0; i < seen->n; i++)
            if (seen->from[i] == v) return seen->to[i];
        const Kind *k = &kinds[o[0]];
        int64_t *c = pl_alloc((k->nfields + 1) * sizeof(int64_t));
        c[0] = o[0];
        remember_copy(seen, v, c);
        for (int i = 0; i < k->nfields; i++) c[i + 1] = deep(o[i + 1], k->descs[i], seen);
        return (int64_t)(intptr_t)c;
    }
    default: return v;   /* numbers, yes/no, money, functions: nothing in them can change */
    }
}

int64_t pl_graph_copy(int64_t v, const char *desc) {
    Seen seen = {.containers = 1};
    return deep(v, desc, &seen);
}

int64_t pl_deep_copy(int64_t v, const char *desc) {
    Seen seen = {0};
    return deep(v, desc, &seen);
}

static int64_t *copy_record(int64_t *payload) {
    return (int64_t *)(intptr_t)pl_graph_copy((int64_t)(intptr_t)payload, "K");
}

/* Snapshot before a rollback can change the original object. */
int64_t pl_raise_record(const char *message, int64_t *payload) {
    if (!payload) pl_fail_kind("nothing", "An error payload cannot be nothing.");
    int64_t *copy = copy_record(payload);
    propagate(copy, kinds[copy[0]].name, "%s", nz(message));
    return 0;
}

/* "do the following as one change": before it, what every list, table and thing reachable from the names it can
 * change holds is kept; if it fails, each one gets back what it held, in place, so every name holding the same
 * one sees it as it was. */
typedef struct {
    char kind;          /* 'L' list, 'M' table, 'K' thing */
    void *obj;
    int64_t len;
    void *old;
} Kept;

typedef struct {
    Kept *items;
    int64_t n, cap;
    Seen seen;          /* lists, tables and things already kept */
} Snap;

void *pl_map_save(Map *m);
void pl_map_restore(Map *m, void *saved);

void *pl_snap_new(void) { return pl_alloc(sizeof(Snap)); }

static int snap_seen(Snap *s, int64_t v) {
    for (int64_t i = 0; i < s->seen.n; i++)
        if (s->seen.from[i] == v) return 1;
    if (s->seen.n == s->seen.cap) {
        s->seen.cap = s->seen.cap ? s->seen.cap * 2 : 16;
        int64_t *f = GC_MALLOC(s->seen.cap * sizeof(int64_t));
        if (s->seen.n) memcpy(f, s->seen.from, s->seen.n * sizeof(int64_t));
        s->seen.from = f;
    }
    s->seen.from[s->seen.n++] = v;
    return 0;
}

static void snap_keep(Snap *s, char kind, void *obj, int64_t len, void *old) {
    if (s->n == s->cap) {
        s->cap = s->cap ? s->cap * 2 : 16;
        Kept *k = GC_MALLOC(s->cap * sizeof *k);
        if (s->n) memcpy(k, s->items, s->n * sizeof *k);
        s->items = k;
    }
    s->items[s->n++] = (Kept){kind, obj, len, old};
}

void pl_snap_add(void *snap, int64_t v, const char *d) {
    Snap *s = snap;
    switch (*d) {
    case '?':
        if (v && !pl_desc_boxed(d + 1)) pl_snap_add(snap, v, d + 1);
        return;
    case 'L': {
        List *l = (List *)(intptr_t)v;
        if (!l || snap_seen(s, v)) return;
        int64_t *old = l->len ? (l->plain ? GC_MALLOC_ATOMIC(l->len * sizeof(int64_t)) : GC_MALLOC(l->len * sizeof(int64_t))) : NULL;
        if (l->len) memcpy(old, l->items, l->len * sizeof(int64_t));
        snap_keep(s, 'L', l, l->len, old);
        for (int64_t i = 0; i < l->len; i++) pl_snap_add(snap, l->items[i], d + 1);
        return;
    }
    case 'M': {
        Map *m = (Map *)(intptr_t)v;
        if (!m || snap_seen(s, v)) return;
        snap_keep(s, 'M', m, 0, pl_map_save(m));
        const char *vd = pl_skip_desc(d + 1);
        List *keys = pl_map_keys(m);
        for (int64_t i = 0; i < keys->len; i++) pl_snap_add(snap, pl_map_value_at(m, keys->items[i]), vd);
        return;
    }
    case 'K': {
        int64_t *o = (int64_t *)(intptr_t)v;
        if (!o || snap_seen(s, v)) return;
        const Kind *k = &kinds[o[0]];
        int64_t *old = GC_MALLOC((k->nfields + 1) * sizeof(int64_t));
        memcpy(old, o, (k->nfields + 1) * sizeof(int64_t));
        snap_keep(s, 'K', o, k->nfields + 1, old);
        for (int i = 0; i < k->nfields; i++) pl_snap_add(snap, o[i + 1], k->descs[i]);
        return;
    }
    default: return;   /* numbers, texts, money, functions: nothing in them can change */
    }
}

void pl_snap_restore(void *snap) {
    Snap *s = snap;
    for (int64_t i = 0; i < s->n; i++) {
        Kept *k = &s->items[i];
        if (k->kind == 'L') {
            List *l = k->obj;
            l->len = l->cap = k->len;
            l->items = k->old;
        } else if (k->kind == 'M') pl_map_restore(k->obj, k->old);
        else memcpy(k->obj, k->old, k->len * sizeof(int64_t));
    }
}

/* ── money: whole cents in a slot; money that still has to be rounded is an exact fraction of cents ── */

typedef struct {
    int64_t n, d;
} Exact;

static int64_t whole_money(__int128 value) {
    if (value < INT64_MIN || value > INT64_MAX)
        pl_fail_kind("money", "This amount of money is too large.");
    return (int64_t)value;
}

int64_t pl_money_op(int64_t a, int64_t b, int32_t op) {
    return whole_money(op == 0 ? (__int128)a + b : op == 1 ? (__int128)a - b : (__int128)a * b);
}

int64_t pl_money_sum(List *l) {
    /* At most INT64_MAX signed 64-bit terms fit in a signed 128-bit accumulator. */
    __int128 total = 0;
    for (int64_t i = 0; i < l->len; i++) total += l->items[i];
    return whole_money(total);
}

static Exact exact_make(__int128 n, __int128 d) {
    if (d == 0) pl_fail_kind("math", "Division by zero.");
    if (d < 0) n = -n, d = -d;
    __int128 a = n < 0 ? -n : n, b = d;
    while (b) {
        __int128 t = a % b;
        a = b;
        b = t;
    }
    if (a > 1) n /= a, d /= a;
    if (n >= ((__int128)1 << 63) || -n >= ((__int128)1 << 63) || d >= ((__int128)1 << 63))
        pl_fail_kind("money", "This amount of money is too large.");
    Exact e = {(int64_t)n, (int64_t)d};
    return e;
}

Exact pl_exact_add(int64_t n1, int64_t d1, int64_t n2, int64_t d2) {
    return exact_make((__int128)n1 * d2 + (__int128)n2 * d1, (__int128)d1 * d2);
}

Exact pl_exact_mul(int64_t n1, int64_t d1, int64_t n2, int64_t d2) {
    return exact_make((__int128)n1 * n2, (__int128)d1 * d2);
}

/* a decimal number as an exact fraction, to nine places */
Exact pl_float_ratio(double x) { return exact_make(llround(x * 1e9), 1000000000); }

/* mode 0: to the nearest cent, halves away from zero; 1: up; 2: down */
int64_t pl_exact_round(int64_t n, int64_t d, int32_t mode) {
    int64_t q = n / d, r = n % d;
    if (r == 0) return q;
    if (mode == 1) return n > 0 ? q + 1 : q;
    if (mode == 2) return n < 0 ? q - 1 : q;
    __int128 twice = (__int128)(r < 0 ? -r : r) * 2;
    return twice >= d ? (n < 0 ? q - 1 : q + 1) : q;
}

Exact pl_money_average(List *l) {
    if (!l || l->len == 0) pl_fail_kind("list", "There is no average of an empty list.");
    __int128 s = 0;
    for (int64_t i = 0; i < l->len; i++) s += l->items[i];
    return exact_make(s, l->len);
}

/* What programs call: the result is written where they say. A pair returned by value travels differently on
   Linux (two registers) and Windows (memory the caller gives), so programs never take one back. */
void pl_exact_add_to(Exact *out, int64_t n1, int64_t d1, int64_t n2, int64_t d2) { *out = pl_exact_add(n1, d1, n2, d2); }
void pl_exact_mul_to(Exact *out, int64_t n1, int64_t d1, int64_t n2, int64_t d2) { *out = pl_exact_mul(n1, d1, n2, d2); }
void pl_float_ratio_to(Exact *out, double x) { *out = pl_float_ratio(x); }
void pl_money_average_to(Exact *out, List *l) { *out = pl_money_average(l); }

/* ── exact numbers: "0.1 exactly" is the fraction 1/10, kept as a whole numerator and denominator ── */

static Ratio *ratio_make(__int128 n, __int128 d) {
    if (d == 0) pl_fail_kind("math", "Division by zero.");
    if (d < 0) n = -n, d = -d;
    __int128 a = n < 0 ? -n : n, b = d;
    while (b) {
        __int128 t = a % b;
        a = b;
        b = t;
    }
    if (a > 1) n /= a, d /= a;
    if (n >= ((__int128)1 << 63) || -n >= ((__int128)1 << 63) || d >= ((__int128)1 << 63))
        pl_fail_kind("math", "This exact number is too large.");
    Ratio *r = GC_MALLOC_ATOMIC(sizeof *r);
    r->n = (int64_t)n;
    r->d = (int64_t)d;
    return r;
}

Ratio *pl_ratio_from_int(int64_t v) { return ratio_make(v, 1); }

/* "  -12.345 " exactly; anything else is not a number */
Ratio *pl_ratio_from_text(const char *s) {
    const char *t = nz(s);
    while (is_space(*t)) t++;
    int neg = *t == '-';
    if (*t == '-' || *t == '+') t++;
    __int128 n = 0, d = 1;
    int digits = 0, point = 0;
    for (; *t; t++) {
        if (*t >= '0' && *t <= '9') {
            if (n > ((__int128)1 << 100)) pl_fail_kind("math", "This exact number is too large.");
            n = n * 10 + (*t - '0');
            if (point) d *= 10;
            digits++;
        } else if (*t == '.' && !point) {
            point = 1;
        } else {
            break;
        }
    }
    while (is_space(*t)) t++;
    if (!digits || *t) pl_fail_kind("number", "\"%s\" is not a number.", nz(s));
    return ratio_make(neg ? -n : n, d);
}

Ratio *pl_ratio_op(Ratio *a, Ratio *b, int32_t op) {
    switch (op) {
    case 0: return ratio_make((__int128)a->n * b->d + (__int128)b->n * a->d, (__int128)a->d * b->d);
    case 1: return ratio_make((__int128)a->n * b->d - (__int128)b->n * a->d, (__int128)a->d * b->d);
    case 2: return ratio_make((__int128)a->n * b->n, (__int128)a->d * b->d);
    default: return ratio_make((__int128)a->n * b->d, (__int128)a->d * b->n);
    }
}

Ratio *pl_ratio_new(int64_t n, int64_t d) { return ratio_make(n, d); }

void pl_ratio_too_large(void) { pl_fail_kind("math", "This exact number is too large."); }

Ratio *pl_ratio_pow(Ratio *a, int64_t e) {
    if (a->d == 1 && (a->n == 1 || a->n == -1)) return pl_ratio_from_int(a->n == -1 && e % 2 != 0 ? -1 : 1);
    Ratio *r = pl_ratio_from_int(1);
    Ratio *base = e < 0 ? ratio_make(a->d, a->n) : a;
    for (int64_t k = e < 0 ? -e : e; k > 0; k--) r = pl_ratio_op(r, base, 2);
    return r;
}

int32_t pl_ratio_cmp(Ratio *a, Ratio *b) {
    __int128 x = (__int128)a->n * b->d, y = (__int128)b->n * a->d;
    return (x > y) - (x < y);
}

Ratio *pl_ratio_abs(Ratio *a) { return a->n < 0 ? ratio_make(-(__int128)a->n, a->d) : a; }

/* rounded: half away from zero; up and down: towards bigger and smaller */
int64_t pl_ratio_round(Ratio *a, int32_t mode) { return pl_exact_round(a->n, a->d, mode); }

int64_t pl_ratio_to_int(Ratio *a) { return a->n / a->d; }

double pl_ratio_to_float(Ratio *a) { return (double)a->n / (double)a->d; }

Ratio *pl_ratio_sum(List *l) {
    Ratio *s = pl_ratio_from_int(0);
    for (int64_t i = 0; l && i < l->len; i++) s = pl_ratio_op(s, (Ratio *)(intptr_t)l->items[i], 0);
    return s;
}

Ratio *pl_ratio_average(List *l) {
    if (!l || l->len == 0) pl_fail_kind("list", "There is no average of an empty list.");
    return pl_ratio_op(pl_ratio_sum(l), pl_ratio_from_int(l->len), 3);
}

/* 1/4 is 0.25 and 3 is 3: written in full when it has an end; otherwise as a fraction, 1/3 */
void pl_ratio_text(Buf *b, Ratio *a) {
    char tmp[96];
    int64_t d = a->d;
    while (d % 2 == 0) d /= 2;
    while (d % 5 == 0) d /= 5;
    if (d != 1) {
        snprintf(tmp, sizeof tmp, "%lld/%lld", (long long)a->n, (long long)a->d);
        buf_puts(b, tmp);
        return;
    }
    uint64_t magnitude = (uint64_t)a->n;
    if (a->n < 0) {
        buf_putc(b, '-');
        magnitude = 0 - magnitude;
    }
    uint64_t divisor = (uint64_t)a->d;
    snprintf(tmp, sizeof tmp, "%llu", (unsigned long long)(magnitude / divisor));
    buf_puts(b, tmp);
    uint64_t remainder = magnitude % divisor;
    if (remainder != 0) buf_putc(b, '.');
    // Generate one digit at a time so long terminating decimals need no large power of ten.
    while (remainder != 0) {
        unsigned __int128 scaled = (unsigned __int128)remainder * 10;
        buf_putc(b, (char)('0' + scaled / divisor));
        remainder = (uint64_t)(scaled % divisor);
    }
}

/* "x with 2 decimals", rounded half away from zero */
char *pl_ratio_decimals(Ratio *a, int64_t places) {
    if (places < 0) places = 0;
    if (places > 18) places = 18;
    __int128 scale = 1;
    for (int64_t i = 0; i < places; i++) scale *= 10;
    __int128 n = (__int128)a->n * scale, q = n / a->d, r = n % a->d;
    if (r != 0 && (r < 0 ? -r : r) * 2 >= a->d) q += n < 0 ? -1 : 1;
    int neg = q < 0;
    unsigned __int128 u = neg ? -q : q;
    char digits[64];
    int k = 0;
    do {
        digits[k++] = (char)('0' + (int)(u % 10));
        u /= 10;
    } while (u);
    while (k <= places) digits[k++] = '0';
    Buf b = {0};
    if (neg) buf_putc(&b, '-');
    for (int i = k - 1; i >= 0; i--) {
        buf_putc(&b, digits[i]);
        if (i == places && places > 0) buf_putc(&b, '.');
    }
    return buf_take(&b);
}

/* "C2dollars." -> places after the point and the currency's name */
static const char *money_desc(const char *d, int *digits, char *name, size_t size) {
    *digits = d[1] - '0';
    const char *end = strchr(d, '.');
    size_t n = (size_t)(end - d - 2);
    if (n >= size) n = size - 1;
    memcpy(name, d + 2, n);
    name[n] = 0;
    return end + 1;
}

void pl_money_text(Buf *b, int64_t v, const char *d) {
    int digits;
    char name[64], tmp[96];
    money_desc(d, &digits, name, sizeof name);
    unsigned long long a = v < 0 ? 0ULL - (unsigned long long)v : (unsigned long long)v, p = 1;
    for (int i = 0; i < digits; i++) p *= 10;
    if (digits == 0) snprintf(tmp, sizeof tmp, "%s%llu %s", v < 0 ? "-" : "", a, name);
    else snprintf(tmp, sizeof tmp, "%s%llu.%0*llu %s", v < 0 ? "-" : "", a / p, digits, a % p, name);
    buf_puts(b, tmp);
}

double pl_money_scale(const char *d) {
    double p = 1;
    for (int i = 0; i < d[1] - '0'; i++) p *= 10;
    return p;
}

/* ── text for web pages: "x as html", "page filled with values" ── */

char *pl_html(const char *s) {
    Buf b = {0};
    buf_puts(&b, "");
    for (; *s; s++) {
        switch (*s) {
        case '&': buf_puts(&b, "&amp;"); break;
        case '<': buf_puts(&b, "&lt;"); break;
        case '>': buf_puts(&b, "&gt;"); break;
        case '"': buf_puts(&b, "&quot;"); break;
        case '\'': buf_puts(&b, "&#39;"); break;
        default: buf_putc(&b, *s);
        }
    }
    return buf_take(&b);
}

/* {{name}} in the text becomes the value of name from the table, made safe for HTML */
char *pl_fill(const char *text, Map *m, const char *value_desc) {
    Buf b = {0};
    buf_puts(&b, "");
    const char *s = nz(text);
    for (;;) {
        const char *a = strstr(s, "{{"), *e = a ? strstr(a + 2, "}}") : NULL;
        if (!a || !e) {
            buf_puts(&b, s);
            return buf_take(&b);
        }
        char *name = pl_alloc_text((size_t)(e - a - 2) + 1);
        memcpy(name, a + 2, (size_t)(e - a - 2));
        name[e - a - 2] = 0;
        int64_t key = (int64_t)(intptr_t)name;
        if (pl_map_has(m, key)) {
            buf_put(&b, s, (size_t)(a - s));
            buf_puts(&b, pl_html(pl_to_text(pl_map_value_at(m, key), value_desc)));
        } else buf_put(&b, s, (size_t)(e + 2 - s));
        s = e + 2;
    }
}


#if defined(__linux__) && !defined(__wasi__)
#include <sys/resource.h>

/* Only explicitly profiled native add statements call these hooks. The weak
 * slots have fixed addresses, are never scanned, and are never explicitly freed. */
enum { PROFILE_SITES = 256, PROFILE_SAMPLES = 8192 };
typedef struct {
    const char *file;
    int line;
    uint64_t requested, surviving, missed;
} GrowthSite;
typedef struct {
    void *weak;
    size_t bytes;
    int site;
} GrowthSample;
typedef struct {
    GrowthSite sites[PROFILE_SITES];
    GrowthSample samples[PROFILE_SAMPLES];
    int nsites, nsamples;
    uint64_t overflow;
} GrowthProfile;

static GrowthProfile *growth;
static int snapshot_done;

static GrowthProfile *profile_data(void) {
    if (!growth) {
        growth = GC_MALLOC_ATOMIC_UNCOLLECTABLE(sizeof *growth);
        if (!growth) abort();
        memset(growth, 0, sizeof *growth);
    }
    return growth;
}

void pl_profile_add(List *l, int64_t value, const char *file, int line) {
    int64_t old = l->cap;
    pl_list_add(l, value);
    if (old == l->cap || !pthread_equal(pthread_self(), profile_main) || snapshot_done) return;
    GrowthProfile *p = profile_data();
    size_t size = l->cap * sizeof *l->items;
    int i = 0;
    while (i < p->nsites && (p->sites[i].line != line || strcmp(p->sites[i].file, file))) i++;
    if (i == PROFILE_SITES) {
        p->overflow += size;
        return;
    }
    if (i == p->nsites) {
        p->sites[i].file = file;
        p->sites[i].line = line;
        p->nsites++;
    }
    GrowthSite *site = &p->sites[i];
    site->requested += size;
    if (p->nsamples < PROFILE_SAMPLES) {
        GrowthSample *s = &p->samples[p->nsamples];
        s->weak = l->items;
        s->bytes = size;
        s->site = i;
        if (GC_general_register_disappearing_link(&s->weak, l->items) == GC_SUCCESS) {
            p->nsamples++;
            return;
        }
        s->weak = NULL;
    }
    site->missed += size;
}

static void *profile_count(void *arg) {
    GrowthProfile *p = arg;
    for (int i = 0; i < p->nsamples; ++i) {
        GrowthSample *s = &p->samples[i];
        if (s->weak) p->sites[s->site].surviving += s->bytes;
    }
    return NULL;
}

void pl_profile_snapshot(int line) {
    if (!pthread_equal(pthread_self(), profile_main) || snapshot_done) return;
    snapshot_done = 1;
    GrowthProfile *p = profile_data();
    GC_gcollect();
    GC_call_with_alloc_lock(profile_count, p);
    struct rusage usage;
    long peak = getrusage(RUSAGE_SELF, &usage) == 0 ? usage.ru_maxrss : -1;
    fprintf(stderr, "plain-list-profile before_line=%d peak_rss_kib=%ld overflow_bytes=%llu\n",
            line, peak, (unsigned long long)p->overflow);
    for (int i = 0; i < p->nsites; ++i) {
        GrowthSite *site = &p->sites[i];
        fprintf(stderr, "plain-list-growth line=%d requested_bytes=%llu sampled_surviving_bytes=%llu unsampled_bytes=%llu file=",
                site->line, (unsigned long long)site->requested, (unsigned long long)site->surviving,
                (unsigned long long)site->missed);
        for (const unsigned char *b = (const unsigned char *)site->file; *b; b++) {
            if (*b <= 32 || *b == 127 || *b == '%') fprintf(stderr, "%%%02X", *b);
            else fputc(*b, stderr);
        }
        fputc('\n', stderr);
    }
}
#endif
