/* Runtime for programs compiled by engc. Memory comes from the Boehm garbage collector.
 *
 * Every value inside a list or a table is a 64-bit slot: whole numbers as is,
 * decimals as their bits, yes/no as 0 or 1, texts, lists and tables as pointers.
 * A short type code ("desc") tells the runtime how to read a slot:
 *   i whole number, f decimal, s text, b yes/no, L<item> list, M<key><value> table,
 *   F function value (a pointer to: the code, then the values it copied).
 */
#ifndef PLAIN_RT_H
#define PLAIN_RT_H

#include <stddef.h>
#include <stdint.h>

typedef struct {
    char *p;
    size_t n, cap;
} Buf;

typedef struct {
    int64_t len, cap;
    int64_t *items;
    int plain;      /* items are numbers or yes/no: the GC does not need to look inside */
} List;

typedef struct Map Map;

/* an exact number: numerator and denominator, always in lowest terms, denominator above zero */
typedef struct {
    int64_t n, d;
} Ratio;
Ratio *pl_ratio_from_int(int64_t v);
int32_t pl_ratio_cmp(Ratio *a, Ratio *b);
void pl_ratio_text(Buf *b, Ratio *a);
double pl_ratio_to_float(Ratio *a);
Ratio *pl_ratio_from_text(const char *s);
void pl_random_bytes(void *p, size_t n);

typedef enum { PL_TRACE_NONE, PL_TRACE_SERVER, PL_TRACE_CLIENT, PL_TRACE_QUERY,
               PL_TRACE_LOAD, PL_TRACE_KEEP, PL_TRACE_JOB } PlTraceOp;
typedef struct {
    PlTraceOp op;
    uint64_t wall, mono;
    char previous[56], context[56], parent[17];
} PlTrace;
int pl_trace_enabled(void);
void pl_trace_begin(PlTrace *span, PlTraceOp op, const char *incoming);
const char *pl_trace_context(void);
void pl_trace_end(PlTrace *span, int error);

extern _Thread_local int pl_line;
extern _Thread_local const char *pl_file;
extern void (*pl_debug_finished)(void), (*pl_debug_failed)(void), (*pl_debug_unwind)(int);
extern int (*pl_debug_depth)(void);

void *pl_alloc(int64_t n);
char *pl_alloc_text(size_t n);
char *pl_strdup(const char *s);
const char *nz(const char *s);
void pl_fail(const char *fmt, ...) __attribute__((noreturn, format(printf, 1, 2)));
void pl_fail_kind(const char *kind, const char *fmt, ...) __attribute__((noreturn, format(printf, 2, 3)));
int pl_hmac_sha256_matches(const char *key, const void *payload, size_t n, const char *signature);
void pl_hmac_sha256_hex(const void *key, size_t key_n, const void *payload, size_t n, char out[65]);
int32_t pl_secret_eq(const char *a, const char *b);

void buf_put(Buf *b, const char *s, size_t n);
void buf_putc(Buf *b, char c);
void buf_puts(Buf *b, const char *s);
void pl_job_queue_metrics(Buf *out);
char *buf_take(Buf *b);
void buf_piece(Buf *b, const char *s);
const char *pl_format(Buf *b, int64_t v, const char *desc);
const char *pl_skip_desc(const char *desc);
/* "?i": a value or nothing. Whole numbers, decimals, yes/no and money are kept in a box; other values are
 * pointers already, and nothing is NULL. */
int pl_desc_boxed(const char *desc);
void *pl_box(int64_t v);
int64_t pl_unbox_or(void *box, int64_t otherwise);
void pl_money_text(Buf *b, int64_t v, const char *desc);   /* desc "C2dollars." */
double pl_money_scale(const char *desc);
void pl_format_float(char *out, size_t size, double x);

int pl_slot_equal(int64_t a, int64_t b, char kind);
int pl_slot_compare(int64_t a, int64_t b, char kind);
int64_t pl_zero_slot(const char *desc);

int pl_match_int(const char *s, int64_t *out);
int pl_match_decimal(const char *s, double *out);

List *pl_list_new(void);
List *pl_list_of(const char *item_desc);
int64_t pl_list_len(List *l);
int64_t pl_list_get(List *l, int64_t i);
void pl_list_add(List *l, int64_t v);

Map *pl_map_new(int text_keys);
int64_t pl_map_len(Map *m);
List *pl_map_keys(Map *m);
int32_t pl_map_has(Map *m, int64_t key);
int64_t pl_map_get_or_new(Map *m, int64_t key, const char *desc);
void pl_map_set(Map *m, int64_t key, int64_t value);
int pl_map_text_keys(Map *m);
int64_t pl_map_value_at(Map *m, int64_t key);

char *pl_lower(const char *s);
char *pl_unicode_lower(const char *s);
char *pl_unicode_upper(const char *s);
char *pl_unicode_nfc(const char *s);
int64_t pl_unicode_grapheme_count(const char *s);
char *pl_path_part(const char *s);

/* kinds of things declared in the program ("a book has a title and a year") */
typedef struct {
    const char *name;
    int32_t nfields;
    const char **fields;      /* field names as written */
    const char **descs;       /* field type codes */
    int32_t parent;           /* the kind this one is a kind of, or -1 */
} Kind;

/* A thing: slot 0 holds the number of its kind, then one slot per field. */
const Kind *pl_kind_at(int32_t id);

const Kind *pl_kind(const char *desc);   /* desc starts with 'K' */

#endif
