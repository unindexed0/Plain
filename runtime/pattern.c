/* Patterns (regular expressions): "x matches the pattern "[0-9]+"".
 * The grammar is a fixed subset, the same as plainc/values.py checks: literals, ., [classes] with ranges
 * and ^, \d \w \s \D \W \S (ASCII), ^ and $ (start and end of the text), * + ? {m} {m,} {m,n} (greedy, or
 * lazy with a ? after), ( ), (?: ) and |. Text is matched letter by letter (code points), leftmost first,
 * as Python's re does, so the interpreter and native programs agree. */
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "plain_rt.h"

enum { CHAR, ANY, CLASS, BOL, EOL, SPLIT, JMP, SAVE, CHECK, MATCH };

typedef struct {
    int op, x, y;     /* CHAR: x = code point; CLASS: x = class; SPLIT: x first, y second; JMP: x; SAVE/CHECK: x = slot */
} Ins;

typedef struct {
    int neg, n;
    int32_t *lo, *hi;    /* ranges */
} Class;

typedef struct {
    const int32_t *p;    /* the pattern as code points */
    int n, i;
    Ins *code;
    int len, cap;
    Class *classes;
    int nclasses, slots;
    const char *source, *why;
} Prog;

#define MAX_CODE 100000
#define MAX_COUNT 1000

static int32_t *decode(const char *s, int *n) {
    size_t len = strlen(s);
    int32_t *out = pl_alloc((int64_t)(len + 1) * sizeof(int32_t));
    int k = 0;
    for (size_t i = 0; i < len;) {
        unsigned char c = (unsigned char)s[i];
        int32_t cp;
        int extra = c >= 0xF0 ? 3 : c >= 0xE0 ? 2 : c >= 0xC0 ? 1 : 0;
        cp = extra == 0 ? c : extra == 1 ? c & 0x1F : extra == 2 ? c & 0x0F : c & 0x07;
        i++;
        for (int e = 0; e < extra && i < len; e++, i++) cp = (cp << 6) | ((unsigned char)s[i] & 0x3F);
        out[k++] = cp;
    }
    *n = k;
    return out;
}

static void fail(Prog *g, const char *why) {
    if (!g->why) g->why = why;
}

static int emit(Prog *g, int op, int x, int y) {
    if (g->len >= MAX_CODE) {
        fail(g, "the pattern is too long");
        return g->len ? g->len - 1 : 0;
    }
    if (g->len == g->cap) {
        g->cap = g->cap ? g->cap * 2 : 64;
        Ins *c = pl_alloc((int64_t)g->cap * sizeof(Ins));
        if (g->len) memcpy(c, g->code, (size_t)g->len * sizeof(Ins));
        g->code = c;
    }
    g->code[g->len].op = op, g->code[g->len].x = x, g->code[g->len].y = y;
    return g->len++;
}

static int peek(Prog *g) { return g->i < g->n ? g->p[g->i] : -1; }

static void add_range(Class *c, int32_t lo, int32_t hi) {
    int32_t *l = pl_alloc((int64_t)(c->n + 1) * sizeof(int32_t)), *h = pl_alloc((int64_t)(c->n + 1) * sizeof(int32_t));
    if (c->n) memcpy(l, c->lo, (size_t)c->n * sizeof(int32_t)), memcpy(h, c->hi, (size_t)c->n * sizeof(int32_t));
    l[c->n] = lo, h[c->n] = hi;
    c->lo = l, c->hi = h, c->n++;
}

/* \d \w \s and their opposites, as ranges (ASCII) */
static int shorthand(Class *c, int32_t e) {
    switch (e) {
    case 'd': add_range(c, '0', '9'); return 1;
    case 'w': add_range(c, '0', '9'), add_range(c, 'A', 'Z'), add_range(c, 'a', 'z'), add_range(c, '_', '_'); return 1;
    case 's': add_range(c, ' ', ' '), add_range(c, '\t', '\r'); return 1;
    }
    return 0;
}

static int new_class(Prog *g) {
    Class *c = pl_alloc((int64_t)(g->nclasses + 1) * sizeof(Class));
    if (g->nclasses) memcpy(c, g->classes, (size_t)g->nclasses * sizeof(Class));
    g->classes = c;
    memset(&g->classes[g->nclasses], 0, sizeof(Class));
    return g->nclasses++;
}

static int32_t escaped(int32_t e) { return e == 'n' ? '\n' : e == 't' ? '\t' : e; }

static int is_alnum(int32_t c) { return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z'); }

/* [ ... ] after the [ */
static void parse_class(Prog *g) {
    int k = new_class(g);
    Class *c = &g->classes[k];
    if (peek(g) == '^') c->neg = 1, g->i++;
    int first = 1;
    for (;;) {
        int32_t ch = peek(g);
        if (ch < 0) {
            fail(g, "a [ is not closed");
            return;
        }
        if (ch == ']' && !first) break;
        first = 0;
        g->i++;
        int32_t lo = ch;
        if (ch == '\\') {
            int32_t e = peek(g);
            if (e < 0) {
                fail(g, "it ends with \\");
                return;
            }
            g->i++;
            if (shorthand(c, e)) continue;
            if (e == 'D' || e == 'W' || e == 'S') {
                fail(g, "\\D, \\W and \\S can't be inside [ ]");
                return;
            }
            if (is_alnum(e) && e != 'n' && e != 't') {
                fail(g, "it has an escape it does not know");
                return;
            }
            lo = escaped(e);
        }
        int32_t hi = lo;
        if (peek(g) == '-' && g->i + 1 < g->n && g->p[g->i + 1] != ']') {
            g->i++;
            hi = peek(g);
            g->i++;
            if (hi == '\\') {
                int32_t e = peek(g);
                if (e < 0) {
                    fail(g, "it ends with \\");
                    return;
                }
                g->i++;
                if (is_alnum(e) && e != 'n' && e != 't') {
                    fail(g, "it has an escape it does not know");
                    return;
                }
                hi = escaped(e);
            }
            if (hi < lo) {
                fail(g, "a range in [ ] is the wrong way round");
                return;
            }
        }
        add_range(c, lo, hi);
    }
    g->i++;
    emit(g, CLASS, k, 0);
}

static void alt(Prog *g);

/* one atom; gives 1 if there was one */
static int atom(Prog *g) {
    int32_t ch = peek(g);
    if (ch < 0 || ch == '|' || ch == ')') return 0;
    g->i++;
    switch (ch) {
    case '(':
        if (peek(g) == '?') {
            if (g->i + 1 < g->n && g->p[g->i + 1] == ':') g->i += 2;
            else {
                fail(g, "(? is only allowed as (?:");
                return 1;
            }
        }
        alt(g);
        if (peek(g) != ')') fail(g, "a ( is not closed");
        else g->i++;
        return 1;
    case '[': parse_class(g); return 1;
    case '.': emit(g, ANY, 0, 0); return 1;
    case '^': emit(g, BOL, 0, 0); return 1;
    case '$': emit(g, EOL, 0, 0); return 1;
    case '*': case '+': case '?': case '{':
        fail(g, "*, +, ? or { } has nothing to repeat");
        return 1;
    case '\\': {
        int32_t e = peek(g);
        if (e < 0) {
            fail(g, "it ends with \\");
            return 1;
        }
        g->i++;
        int k;
        switch (e) {
        case 'd': case 'w': case 's': case 'D': case 'W': case 'S':
            k = new_class(g);
            shorthand(&g->classes[k], e >= 'a' ? e : e + 32);
            g->classes[k].neg = e < 'a';
            emit(g, CLASS, k, 0);
            return 1;
        }
        if (is_alnum(e) && e != 'n' && e != 't') {
            fail(g, "it has an escape it does not know");
            return 1;
        }
        emit(g, CHAR, escaped(e), 0);
        return 1;
    }
    }
    emit(g, CHAR, ch, 0);
    return 1;
}

static int number(Prog *g, int *out) {
    int v = 0, any = 0;
    while (peek(g) >= '0' && peek(g) <= '9') {
        if (v < 100000) v = v * 10 + (peek(g) - '0');
        g->i++, any = 1;
    }
    *out = v;
    return any;
}

/* body is code[start, len): repeat it min to max times (max -1: no end) */
static void repeat(Prog *g, int start, int min, int max, int lazy) {
    int end = g->len;
    int blen = end - start;
    Ins *body = pl_alloc((int64_t)(blen ? blen : 1) * sizeof(Ins));
    memcpy(body, g->code + start, (size_t)blen * sizeof(Ins));
    g->len = start;
    for (int r = 0; r < min; r++) {
        int at = g->len;
        for (int k = 0; k < blen; k++) {
            Ins in = body[k];
            if (in.op == SPLIT || in.op == JMP) in.x += at - start;
            if (in.op == SPLIT) in.y += at - start;
            emit(g, in.op, in.x, in.y);
        }
        if (g->why) return;
    }
    if (max == -1) {
        /* L: SPLIT body, out; body: SAVE s; ...; CHECK s; JMP L */
        int slot = g->slots++;
        int split = emit(g, SPLIT, 0, 0);
        emit(g, SAVE, slot, 0);
        int at = g->len;
        for (int k = 0; k < blen; k++) {
            Ins in = body[k];
            if (in.op == SPLIT || in.op == JMP) in.x += at - start;
            if (in.op == SPLIT) in.y += at - start;
            emit(g, in.op, in.x, in.y);
        }
        emit(g, CHECK, slot, 0);
        emit(g, JMP, split, 0);
        int out = g->len;
        g->code[split].x = lazy ? out : split + 1;
        g->code[split].y = lazy ? split + 1 : out;
        return;
    }
    int *splits = pl_alloc((int64_t)(max - min + 1) * sizeof(int));
    for (int r = 0; r < max - min; r++) {
        splits[r] = emit(g, SPLIT, 0, 0);
        int at = g->len;
        for (int k = 0; k < blen; k++) {
            Ins in = body[k];
            if (in.op == SPLIT || in.op == JMP) in.x += at - start;
            if (in.op == SPLIT) in.y += at - start;
            emit(g, in.op, in.x, in.y);
        }
        if (g->why) return;
    }
    int out = g->len;
    for (int r = 0; r < max - min; r++) {
        g->code[splits[r]].x = lazy ? out : splits[r] + 1;
        g->code[splits[r]].y = lazy ? splits[r] + 1 : out;
    }
}

static void seq(Prog *g) {
    for (;;) {
        int start = g->len;
        if (!atom(g) || g->why) return;
        int32_t q = peek(g);
        int min = -2, max = 0;
        if (q == '*') min = 0, max = -1, g->i++;
        else if (q == '+') min = 1, max = -1, g->i++;
        else if (q == '?') min = 0, max = 1, g->i++;
        else if (q == '{') {
            g->i++;
            if (!number(g, &min)) {
                fail(g, "{ } is not a count");
                return;
            }
            max = min;
            if (peek(g) == ',') {
                g->i++;
                if (!number(g, &max)) max = -1;
            }
            if (peek(g) != '}') {
                fail(g, "{ } is not a count");
                return;
            }
            g->i++;
            if (min > MAX_COUNT || max > MAX_COUNT) {
                fail(g, "a count is too large");
                return;
            }
            if (max != -1 && max < min) {
                fail(g, "the counts in { } are the wrong way round");
                return;
            }
        }
        if (min == -2) continue;
        int lazy = 0;
        if (peek(g) == '?') lazy = 1, g->i++;
        int32_t again = peek(g);
        if (again == '*' || again == '+' || again == '?' || again == '{') {
            fail(g, "*, +, ? or { } has nothing to repeat");
            return;
        }
        repeat(g, start, min, max, lazy);
        if (g->why) return;
    }
}

static void alt(Prog *g) {
    int start = g->len;
    seq(g);
    if (peek(g) != '|' || g->why) return;
    /* SPLIT a, b; a: ...; JMP end; b: ... */
    int a_end = g->len;
    int alen = a_end - start;
    Ins *a = pl_alloc((int64_t)(alen ? alen : 1) * sizeof(Ins));
    memcpy(a, g->code + start, (size_t)alen * sizeof(Ins));
    g->len = start;
    int split = emit(g, SPLIT, 0, 0);
    for (int k = 0; k < alen; k++) {
        Ins in = a[k];
        if (in.op == SPLIT || in.op == JMP) in.x += 1;
        if (in.op == SPLIT) in.y += 1;
        emit(g, in.op, in.x, in.y);
    }
    int jmp = emit(g, JMP, 0, 0);
    g->i++;
    g->code[split].x = split + 1;
    g->code[split].y = g->len;
    alt(g);
    g->code[jmp].x = g->len;
}

typedef struct {
    Prog g;
    const char *key;
    int whole;
} Cached;

/* The last pattern of each sort, kept compiled. It is shared by every thread and kept in static memory, which the
 * collector scans (it does not scan thread-local memory, so a program kept there would be freed under it); each use
 * takes a copy of the compiled program, which stays alive on that thread's stack. */
static Cached cache[2];
static pthread_mutex_t cache_lock = PTHREAD_MUTEX_INITIALIZER;

static Prog compile(const char *pattern, int whole) {
    pattern = nz(pattern);
    Cached *c = &cache[whole];
    pthread_mutex_lock(&cache_lock);
    if (c->key && !strcmp(c->key, pattern)) {
        Prog kept = c->g;
        pthread_mutex_unlock(&cache_lock);
        return kept;
    }
    pthread_mutex_unlock(&cache_lock);
    Prog g;
    memset(&g, 0, sizeof g);
    g.source = pattern;
    g.p = decode(pattern, &g.n);
    alt(&g);
    if (!g.why && peek(&g) == ')') fail(&g, "a ) has no (");
    if (g.why) pl_fail_kind("pattern", "The pattern \"%s\" is not understood: %s.", pattern, g.why);
    if (whole) emit(&g, EOL, 0, 0);
    emit(&g, MATCH, 0, 0);
    if (g.why) pl_fail_kind("pattern", "The pattern \"%s\" is not understood: %s.", pattern, g.why);
    g.source = pl_strdup(pattern);
    pthread_mutex_lock(&cache_lock);
    c->g = g;
    c->key = g.source;
    c->whole = whole;
    pthread_mutex_unlock(&cache_lock);
    return g;
}

static int in_class(const Class *c, int32_t ch) {
    int in = 0;
    for (int k = 0; k < c->n && !in; k++) in = ch >= c->lo[k] && ch <= c->hi[k];
    return in != c->neg;
}

typedef struct {
    int pc, sp, slot, old;   /* slot >= 0: put old back into the slot and go on backtracking */
} Back;

/* the end of a match that starts at sp, or -1 */
static int run(const Prog *g, const int32_t *t, int n, int sp0) {
    int cap = 64, top = 0;
    Back *stack = malloc((size_t)cap * sizeof(Back));
    int *slots = calloc((size_t)(g->slots ? g->slots : 1), sizeof(int));
    for (int k = 0; k < g->slots; k++) slots[k] = -1;
    int pc = 0, sp = sp0, result = -1;
    long steps = 0;
    for (;;) {
        if (++steps > 100000000L) {
            free(stack), free(slots);
            pl_fail_kind("pattern", "The pattern \"%s\" takes too long on this text.", g->source);
        }
        const Ins *in = &g->code[pc];
        int ok = 1;
        switch (in->op) {
        case CHAR: ok = sp < n && t[sp] == in->x; if (ok) sp++, pc++; break;
        case ANY: ok = sp < n && t[sp] != '\n'; if (ok) sp++, pc++; break;
        case CLASS: ok = sp < n && in_class(&g->classes[in->x], t[sp]); if (ok) sp++, pc++; break;
        case BOL: ok = sp == 0; pc++; break;
        case EOL: ok = sp == n; pc++; break;
        case JMP: pc = in->x; break;
        case SPLIT:
            if (top + 2 >= cap) cap *= 2, stack = realloc(stack, (size_t)cap * sizeof(Back));
            stack[top].pc = in->y, stack[top].sp = sp, stack[top].slot = -1, top++;
            pc = in->x;
            break;
        case SAVE:
            if (top + 2 >= cap) cap *= 2, stack = realloc(stack, (size_t)cap * sizeof(Back));
            stack[top].slot = in->x, stack[top].old = slots[in->x], top++;
            slots[in->x] = sp;
            pc++;
            break;
        case CHECK: ok = sp != slots[in->x]; pc++; break;   /* a loop that matched nothing goes no further */
        case MATCH: result = sp; goto done;
        }
        if (ok) continue;
        for (;;) {
            if (!top) goto done;
            Back b = stack[--top];
            if (b.slot >= 0) {
                slots[b.slot] = b.old;
                continue;
            }
            pc = b.pc, sp = b.sp;
            break;
        }
    }
done:
    free(stack), free(slots);
    return result;
}

static char *slice(const int32_t *t, int a, int b) {
    Buf o = {0};
    buf_puts(&o, "");
    for (int i = a; i < b; i++) {
        uint32_t c = (uint32_t)t[i];
        char tmp[4];
        int n;
        if (c < 0x80) tmp[0] = (char)c, n = 1;
        else if (c < 0x800) tmp[0] = (char)(0xC0 | (c >> 6)), tmp[1] = (char)(0x80 | (c & 0x3F)), n = 2;
        else if (c < 0x10000)
            tmp[0] = (char)(0xE0 | (c >> 12)), tmp[1] = (char)(0x80 | ((c >> 6) & 0x3F)), tmp[2] = (char)(0x80 | (c & 0x3F)), n = 3;
        else
            tmp[0] = (char)(0xF0 | (c >> 18)), tmp[1] = (char)(0x80 | ((c >> 12) & 0x3F)),
            tmp[2] = (char)(0x80 | ((c >> 6) & 0x3F)), tmp[3] = (char)(0x80 | (c & 0x3F)), n = 4;
        buf_put(&o, tmp, (size_t)n);
    }
    return buf_take(&o);
}

/* whole: the whole text matches; otherwise the pattern is somewhere in it */
int32_t pl_pattern_match(const char *text, const char *pattern, int32_t whole) {
    Prog kept = compile(pattern, whole);
    const Prog *g = &kept;
    int n;
    int32_t *t = decode(nz(text), &n);
    if (whole) return run(g, t, n, 0) >= 0;
    for (int s = 0; s <= n; s++)
        if (run(g, t, n, s) >= 0) return 1;
    return 0;
}

/* every match, left to right; a match of no letters is skipped */
static List *matches(const int32_t *t, int n, const Prog *g, int **starts, int **ends) {
    List *out = pl_list_of("s");
    int cap = 8, k = 0;
    *starts = pl_alloc((int64_t)cap * sizeof(int)), *ends = pl_alloc((int64_t)cap * sizeof(int));
    for (int pos = 0; pos <= n;) {
        int s = pos, e = -1;
        for (; s <= n; s++)
            if ((e = run(g, t, n, s)) >= 0) break;
        if (e < 0) break;
        if (e == s) {
            pos = s + 1;
            continue;
        }
        if (k == cap) {
            cap *= 2;
            int *a = pl_alloc((int64_t)cap * sizeof(int)), *b = pl_alloc((int64_t)cap * sizeof(int));
            memcpy(a, *starts, (size_t)k * sizeof(int)), memcpy(b, *ends, (size_t)k * sizeof(int));
            *starts = a, *ends = b;
        }
        (*starts)[k] = s, (*ends)[k] = e, k++;
        pl_list_add(out, (int64_t)(intptr_t)slice(t, s, e));
        pos = e;
    }
    return out;
}

List *pl_pattern_all(const char *pattern, const char *text) {
    Prog kept = compile(pattern, 0);
    const Prog *g = &kept;
    int n, *s, *e;
    int32_t *t = decode(nz(text), &n);
    return matches(t, n, g, &s, &e);
}

char *pl_pattern_replace(const char *text, const char *pattern, const char *with) {
    Prog kept = compile(pattern, 0);
    const Prog *g = &kept;
    int n, *s, *e;
    int32_t *t = decode(nz(text), &n);
    List *found = matches(t, n, g, &s, &e);
    Buf o = {0};
    buf_puts(&o, "");
    int at = 0;
    for (int64_t k = 0; k < found->len; k++) {
        buf_puts(&o, slice(t, at, s[k]));
        buf_puts(&o, nz(with));
        at = e[k];
    }
    buf_puts(&o, slice(t, at, n));
    return buf_take(&o);
}
