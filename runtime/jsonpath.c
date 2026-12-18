/* JSON of a shape nobody declared: the text at the path "user.name" in data. The JSON is scanned where it lies
 * (no tree is built), so a part of it is given back exactly as it is written. plainc/values.py scans the same
 * way: the first of two equal keys is found, items count from 1, and the same messages are given. */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "plain_rt.h"

#define MAX_DEPTH 500

enum { W_TEXT, W_INT, W_FLOAT, W_BOOL, W_JSON, W_ITEMS, W_KEYS, W_SHAPE, W_TEXTS, W_INTS, W_FLOATS };

static _Thread_local int deep;

static size_t ws(const char *s, size_t i) {
    while (s[i] == ' ' || s[i] == '\t' || s[i] == '\n' || s[i] == '\r') i++;
    return i;
}

static int digit(char c) { return c >= '0' && c <= '9'; }

static int hex(char c) { return digit(c) || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F'); }

/* the end of the string that starts at s[i] == '"', or 0 */
static size_t scan_string(const char *s, size_t i) {
    for (i++;; i++) {
        unsigned char c = (unsigned char)s[i];
        if (c == '"') return i + 1;
        if (c < 0x20) return 0;
        if (c == '\\') {
            char e = s[++i];
            if (e == 'u') {
                for (int k = 1; k <= 4; k++)
                    if (!hex(s[i + k])) return 0;
                i += 4;
            } else if (!strchr("\"\\/bfnrt", e) || !e) return 0;
        }
    }
}

static size_t scan_number(const char *s, size_t i) {
    if (s[i] == '-') i++;
    if (s[i] == '0') i++;
    else if (s[i] >= '1' && s[i] <= '9')
        while (digit(s[i])) i++;
    else return 0;
    if (s[i] == '.') {
        if (!digit(s[++i])) return 0;
        while (digit(s[i])) i++;
    }
    if (s[i] == 'e' || s[i] == 'E') {
        i++;
        if (s[i] == '+' || s[i] == '-') i++;
        if (!digit(s[i])) return 0;
        while (digit(s[i])) i++;
    }
    return i;
}

/* the end of the value that starts at s[i] (no spaces before it), or 0 */
static size_t scan(const char *s, size_t i, int depth) {
    char c = s[i];
    if (c == '"') return scan_string(s, i);
    if (c == '-' || digit(c)) return scan_number(s, i);
    if (!strncmp(s + i, "true", 4)) return i + 4;
    if (!strncmp(s + i, "false", 5)) return i + 5;
    if (!strncmp(s + i, "null", 4)) return i + 4;
    if (c != '[' && c != '{') return 0;
    if (depth >= MAX_DEPTH) {
        deep = 1;
        return 0;
    }
    char close = c == '[' ? ']' : '}';
    i = ws(s, i + 1);
    if (s[i] == close) return i + 1;
    for (;;) {
        if (c == '{') {
            if (s[i] != '"' || !(i = scan_string(s, i))) return 0;
            i = ws(s, i);
            if (s[i] != ':') return 0;
            i = ws(s, i + 1);
        }
        if (!(i = scan(s, i, depth + 1))) return 0;
        i = ws(s, i);
        if (s[i] == close) return i + 1;
        if (s[i] != ',') return 0;
        i = ws(s, i + 1);
    }
}

static void put_utf8(Buf *b, uint32_t c) {
    char t[4];
    int n;
    if (c < 0x80) t[0] = (char)c, n = 1;
    else if (c < 0x800) t[0] = (char)(0xC0 | (c >> 6)), t[1] = (char)(0x80 | (c & 0x3F)), n = 2;
    else if (c < 0x10000) t[0] = (char)(0xE0 | (c >> 12)), t[1] = (char)(0x80 | ((c >> 6) & 0x3F)), t[2] = (char)(0x80 | (c & 0x3F)), n = 3;
    else
        t[0] = (char)(0xF0 | (c >> 18)), t[1] = (char)(0x80 | ((c >> 12) & 0x3F)), t[2] = (char)(0x80 | ((c >> 6) & 0x3F)),
        t[3] = (char)(0x80 | (c & 0x3F)), n = 4;
    buf_put(b, t, (size_t)n);
}

static uint32_t hex4(const char *s) { return (uint32_t)strtoul((char[]){s[0], s[1], s[2], s[3], 0}, NULL, 16); }

/* the text of a JSON string that starts at s[i] (already checked); a lone half of a pair becomes U+FFFD */
static char *decode(const char *s, size_t i, size_t *length) {
    Buf b = {0};
    buf_puts(&b, "");
    for (i++; s[i] != '"'; i++) {
        if (s[i] != '\\') {
            buf_putc(&b, s[i]);
            continue;
        }
        char e = s[++i];
        if (e != 'u') {
            buf_putc(&b, e == 'b' ? '\b' : e == 'f' ? '\f' : e == 'n' ? '\n' : e == 'r' ? '\r' : e == 't' ? '\t' : e);
            continue;
        }
        uint32_t c = hex4(s + i + 1);
        i += 4;
        if (c >= 0xD800 && c <= 0xDBFF && s[i + 1] == '\\' && s[i + 2] == 'u') {
            uint32_t lo = hex4(s + i + 3);
            if (lo >= 0xDC00 && lo <= 0xDFFF) {
                c = 0x10000 + ((c - 0xD800) << 10) + (lo - 0xDC00);
                i += 6;
            }
        }
        if (c >= 0xD800 && c <= 0xDFFF) c = 0xFFFD;
        put_utf8(&b, c);
    }
    if (length) *length = b.n;
    return buf_take(&b);
}

static const char *shape_of(const char *s, size_t i) {
    switch (s[i]) {
    case '{': return "object";
    case '[': return "list";
    case '"': return "text";
    case 't': case 'f': return "yes/no";
    case 'n': return "nothing";
    }
    return "number";
}

static const char *shape_words(const char *shape) {
    if (!strcmp(shape, "object")) return "an object";
    if (!strcmp(shape, "list")) return "a list";
    if (!strcmp(shape, "number")) return "a number";
    return shape;
}

static char *slice(const char *s, size_t a, size_t b) {
    char *out = pl_alloc_text(b - a + 1);
    memcpy(out, s + a, b - a);
    out[b - a] = 0;
    return out;
}

/* the start of the value at the path, or -1 */
static long find(const char *s, const char *path) {
    size_t i = ws(s, 0);
    const char *p = path;
    if (*p) for (;;) {
        const char *dot = strchr(p, '.');
        size_t len = dot ? (size_t)(dot - p) : strlen(p);
        char *seg = slice(p, 0, len);
        p += len + (dot != NULL);
        int is_index = len > 0;
        for (size_t k = 0; k < len; k++)
            if (!digit(seg[k])) is_index = 0;
        if (s[i] == '{') {
            i = ws(s, i + 1);
            long found = -1;
            while (s[i] != '}') {
                size_t key = i;
                i = ws(s, scan_string(s, i));
                i = ws(s, i + 1);
                size_t key_length;
                const char *decoded = decode(s, key, &key_length);
                if (key_length == len && !memcmp(decoded, seg, len)) {
                    found = (long)i;
                    break;
                }
                i = ws(s, scan(s, i, 0));
                if (s[i] == ',') i = ws(s, i + 1);
            }
            if (found < 0) return -1;
            i = (size_t)found;
        } else if (s[i] == '[' && is_index && len <= 9) {
            long want = atol(seg), k = 1;
            i = ws(s, i + 1);
            if (s[i] == ']' || want < 1) return -1;
            while (k < want) {
                i = ws(s, scan(s, i, 0));
                if (s[i] == ']') return -1;
                i = ws(s, i + 1), k++;
            }
        } else return -1;
        if (!dot) break;
    }
    return (long)i;
}

static int whole(const char *s, size_t a, size_t b, int64_t *out) {
    size_t i = a + (s[a] == '-');
    if (b - i > 19) return 0;
    for (size_t k = i; k < b; k++)
        if (!digit(s[k])) return 0;
    uint64_t v = 0;
    for (size_t k = i; k < b; k++) v = v * 10 + (uint64_t)(s[k] - '0');
    if (b - i == 19 && strncmp(s + i, s[a] == '-' ? "9223372036854775808" : "9223372036854775807", 19) > 0) return 0;
    *out = s[a] == '-' ? (int64_t)(0 - v) : (int64_t)v;
    return 1;
}

static int64_t one(const char *s, size_t i, int want, const char *path, long item) {
    size_t end = scan(s, i, 0);
    const char *shape = shape_of(s, i);
    const char *need = want == W_TEXT ? "text" : want == W_INT ? "a whole number" : want == W_FLOAT ? "a number" : "yes/no";
    char where[64] = "";
    if (item) snprintf(where, sizeof where, "item %ld of ", item);
    if (want == W_INT && !strcmp(shape, "number")) {
        int64_t v;
        if (whole(s, i, end, &v)) return v;
        pl_fail_kind("json", "At %s\"%s\" there is %s, which is not a whole number.", where, path, slice(s, i, end));
    }
    int ok = !strcmp(shape, want == W_TEXT ? "text" : want == W_BOOL ? "yes/no" : "number");
    if (!ok) pl_fail_kind("json", "At %s\"%s\" there is %s, not %s.", where, path, shape_words(shape), need);
    if (want == W_TEXT) return (int64_t)(intptr_t)decode(s, i, NULL);
    if (want == W_BOOL) return s[i] == 't';
    double x = strtod(slice(s, i, end), NULL);
    int64_t bits;
    memcpy(&bits, &x, sizeof bits);
    return bits;
}

static int64_t json_at(const char *data, const char *path, int want) {
    const char *s = nz(data);
    path = nz(path);
    deep = 0;
    size_t start = ws(s, 0), end = scan(s, start, 0);
    if (end) end = ws(s, end);
    if (!end || s[end]) {
        if (deep) pl_fail_kind("json", "The JSON is nested more than %d deep.", MAX_DEPTH);
        pl_fail_kind("json", "The text is not valid JSON.");
    }
    long at = find(s, path);
    if (want == W_SHAPE) return (int64_t)(intptr_t)(at < 0 ? "missing" : shape_of(s, (size_t)at));
    if (at < 0) pl_fail_kind("json", "There is nothing at \"%s\" in this JSON.", path);
    size_t i = (size_t)at;
    if (want == W_JSON) return (int64_t)(intptr_t)slice(s, i, scan(s, i, 0));
    if (want <= W_BOOL) return one(s, i, want, path, 0);
    if (want == W_KEYS) {
        if (s[i] != '{') pl_fail_kind("json", "At \"%s\" there is %s, not an object.", path, shape_words(shape_of(s, i)));
        List *out = pl_list_of("s");
        i = ws(s, i + 1);
        while (s[i] != '}') {
            pl_list_add(out, (int64_t)(intptr_t)decode(s, i, NULL));
            i = ws(s, ws(s, scan_string(s, i)) + 1);
            i = ws(s, scan(s, i, 0));
            if (s[i] == ',') i = ws(s, i + 1);
        }
        return (int64_t)(intptr_t)out;
    }
    if (s[i] != '[') pl_fail_kind("json", "At \"%s\" there is %s, not a list.", path, shape_words(shape_of(s, i)));
    int each = want == W_TEXTS ? W_TEXT : want == W_INTS ? W_INT : want == W_FLOATS ? W_FLOAT : W_JSON;
    List *out = pl_list_of(each == W_INT ? "i" : each == W_FLOAT ? "f" : "s");
    i = ws(s, i + 1);
    for (long k = 1; s[i] != ']'; k++) {
        size_t e = scan(s, i, 0);
        pl_list_add(out, each == W_JSON ? (int64_t)(intptr_t)slice(s, i, e) : one(s, i, each, path, k));
        i = ws(s, e);
        if (s[i] == ',') i = ws(s, i + 1);
    }
    return (int64_t)(intptr_t)out;
}

char *pl_json_at_ptr(const char *data, const char *path, int32_t want) { return (char *)(intptr_t)json_at(data, path, want); }
int64_t pl_json_at_int(const char *data, const char *path) { return json_at(data, path, W_INT); }
double pl_json_at_float(const char *data, const char *path) {
    int64_t bits = json_at(data, path, W_FLOAT);
    double x;
    memcpy(&x, &bits, sizeof x);
    return x;
}
int32_t pl_json_at_bool(const char *data, const char *path) { return (int32_t)json_at(data, path, W_BOOL); }
