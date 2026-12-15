/* Texts: UTF-8, letter case for supported Latin and Cyrillic characters, searching, splitting, joining. */
#include <stdio.h>
#include <string.h>

#define GC_THREADS
#include <gc.h>

#include "plain_rt.h"

/* ── UTF-8 ── */

static uint32_t decode(const char **ps) {
    const unsigned char *s = (const unsigned char *)*ps;
    uint32_t c = s[0];
    int n = c < 0x80 ? 1 : c < 0xE0 ? 2 : c < 0xF0 ? 3 : 4;
    if (n > 1) {
        c &= 0xFF >> (n + 1);
        for (int i = 1; i < n; i++) {
            if ((s[i] & 0xC0) != 0x80) {
                *ps += 1;
                return 0xFFFD;
            }
            c = (c << 6) | (s[i] & 0x3F);
        }
    }
    *ps += n;
    return c;
}

static void encode(Buf *b, uint32_t cp) {
    if (cp < 0x80) buf_putc(b, (char)cp);
    else if (cp < 0x800) buf_putc(b, (char)(0xC0 | cp >> 6)), buf_putc(b, (char)(0x80 | (cp & 63)));
    else if (cp < 0x10000)
        buf_putc(b, (char)(0xE0 | cp >> 12)), buf_putc(b, (char)(0x80 | (cp >> 6 & 63))),
            buf_putc(b, (char)(0x80 | (cp & 63)));
    else
        buf_putc(b, (char)(0xF0 | cp >> 18)), buf_putc(b, (char)(0x80 | (cp >> 12 & 63))),
            buf_putc(b, (char)(0x80 | (cp >> 6 & 63))), buf_putc(b, (char)(0x80 | (cp & 63)));
}

#include "unicode16.h"

/* Upper -> lower pairs beyond the regular ranges: extended Cyrillic pairs. Same table as plainc/values.py. */
static const uint32_t extended_case_pairs[][2] = {{0x492, 0x493}, {0x49A, 0x49B}, {0x4A2, 0x4A3}, {0x4AE, 0x4AF},
                                     {0x4B0, 0x4B1}, {0x4BA, 0x4BB}, {0x4D8, 0x4D9}, {0x4E8, 0x4E9}};

static uint32_t to_lower(uint32_t c) {
    if (c >= 0x41 && c <= 0x5A) return c + 32;
    if (c >= 0xC0 && c <= 0xDE && c != 0xD7) return c + 32;
    if (c >= 0x410 && c <= 0x42F) return c + 32;
    if (c >= 0x400 && c <= 0x40F) return c + 80;
    for (size_t i = 0; i < sizeof extended_case_pairs / sizeof extended_case_pairs[0]; i++)
        if (c == extended_case_pairs[i][0]) return extended_case_pairs[i][1];
    return c;
}

static uint32_t to_upper(uint32_t c) {
    if (c >= 0x61 && c <= 0x7A) return c - 32;
    if (c >= 0xE0 && c <= 0xFE && c != 0xF7) return c - 32;
    if (c >= 0x430 && c <= 0x44F) return c - 32;
    if (c >= 0x450 && c <= 0x45F) return c - 80;
    for (size_t i = 0; i < sizeof extended_case_pairs / sizeof extended_case_pairs[0]; i++)
        if (c == extended_case_pairs[i][1]) return extended_case_pairs[i][0];
    return c;
}

static char *map_case(const char *s, uint32_t (*f)(uint32_t)) {
    Buf b = {0};
    s = nz(s);
    while (*s) encode(&b, f(decode(&s)));
    return buf_take(&b);
}

char *pl_lower(const char *s) { return map_case(s, to_lower); }
char *pl_upper(const char *s) { return map_case(s, to_upper); }

/* a value in an address: every byte but letters, digits and -._~ written as %XX */
char *pl_path_part(const char *s) {
    Buf b = {0};
    buf_puts(&b, "");
    for (const unsigned char *p = (const unsigned char *)nz(s); *p; p++) {
        if ((*p >= '0' && *p <= '9') || (*p >= 'a' && *p <= 'z') || (*p >= 'A' && *p <= 'Z') || *p == '-' || *p == '.' ||
            *p == '_' || *p == '~')
            buf_put(&b, (const char *)p, 1);
        else {
            char hex[4];
            snprintf(hex, sizeof hex, "%%%02X", *p);
            buf_puts(&b, hex);
        }
    }
    return buf_take(&b);
}

int64_t pl_text_len(const char *s) {
    int64_t n = 0;
    s = nz(s);
    while (*s) decode(&s), n++;
    return n;
}

static List *letters(const char *s) {
    List *l = pl_list_new();
    s = nz(s);
    while (*s) {
        const char *start = s;
        decode(&s);
        char *p = pl_alloc_text(s - start + 1);
        memcpy(p, start, s - start);
        p[s - start] = 0;
        pl_list_add(l, (int64_t)(intptr_t)p);
    }
    return l;
}

List *pl_letters(const char *s) { return letters(s); }

char *pl_text_char(const char *s, int64_t i) {
    List *l = letters(s);
    if (i == -1) {
        if (!l->len) pl_fail_kind("text", "There is no last letter: the text is empty.");
        i = l->len;
    }
    if (i < 1 || i > l->len)
        pl_fail_kind("text", "There is no letter %lld: the text has %lld letter%s.", (long long)i, (long long)l->len,
                l->len == 1 ? "" : "s");
    return (char *)(intptr_t)l->items[i - 1];
}

char *pl_text_slice(const char *s, int64_t a, int64_t b) {
    List *l = letters(s);
    if (a < 1) a = 1;
    if (b > l->len) b = l->len;
    Buf out = {0};
    for (int64_t i = a; i <= b; i++) buf_puts(&out, (const char *)(intptr_t)l->items[i - 1]);
    return buf_take(&out);
}

/* ── comparing and searching ── */

int32_t pl_text_cmp(const char *a, const char *b) { return strcmp(nz(a), nz(b)); }

static int is_space(char c) { return c == ' ' || c == '\t' || c == '\r' || c == '\n'; }

char *pl_trim(const char *s) {
    s = nz(s);
    while (is_space(*s)) s++;
    size_t n = strlen(s);
    while (n && is_space(s[n - 1])) n--;
    char *p = pl_alloc_text(n + 1);
    memcpy(p, s, n);
    p[n] = 0;
    return p;
}

/* equal ignoring letter case and surrounding spaces: how "when someone sends" matches */
int32_t pl_text_same(const char *a, const char *b) { return strcmp(pl_lower(pl_trim(a)), pl_lower(pl_trim(b))) == 0; }

int32_t pl_contains(const char *h, const char *n) { return strstr(pl_lower(h), pl_lower(n)) != NULL; }

int32_t pl_starts(const char *h, const char *n) {
    char *ln = pl_lower(n);
    return strncmp(pl_lower(h), ln, strlen(ln)) == 0;
}

char *pl_text_glue(const char *a, const char *b) {
    Buf out = {0};
    buf_puts(&out, a);
    buf_puts(&out, b);
    return buf_take(&out);
}

/* "add X to t" where t is a variable: the text grows in place, like a string builder, as long as nothing
   else holds it. A text that is copied anywhere (another variable, a list, a call) is marked shared first
   by pl_text_share, and the next append makes a fresh copy. Texts that grow this way carry a header. */
typedef struct {
    uint64_t magic;
    int64_t len, cap, shared;
} Growing;

#define GROWING 0x506c61696e477277ull

static Growing *growing(const char *s) {
    if (!s) return NULL;
    char *base = GC_base((void *)s);
    if (!base || base + sizeof(Growing) != s) return NULL;
    Growing *g = (Growing *)base;
    return g->magic == GROWING ? g : NULL;
}

void pl_text_share(const char *s) {
    Growing *g = growing(s);
    if (g) g->shared = 1;
}

char *pl_text_append(const char *a, const char *b) {
    a = nz(a), b = nz(b);
    Growing *g = growing(a);
    size_t nb = strlen(b);
    if (g && !g->shared && g->len + (int64_t)nb < g->cap) {
        memmove((char *)a + g->len, b, nb + 1);
        g->len += nb;
        return (char *)a;
    }
    size_t na = g ? (size_t)g->len : strlen(a);
    size_t cap = (na + nb + 1) * 2;
    if (cap < 64) cap = 64;
    Growing *n = GC_MALLOC_ATOMIC(sizeof(Growing) + cap);
    if (!n) pl_fail("Out of memory.");
    n->magic = GROWING, n->len = na + nb, n->cap = cap, n->shared = 0;
    char *d = (char *)(n + 1);
    memcpy(d, a, na);
    memcpy(d + na, b, nb + 1);
    return d;
}

char *pl_replace(const char *s, const char *a, const char *b) {
    s = nz(s), a = nz(a);
    size_t n = strlen(a);
    if (!n) return pl_strdup(s);
    Buf out = {0};
    const char *hit;
    while ((hit = strstr(s, a))) {
        buf_put(&out, s, hit - s);
        buf_puts(&out, b);
        s = hit + n;
    }
    buf_puts(&out, s);
    return buf_take(&out);
}

int64_t pl_code(const char *s) {
    s = nz(s);
    if (!*s) pl_fail_kind("text", "There is no letter to take the code of: the text is empty.");
    return decode(&s);
}

char *pl_char(int64_t code) {
    if (code < 0 || code > 0x10FFFF || (code >= 0xD800 && code <= 0xDFFF))
        pl_fail_kind("text", "There is no letter with code %lld.", (long long)code);
    Buf b = {0};
    encode(&b, (uint32_t)code);
    return buf_take(&b);
}

/* where needle starts in text, counted in letters from 1; 0 if it is not there */
int64_t pl_position(const char *needle, const char *text) {
    text = nz(text);
    const char *hit = strstr(text, nz(needle));
    if (!hit) return 0;
    int64_t n = 1;
    while (text < hit) decode(&text), n++;
    return n;
}

char *pl_pad(const char *s, int64_t width, int32_t left) {
    int64_t n = pl_text_len(s);
    Buf b = {0};
    if (!left) buf_puts(&b, s);
    for (int64_t i = n; i < width; i++) buf_putc(&b, ' ');
    if (left) buf_puts(&b, s);
    return buf_take(&b);
}

char *pl_repeat_text(const char *s, int64_t n) {
    Buf b = {0};
    for (int64_t i = 0; i < n; i++) buf_puts(&b, s);
    return buf_take(&b);
}

char *pl_decimals(double x, int64_t places) {
    char tmp[512];
    snprintf(tmp, sizeof tmp, "%.*f", (int)(places < 0 ? 0 : places > 20 ? 20 : places), x);
    return pl_strdup(tmp);
}

/* 12.0 -> 12, -0 -> 0 */
static void plain_number(char *t) {
    size_t n = strlen(t);
    if (n >= 2 && !strcmp(t + n - 2, ".0")) t[n - 2] = 0;
    if (!strcmp(t, "-0")) strcpy(t, "0");
}

/* the digits a text starts with, in groups of three: 1234567.5 -> 1,234,567.5, also money (values.py: group_digits) */
char *pl_group_digits(const char *t) {
    Buf b = {0};
    buf_puts(&b, "");
    if (*t == '-') buf_putc(&b, *t++);
    size_t digits = 0;
    while (t[digits] >= '0' && t[digits] <= '9') digits++;
    if (digits == 0 || t[digits] == 'e') {      /* inf, 1e+15 */
        buf_puts(&b, t);
        return buf_take(&b);
    }
    for (size_t i = 0; i < digits; i++) {
        if (i > 0 && (digits - i) % 3 == 0) buf_putc(&b, ',');
        buf_putc(&b, t[i]);
    }
    buf_puts(&b, t + digits);
    return buf_take(&b);
}

/* x with thousands separators (0), as bytes (1), as a percent (2), in compact form (3); a whole number comes in n
   (values.py: number_format, the same text) */
char *pl_format_number(double x, int64_t n, int32_t whole, int32_t mode) {
    char tmp[128], out[256];
    if (mode == 0) {
        if (whole) snprintf(tmp, sizeof tmp, "%lld", (long long)n);
        else pl_format_float(tmp, sizeof tmp, x);
        return pl_group_digits(tmp);
    }
    double v = whole ? (double)n : x;
    if (mode == 2) {
        snprintf(out, sizeof out, "%.1f", v * 100);
        plain_number(out);
        strcat(out, "%");
        return pl_strdup(out);
    }
    static const char *bytes[] = {"B", "KB", "MB", "GB", "TB", "PB"}, *short_[] = {"", "K", "M", "B", "T"};
    const char **units = mode == 1 ? bytes : short_;
    int last = mode == 1 ? 5 : 4, i = 0;
    double step = mode == 1 ? 1024 : 1000;
    while ((v < 0 ? -v : v) >= step && i < last) {
        v /= step;
        i++;
    }
    snprintf(out, sizeof out, i == 0 && (whole || mode == 1) ? "%.0f" : "%.1f", v);
    plain_number(out);
    if (mode == 1) strcat(out, " ");
    strcat(out, units[i]);
    return pl_strdup(out);
}

/* ── splitting and joining ── */

static void add_text(List *l, const char *s, size_t n) {
    char *p = pl_alloc_text(n + 1);
    memcpy(p, s, n);
    p[n] = 0;
    pl_list_add(l, (int64_t)(intptr_t)p);
}

List *pl_split(const char *s, const char *sep) {
    s = nz(s), sep = nz(sep);
    size_t n = strlen(sep);
    if (!n) pl_fail_kind("text", "I can't split by an empty text.");
    List *l = pl_list_new();
    const char *hit;
    while ((hit = strstr(s, sep))) {
        add_text(l, s, hit - s);
        s = hit + n;
    }
    add_text(l, s, strlen(s));
    return l;
}

List *pl_words(const char *s) {
    List *l = pl_list_new();
    s = nz(s);
    while (*s) {
        while (is_space(*s)) s++;
        const char *start = s;
        while (*s && !is_space(*s)) s++;
        if (s > start) add_text(l, start, s - start);
    }
    return l;
}

List *pl_lines(const char *s) {
    List *l = pl_list_new();
    s = nz(s);
    while (*s) {
        const char *end = strchr(s, '\n');
        size_t n = end ? (size_t)(end - s) : strlen(s);
        add_text(l, s, n && s[n - 1] == '\r' ? n - 1 : n);
        if (!end) break;
        s = end + 1;
    }
    return l;
}

char *pl_join(List *l, const char *desc, const char *sep) {
    Buf out = {0};
    for (int64_t i = 0; l && i < l->len; i++) {
        if (i) buf_puts(&out, sep);
        pl_format(&out, l->items[i], desc);
    }
    return buf_take(&out);
}


/* ── pages: "a page titled ... with ...", built from parts; every text in them is escaped (values.py) ── */

static const char *page_style = ":root{color-scheme:light dark;--fg:#1d1d1f;--bg:#fff;--soft:#f2f2f5;--accent:#2a5bd7}@media(prefers-color-scheme:dark){:root{--fg:#ececf0;--bg:#16161a;--soft:#25252b;--accent:#7aa2ff}}*{box-sizing:border-box}body{margin:0 auto;max-width:42rem;padding:1.25rem;font:1.05rem/1.55 system-ui,-apple-system,sans-serif;color:var(--fg);background:var(--bg)}h1{font-size:1.6rem;line-height:1.25;margin:.5rem 0 1rem}a{color:var(--accent)}form{display:grid;gap:.75rem;margin:1rem 0}label{display:grid;gap:.25rem;font-weight:600}input{font:inherit;padding:.6rem .7rem;border:1px solid #8888;border-radius:.5rem;background:var(--soft);color:inherit}button{font:inherit;font-weight:600;padding:.65rem 1rem;border:0;border-radius:.5rem;background:var(--accent);color:#fff;cursor:pointer}ul{padding-left:1.2rem}li{margin:.3rem 0}";

char *pl_html(const char *s);

const char *(*pl_page_nonce)(void);

char *pl_ui_page(const char *title, const char *body) {
    Buf b = {0};
    buf_puts(&b, "<!doctype html><html><head><meta charset=\"utf-8\">"
                 "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\"><title>");
    buf_puts(&b, pl_html(title));
    buf_puts(&b, "</title><link rel=\"manifest\" href=\"/manifest.webmanifest\">"
                 "<link rel=\"icon\" href=\"/icon.svg\"><meta name=\"theme-color\" content=\"#2a5bd7\"><style");
    const char *nonce = pl_page_nonce ? pl_page_nonce() : "";
    if (*nonce) {
        buf_puts(&b, " nonce=\"");
        buf_puts(&b, nonce);
        buf_putc(&b, '"');
    }
    buf_putc(&b, '>');
    buf_puts(&b, page_style);
    buf_puts(&b, "</style></head><body>");
    buf_puts(&b, nz(body));
    buf_puts(&b, "</body></html>");
    return buf_take(&b);
}

/* kind: 0 heading, 1 paragraph, 2 button, 3 text field, 4 password field, 5 link (b: where it goes) */
char *pl_ui_part(int32_t kind, const char *a, const char *b) {
    static const char *open[] = {"<h1>", "<p>", "<button type=\"submit\">", "<label>", "<label>", "<a href=\""};
    Buf o = {0};
    char *x = pl_html(a);
    buf_puts(&o, open[kind]);
    if (kind == 5) {
        buf_puts(&o, pl_html(b));
        buf_puts(&o, "\">");
    }
    buf_puts(&o, x);
    if (kind == 3 || kind == 4) {
        buf_puts(&o, "<input name=\"");
        buf_puts(&o, x);
        buf_puts(&o, kind == 3 ? "\" type=\"text\"></label>" : "\" type=\"password\"></label>");
    } else {
        static const char *close[] = {"</h1>", "</p>", "</button>", "", "", "</a>"};
        buf_puts(&o, close[kind]);
    }
    return buf_take(&o);
}

char *pl_ui_list(List *l, const char *desc) {
    Buf o = {0};
    buf_puts(&o, "<ul>");
    for (int64_t i = 0; l && i < l->len; i++) {
        Buf item = {0};
        buf_puts(&item, "");
        pl_format(&item, l->items[i], desc);
        buf_puts(&o, "<li>");
        buf_puts(&o, pl_html(item.p));
        buf_puts(&o, "</li>");
    }
    buf_puts(&o, "</ul>");
    return buf_take(&o);
}

const char *(*pl_form_token)(void);

char *pl_ui_form(const char *where, const char *body) {
    Buf o = {0};
    buf_puts(&o, "<form method=\"post\" action=\"");
    buf_puts(&o, pl_html(where));
    buf_puts(&o, "\">");
    const char *token = pl_form_token ? pl_form_token() : "";
    if (*token) {
        buf_puts(&o, "<input type=\"hidden\" name=\"_csrf\" value=\"");
        buf_puts(&o, token);
        buf_puts(&o, "\">");
    }
    buf_puts(&o, nz(body));
    buf_puts(&o, "</form>");
    return buf_take(&o);
}
