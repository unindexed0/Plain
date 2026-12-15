/* Explicit Unicode 16 operations. Included once by text.c, sharing its UTF-8 codec.
 * Input is the runtime's NUL-terminated UTF-8 text. No locale or global state. */
#include "unicode16_data.h"

#define U16_LEN(a) (sizeof(a) / sizeof((a)[0]))
#define U16_PROP(t, c) u16_lookup(u16_##t, U16_LEN(u16_##t), (c), 1)
#define U16_MAP(t, c) u16_lookup(u16_##t, U16_LEN(u16_##t), (c), 0)

/* Exact mapping, or range covering cp. Zero means identity/default. */
static uint32_t u16_lookup(const uint32_t rows[][2], size_t n, uint32_t cp, int range) {
    size_t lo = 0;
    while (lo < n) {
        size_t mid = lo + (n - lo) / 2;
        if (rows[mid][0] <= cp) lo = mid + 1;
        else n = mid;
    }
    if (!lo) return 0;
    uint32_t value = rows[lo - 1][1];
    if (range) return cp <= (value >> 8) ? value & 255 : 0;
    return cp == rows[lo - 1][0] ? value : 0;
}

static char *u16_case(const char *text, int upper) {
    Buf out = {0};
    int after_cased = 0;
    const char *s = nz(text);
    while (*s) {
        uint32_t cp = decode(&s);
        uint32_t mapping = upper ? U16_MAP(upper, cp) : U16_MAP(lower, cp);
        if (!upper && cp == 0x3A3 && after_cased) {
            /* Final_Sigma: ignore intervening case-ignorable code points. */
            const char *next = s;
            uint32_t look = 0;
            while (*next) {
                look = decode(&next);
                if (!U16_PROP(Case_Ignorable, look)) break;
                look = 0;
            }
            if (!U16_PROP(Cased, look)) {
                cp = 0x3C2;
                mapping = 0;
            }
        }
        if (mapping) {
            for (unsigned i = 0; i < (mapping & 255); ++i)
                encode(&out, u16_pool[(mapping >> 8) + i]);
        } else encode(&out, cp);
        if (!upper && !U16_PROP(Case_Ignorable, cp)) after_cased = U16_PROP(Cased, cp);
    }
    return buf_take(&out);
}

char *pl_unicode_lower(const char *s) { return u16_case(s, 0); }
char *pl_unicode_upper(const char *s) { return u16_case(s, 1); }

/* Unicode 3.12: Hangul syllable arithmetic; other canonical pairs are table driven. */
enum { U16_S = 0xAC00, U16_L = 0x1100, U16_V = 0x1161, U16_T = 0x11A7,
       U16_TN = 28, U16_VN = 21, U16_LN = 19, U16_SN = U16_LN * U16_VN * U16_TN };

static uint32_t u16_compose(uint32_t a, uint32_t b) {
    if (a - U16_L < U16_LN && b - U16_V < U16_VN)
        return U16_S + ((a - U16_L) * U16_VN + b - U16_V) * U16_TN;
    if (a - U16_S < U16_SN && (a - U16_S) % U16_TN == 0 && b > U16_T && b - U16_T < U16_TN)
        return a + b - U16_T;
    size_t lo = 0, hi = U16_LEN(u16_pairs);
    while (lo < hi) {
        size_t mid = lo + (hi - lo) / 2;
        const uint32_t *row = u16_pairs[mid];
        if (a == row[0] && b == row[1]) return row[2];
        if (a > row[0] || (a == row[0] && b > row[1])) lo = mid + 1;
        else hi = mid;
    }
    return 0;
}

/* Stable counting sort within each out-of-order run, including leading marks.
 * Long sequences of combining marks must not turn normalization quadratic. */
static void u16_order(uint32_t *cp, size_t n) {
    uint32_t *scratch = NULL;
    size_t capacity = 0;
    for (size_t start = 0; start < n;) {
        size_t end = start;
        unsigned prev = 0, cls;
        int ordered = 1;
        while (end < n && (cls = U16_PROP(ccc, cp[end])) != 0) {
            if (cls < prev) ordered = 0;
            prev = cls;
            ++end;
        }
        if (!ordered) {
            size_t pos[256] = {0}, offset = 0;
            for (size_t i = start; i < end; ++i) ++pos[U16_PROP(ccc, cp[i])];
            for (int i = 0; i < 256; ++i) {
                size_t count = pos[i];
                pos[i] = offset;
                offset += count;
            }
            if (capacity < end - start) {
                capacity = end - start;
                scratch = (uint32_t *)pl_alloc_text(capacity * sizeof(*cp));
            }
            for (size_t i = start; i < end; ++i) scratch[pos[U16_PROP(ccc, cp[i])]++] = cp[i];
            memcpy(cp + start, scratch, (end - start) * sizeof(*cp));
        }
        start = end + 1;
    }
}

char *pl_unicode_nfc(const char *text) {
    const char *s = nz(text);
    Buf decomposed = {0}, out = {0};
    while (*s) {
        uint32_t cp = decode(&s);
        if (cp - U16_S < U16_SN) {
            uint32_t lv = (cp - U16_S) / U16_TN, t = (cp - U16_S) % U16_TN;
            uint32_t parts[] = {U16_L + lv / U16_VN, U16_V + lv % U16_VN, U16_T + t};
            buf_put(&decomposed, (const char *)parts, (t ? 3 : 2) * sizeof(cp));
        } else {
            uint32_t mapping = U16_MAP(decompose, cp);
            if (mapping) buf_put(&decomposed, (const char *)(u16_pool + (mapping >> 8)), (mapping & 255) * sizeof(cp));
            else buf_put(&decomposed, (const char *)&cp, sizeof(cp));
        }
    }
    uint32_t *cp = (uint32_t *)decomposed.p;
    size_t n = decomposed.n / sizeof(*cp), used = 0, starter = SIZE_MAX;
    u16_order(cp, n);
    unsigned last = 0;
    for (size_t i = 0; i < n; ++i) {
        unsigned cls = U16_PROP(ccc, cp[i]);
        if (starter != SIZE_MAX && (!last || last < cls)) {
            uint32_t pair = u16_compose(cp[starter], cp[i]);
            if (pair) {
                cp[starter] = pair;
                continue;
            }
        }
        if (!cls) starter = used;
        cp[used++] = cp[i];
        last = cls;
    }
    for (size_t i = 0; i < used; ++i) encode(&out, cp[i]);
    return buf_take(&out);
}

static int u16_control(unsigned g) {
    return g == U16_GCB_CR || g == U16_GCB_LF || g == U16_GCB_Control;
}

/* Extended grapheme clusters, UAX #29. */
static int u16_break(unsigned a, unsigned b, int linked, int emoji, int odd_ri) {
    if (a == U16_GCB_CR && b == U16_GCB_LF) return 0;
    if (u16_control(a) || u16_control(b)) return 1;
    if (a == U16_GCB_L && (b == U16_GCB_L || b == U16_GCB_V || b == U16_GCB_LV || b == U16_GCB_LVT)) return 0;
    if ((a == U16_GCB_LV || a == U16_GCB_V) && (b == U16_GCB_V || b == U16_GCB_T)) return 0;
    if ((a == U16_GCB_LVT || a == U16_GCB_T) && b == U16_GCB_T) return 0;
    if (b == U16_GCB_Extend || b == U16_GCB_ZWJ || b == U16_GCB_SpacingMark || a == U16_GCB_Prepend) return 0;
    return !(linked || emoji || (odd_ri && b == U16_GCB_Regional_Indicator));
}

int64_t pl_unicode_grapheme_count(const char *text) {
    const char *s = nz(text);
    int64_t count = 0;
    unsigned prev = 0;
    int indic = 0, pict_extend = 0, pict_zwj = 0, odd_ri = 0;
    while (*s) {
        uint32_t cp = decode(&s);
        unsigned g = U16_PROP(GCB, cp), inc = U16_PROP(InCB, cp);
        int pict = U16_PROP(Extended_Pictographic, cp);
        if (!count || u16_break(prev, g, indic == 2 && inc == U16_InCB_Consonant, pict_zwj && pict, odd_ri)) ++count;
        if (inc == U16_InCB_Consonant) indic = 1;
        else if (inc == U16_InCB_Linker && indic) indic = 2;
        else if (inc != U16_InCB_Extend) indic = 0;
        pict_zwj = pict_extend && g == U16_GCB_ZWJ;
        pict_extend = pict || (pict_extend && g == U16_GCB_Extend);
        odd_ri = g == U16_GCB_Regional_Indicator && !odd_ri;
        prev = g;
    }
    return count;
}
