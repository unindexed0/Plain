#if defined(__linux__) && !defined(_GNU_SOURCE)
#define _GNU_SOURCE
#endif
/* Lists: 1-based positions, as in everyday speech. */
#include <stdlib.h>
#include <float.h>
#include <math.h>
#include <inttypes.h>
#include <string.h>

#include "plain_rt.h"
#include "plain_packet.h"

List *pl_list_new(void) {
    List *l = pl_alloc(sizeof *l);
    l->len = l->cap = 0;
    l->items = NULL;
    l->plain = 0;
    return l;
}

/* a new list; lists of numbers or yes/no values live in memory the GC does not scan */
List *pl_list_of(const char *item_desc) {
    List *l = pl_list_new();
    l->plain = *item_desc == 'i' || *item_desc == 'f' || *item_desc == 'b' || *item_desc == 'C';
    return l;
}

int64_t pl_list_len(List *l) { return l ? l->len : 0; }

void pl_list_add(List *l, int64_t v) {
    if (l->len == l->cap) {
        int64_t cap = l->cap ? l->cap * 2 : 8;
        int64_t *items = l->plain ? (int64_t *)pl_alloc_text(cap * sizeof *items) : pl_alloc(cap * sizeof *items);
        if (l->items) memcpy(items, l->items, l->len * sizeof *items);
        l->items = items;
        l->cap = cap;
    }
    l->items[l->len++] = v;
}

static int64_t position(List *l, int64_t i) {
    if (i == -1) {
        if (!l->len) pl_fail_kind("list", "There is no last item: the list is empty.");
        return l->len - 1;
    }
    if (i < 1 || i > l->len)
        pl_fail_kind("list", "There is no item %lld: the list has %lld item%s.", (long long)i, (long long)l->len,
                l->len == 1 ? "" : "s");
    return i - 1;
}

int64_t pl_list_get(List *l, int64_t i) { return l->items[position(l, i)]; }

/* the compiled code checks item numbers itself and calls this when one is out of range */
void pl_list_bad_index(List *l, int64_t i) {
    position(l, i);
    pl_fail_kind("list", "There is no item %lld.", (long long)i);
}
void pl_list_set(List *l, int64_t i, int64_t v) { l->items[position(l, i)] = v; }

void pl_list_remove_at(List *l, int64_t i) {
    int64_t p = position(l, i);
    memmove(l->items + p, l->items + p + 1, (l->len - p - 1) * sizeof *l->items);
    l->len--;
}

void pl_list_remove_value(List *l, int64_t v, const char *desc) {
    for (int64_t i = 0; i < l->len; i++)
        if (pl_slot_equal(l->items[i], v, *desc)) {
            pl_list_remove_at(l, i + 1);
            return;
        }
}

int32_t pl_list_contains(List *l, int64_t v, const char *desc) {
    for (int64_t i = 0; i < l->len; i++)
        if (pl_slot_equal(l->items[i], v, *desc)) return 1;
    return 0;
}

/* insertion sort keeps equal items in order, like Python's sort; merge for long lists */
static void merge_sort(int64_t *a, int64_t *tmp, int64_t n, char kind, int32_t descending) {
    if (n < 2) return;
    if (!descending && n <= 16) {
        for (int64_t i = 1; i < n; i++) {
            int64_t v = a[i], j = i;
            while (j > 0 && pl_slot_compare(a[j - 1], v, kind) > 0) a[j] = a[j - 1], j--;
            a[j] = v;
        }
        return;
    }
    int64_t h = n / 2;
    /* Keep descending comparisons in the same order as the position sort,
       including small runs and unordered decimal operands. */
    merge_sort(a, tmp, h, kind, descending);
    merge_sort(a + h, tmp, n - h, kind, descending);
    int64_t i = 0, j = h, k = 0;
    while (i < h && j < n) {
        int c = pl_slot_compare(a[j], a[i], kind);
        tmp[k++] = (descending ? c > 0 : c < 0) ? a[j++] : a[i++];
    }
    while (i < h) tmp[k++] = a[i++];
    while (j < n) tmp[k++] = a[j++];
    memcpy(a, tmp, n * sizeof *a);
}

/* stable sort of positions by their keys; descending keeps equal keys in their old order, like Python */
static _Thread_local const int64_t *sort_keys;
static _Thread_local char sort_kind;
static _Thread_local int sort_desc;

static int key_compare(int64_t a, int64_t b) {
    int c = pl_slot_compare(sort_keys[a], sort_keys[b], sort_kind);
    return sort_desc ? -c : c;
}

static void merge_positions(int64_t *a, int64_t *tmp, int64_t n) {
    if (n < 2) return;
    int64_t h = n / 2;
    merge_positions(a, tmp, h);
    merge_positions(a + h, tmp, n - h);
    int64_t i = 0, j = h, k = 0;
    while (i < h && j < n) tmp[k++] = key_compare(a[j], a[i]) < 0 ? a[j++] : a[i++];
    while (i < h) tmp[k++] = a[i++];
    while (j < n) tmp[k++] = a[j++];
    memcpy(a, tmp, n * sizeof *a);
}

void pl_list_sort_by(List *l, List *keys, const char *key_desc, int32_t descending) {
    int64_t n = l->len;
    if (n < 2) return;
    int64_t *pos = (int64_t *)pl_alloc_text(n * sizeof *pos), *tmp = (int64_t *)pl_alloc_text(n * sizeof *tmp);
    for (int64_t i = 0; i < n; i++) pos[i] = i;
    sort_keys = keys->items, sort_kind = *key_desc, sort_desc = descending;
    merge_positions(pos, tmp, n);
    int64_t *items = l->plain ? (int64_t *)pl_alloc_text(n * sizeof *items) : pl_alloc(n * sizeof *items);
    for (int64_t i = 0; i < n; i++) items[i] = l->items[pos[i]];
    memcpy(l->items, items, n * sizeof *items);
}

void pl_list_sort(List *l, const char *desc, int32_t descending) {
    if (l->len < 2) return;
    int64_t *tmp = l->plain ? (int64_t *)pl_alloc_text(l->len * sizeof *tmp) : pl_alloc(l->len * sizeof *tmp);
    merge_sort(l->items, tmp, l->len, *desc, descending);
}

int64_t pl_list_best(List *l, List *keys, const char *key_desc, int32_t largest) {
    if (!l->len) pl_fail_kind("list", "There is no %s item in an empty list.", largest ? "largest" : "smallest");
    int64_t best = 0;
    for (int64_t i = 1; i < l->len; i++) {
        int c = pl_slot_compare(keys->items[i], keys->items[best], *key_desc);
        if (largest ? c > 0 : c < 0) best = i;
    }
    return l->items[best];
}

void pl_list_reverse(List *l) {
    for (int64_t i = 0, j = l->len - 1; i < j; i++, j--) {
        int64_t t = l->items[i];
        l->items[i] = l->items[j];
        l->items[j] = t;
    }
}

List *pl_list_slice(List *l, int64_t a, int64_t b) {
    List *out = pl_list_new();
    out->plain = l->plain;
    if (a < 1) a = 1;
    if (b > l->len) b = l->len;
    if (a > b) return out;
    /* Bounds are clamped and the result owns its storage. Allocate once,
       preserving whether Boehm must scan the copied slots for references. */
    out->len = b - a + 1;
    out->cap = out->len < 8 ? 8 : out->len;
    size_t bytes = (size_t)out->cap * sizeof *out->items;
    out->items = out->plain ? (int64_t *)pl_alloc_text(bytes) : pl_alloc(bytes);
    memcpy(out->items, l->items + (a - 1), (size_t)out->len * sizeof *out->items);
    return out;
}

int64_t pl_random(int64_t lo, int64_t hi);

int64_t pl_list_random(List *l) {
    if (!l->len) pl_fail_kind("list", "I can't pick from an empty list.");
    return l->items[pl_random(0, l->len - 1)];
}

int64_t pl_list_sum_int(List *l) {
    uint64_t s = 0;
    for (int64_t i = 0; i < l->len; i++) s += (uint64_t)l->items[i];
    return (int64_t)s;
}

static double as_double(int64_t v, char kind) {
    if (kind == 'f') {
        double x;
        memcpy(&x, &v, sizeof x);
        return x;
    }
    return (double)v;
}

double pl_list_sum_float(List *l) {
    double s = 0;
    for (int64_t i = 0; i < l->len; i++) s += as_double(l->items[i], 'f');
    return s;
}

double pl_list_average(List *l, const char *desc) {
    if (!l->len) pl_fail_kind("list", "There is no average of an empty list.");
    double s = 0;
    for (int64_t i = 0; i < l->len; i++) s += as_double(l->items[i], *desc);
    return s / l->len;
}

int64_t pl_list_extreme(List *l, const char *desc, int32_t largest) {
    if (!l->len) pl_fail_kind("list", "There is no %s item in an empty list.", largest ? "largest" : "smallest");
    int64_t best = l->items[0];
    for (int64_t i = 1; i < l->len; i++) {
        int c = pl_slot_compare(l->items[i], best, *desc);
        if (largest ? c > 0 : c < 0) best = l->items[i];
    }
    return best;
}

/* Fixed-size byte values, distinct from lists and NUL-terminated text.
 * Published values are immutable: a write creates a replacement after checking it. */
typedef struct {
    int64_t len;
    unsigned char *data;
} ByteBuffer;

/* The caller initializes all n bytes before publishing the buffer. */
static ByteBuffer *buffer_allocate(int64_t n) {
    ByteBuffer *b = pl_alloc(sizeof *b);
    b->len = n;
    b->data = (unsigned char *)pl_alloc_text((size_t)n);
    return b;
}

ByteBuffer *pl_buffer_new(int64_t n) {
    if (n < 0 || n > 1048576) pl_fail_kind("buffer", "A byte buffer size must be from 0 to 1048576.");
    ByteBuffer *b = buffer_allocate(n);
    memset(b->data, 0, (size_t)n);
    return b;
}

static void buffer_bounds(const ByteBuffer *b, int64_t first, int64_t last) {
    if (!b || first < 1 || first > last || last > b->len)
        pl_fail_kind("buffer", "That position is outside the byte buffer.");
}

int64_t pl_buffer_get(const ByteBuffer *b, int64_t i) {
    buffer_bounds(b, i, i);
    return b->data[i - 1];
}

ByteBuffer *pl_buffer_slice(const ByteBuffer *b, int64_t first, int64_t last) {
    buffer_bounds(b, first, last);
    ByteBuffer *part = buffer_allocate(last - first + 1);
    memcpy(part->data, b->data + (first - 1), (size_t)part->len);
    return part;
}

ByteBuffer *pl_buffer_set(const ByteBuffer *b, int64_t i, int64_t value) {
    buffer_bounds(b, i, i);
    if (value < 0 || value > 255) pl_fail_kind("buffer", "A byte must be from 0 to 255.");
    ByteBuffer *copy = pl_buffer_slice(b, 1, b->len);
    copy->data[i - 1] = (unsigned char)value;
    return copy;
}

/* The encoded format is host-independent. Validate before indexing/copying. */
static int binary_field(const ByteBuffer *b, int64_t width, int64_t pos, const char *order, int floating) {
    if (width != 4 && width != 8 && (floating || (width != 1 && width != 2)))
        pl_fail_kind("buffer", "Unsupported binary field width.");
    int little = strcmp(order, "little") == 0;
    if (!little && strcmp(order, "big") != 0)
        pl_fail_kind("buffer", "Binary byte order must be \"big\" or \"little\".");
    if (pos < 1 || pos > b->len || width > b->len - pos + 1)
        pl_fail_kind("buffer", "Binary field at position %" PRId64 " needs %" PRId64 " bytes.", pos, width);
    return little;
}

static uint64_t binary_load(const ByteBuffer *b, int64_t width, int64_t pos, int little) {
    uint64_t bits = 0;
    for (int j = 0; j < width; j++)
        bits = (bits << 8) | b->data[pos - 1 + (little ? width - 1 - j : j)];
    return bits;
}

static ByteBuffer *binary_store(const ByteBuffer *b, int64_t width, int64_t pos, int little, uint64_t bits) {
    ByteBuffer *copy = pl_buffer_slice(b, 1, b->len);
    for (int j = 0; j < width; j++) {
        copy->data[pos - 1 + (little ? j : width - 1 - j)] = (unsigned char)(bits & UINT64_C(255));
        bits >>= 8;
    }
    return copy;
}

int64_t pl_buffer_read_int(const ByteBuffer *b, int64_t width, int64_t pos, const char *order) {
    int little = binary_field(b, width, pos, order, 0);
    uint64_t bits = binary_load(b, width, pos, little);
    if (bits >> (width * 8 - 1)) {
        if (width < 8) bits |= UINT64_MAX << (width * 8);
        return -1 - (int64_t)(~bits);
    }
    return (int64_t)bits;
}

ByteBuffer *pl_buffer_write_int(const ByteBuffer *b, int64_t width, int64_t pos, const char *order, int64_t val) {
    int little = binary_field(b, width, pos, order, 0);
    if (width < 8) {
        int64_t limit = INT64_C(1) << (width * 8 - 1);
        if (val < -limit || val >= limit) pl_fail_kind("buffer", "Binary integer does not fit its width.");
    }
    return binary_store(b, width, pos, little, (uint64_t)val);
}

double pl_buffer_read_float(const ByteBuffer *b, int64_t width, int64_t pos, const char *order) {
    int little = binary_field(b, width, pos, order, 1);
    uint64_t bits = binary_load(b, width, pos, little);
    double out;
    if (width == 4) {
        uint32_t narrow = (uint32_t)bits;
        if ((narrow & UINT32_C(0x7f800000)) == UINT32_C(0x7f800000))
            pl_fail_kind("buffer", "Binary decimal must be finite and fit its width.");
        float value;
        memcpy(&value, &narrow, sizeof value);
        out = value;
    } else {
        if ((bits & UINT64_C(0x7ff0000000000000)) == UINT64_C(0x7ff0000000000000))
            pl_fail_kind("buffer", "Binary decimal must be finite and fit its width.");
        memcpy(&out, &bits, sizeof out);
    }
    return out;
}

ByteBuffer *pl_buffer_write_float(const ByteBuffer *b, int64_t width, int64_t pos, const char *order, double val) {
    int little = binary_field(b, width, pos, order, 1);
    if (!isfinite(val) || (width == 4 && fabs(val) > FLT_MAX))
        pl_fail_kind("buffer", "Binary decimal must be finite and fit its width.");
    uint64_t bits;
    if (width == 4) {
        float value = (float)val;
        uint32_t narrow;
        memcpy(&narrow, &value, sizeof narrow);
        bits = narrow;
    } else memcpy(&bits, &val, sizeof bits);
    return binary_store(b, width, pos, little, bits);
}

#include "socket_loopback.h"

/* The trusted C library owns its allocation until release. Plain copies the
 * result into an ordinary immutable buffer before any pointer can escape. */
ByteBuffer *pl_call_c_packet(const ByteBuffer *input, int64_t tag, double scale,
                             PlainPacketCall call, PlainPacketRelease release) {
    PlainPacketHeader header = { tag, scale };
    size_t length = 0;
    uint8_t *owned = call(&header, input->data, (size_t)input->len, &length);
    if (!owned)
        pl_fail_kind("library", "The C packet function did not return a buffer.");
    if (length > 1048576) {
        release(owned);
        pl_fail_kind("library", "The C packet function returned more than 1048576 bytes.");
    }
    ByteBuffer *copy = buffer_allocate((int64_t)length);
    if (length) memcpy(copy->data, owned, length);
    release(owned);
    return copy;
}
