#define _GNU_SOURCE
/* SQLite: "run the query "..." on "app.db" with a and b and remember the rows as rows". */
#define PL_WITH_SQLITE
#include "libs.h"
#include <pthread.h>
#include <setjmp.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <errno.h>

#include "json.h"
/* Independent diagnostics only. The event writer never sees SQL, values,
 * connection information or exception text. */
typedef struct { const char *file; int line; int64_t start; } QueryTrace;
static pthread_once_t query_trace_once = PTHREAD_ONCE_INIT;
static int64_t query_limit_ns = -1;

static void query_trace_config(void) {
    const char *s = getenv("PLAIN_SLOW_QUERY_MS");
    if (!s || !*s || strlen(s) > 10) return;
    int64_t value = 0;
    for (; *s; s++) {
        if (*s < '0' || *s > '9') return;
        value = value * 10 + (*s - '0');
    }
    if (value <= INT32_MAX) query_limit_ns = value * INT64_C(1000000);
}

static int64_t query_clock(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t) != 0 || t.tv_sec < 0 ||
        (uint64_t)t.tv_sec > (uint64_t)(INT64_MAX - t.tv_nsec) / INT64_C(1000000000)) return -1;
    return (int64_t)t.tv_sec * INT64_C(1000000000) + t.tv_nsec;
}

static QueryTrace query_trace_start(const char *file, int line) {
    int prior = errno;
    QueryTrace trace = {file, line, -1};
    pthread_once(&query_trace_once, query_trace_config);
    if (query_limit_ns >= 0 && line > 0) trace.start = query_clock();
    errno = prior;
    return trace;
}

static void query_trace_end(const QueryTrace *trace, int failed) {
    if (!trace || trace->start < 0) return;
    int prior = errno;
    int64_t end = query_clock();
    if (end >= trace->start && end - trace->start >= query_limit_ns) {
        char label[257];
        size_t n = 0;
        const unsigned char *p = (const unsigned char *)nz(trace->file);
        for (; *p && n < sizeof label - 1; p++) {
            unsigned c = *p;
            label[n++] = ((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
                         (c >= '0' && c <= '9') || c == '_' || c == '-' || c == '.') ? (char)c : '_';
        }
        label[n] = 0;
        fprintf(stderr, "plain_slow_query elapsed_ns=%lld file=%s line=%d outcome=%s\n",
                (long long)(end - trace->start), n ? label : "-", trace->line, failed ? "error" : "ok");
    }
    errno = prior;
}

#include "postgres.h"

/* values: one slot per "?" in the query; descs: their type codes, separated by commas */
static int have_sqlite;
static pthread_once_t db_once = PTHREAD_ONCE_INIT;
static void db_start(void) { have_sqlite = pl_load_sqlite(); }

static pthread_mutex_t database_lock = PTHREAD_MUTEX_INITIALIZER;
static char *database_paths[64];
static int database_count;

static void track_database(const char *file) {
    if (!*file || !strcmp(file, ":memory:")) return;
    pthread_mutex_lock(&database_lock);
    int i = 0;
    while (i < database_count && strcmp(database_paths[i], file)) i++;
    if (i == database_count && database_count < 64) database_paths[database_count++] = pl_strdup(file);
    pthread_mutex_unlock(&database_lock);
}

#include "postgres_shared.h"

int pl_databases_healthy(void) {
    char *paths[64];
    pthread_mutex_lock(&database_lock);
    int n = database_count;
    memcpy(paths, database_paths, (size_t)n * sizeof *paths);
    pthread_mutex_unlock(&database_lock);
    for (int i = 0; i < n; i++) {
        if (pg_selected(paths[i])) { if (!pg_healthy(paths[i])) return 0; continue; }
        sqlite3 *db = NULL;
        sqlite3_stmt *st = NULL;
        int ok = sqlite3_open_v2(paths[i], &db, 1, NULL) == SQLITE_OK;  /* SQLITE_OPEN_READONLY */
        if (ok) {
            sqlite3_busy_timeout(db, 100);
            ok = sqlite3_prepare_v2(db, "PRAGMA schema_version", -1, &st, NULL) == SQLITE_OK &&
                 sqlite3_step(st) == SQLITE_ROW;
        }
        if (st) sqlite3_finalize(st);
        if (db) sqlite3_close(db);
        if (!ok) return 0;
    }
    return 1;
}

static void append_query_row(Buf *b, sqlite3_stmt *st, int row) {
    buf_puts(b, row ? ", {" : "{");
    int n = sqlite3_column_count(st);
    for (int c = 0; c < n; c++) {
        if (c) buf_puts(b, ", ");
        json_text(b, sqlite3_column_name(st, c));
        buf_puts(b, ": ");
        switch (sqlite3_column_type(st, c)) {
        case SQLITE_INTEGER: {
            char tmp[32];
            snprintf(tmp, sizeof tmp, "%lld", (long long)sqlite3_column_int64(st, c));
            buf_puts(b, tmp);
            break;
        }
        case SQLITE_FLOAT: json_float(b, sqlite3_column_double(st, c)); break;
        case SQLITE_TEXT: json_text(b, (const char *)sqlite3_column_text(st, c)); break;
        default: buf_puts(b, "null");
        }
    }
    buf_putc(b, '}');
}

static char *db_query_at(const char *db, const char *sql, List *values, const char *descs,
                     const char *source, int32_t line) {
    QueryTrace trace = query_trace_start(source, line);
    if (pg_app_target && !pg_selected(nz(db))) {
        query_trace_end(&trace, 1);
        pl_fail_kind("database", "An app with shared memory cannot use SQLite.");
    }
    if (pg_selected(nz(db))) {
        char *rows = pg_query(db, nz(sql), values, descs, &trace);
        track_database(db);
        query_trace_end(&trace, 0);
        return rows;
    }
    pthread_once(&db_once, db_start);
    if (!have_sqlite) {
        query_trace_end(&trace, 1);
        pl_fail_kind("database", PL_NO_SQLITE);
    }
    sqlite3 *h;
    sqlite3_stmt *st = NULL;
    char err[1024] = {0};
    if (sqlite3_open(nz(db), &h) != SQLITE_OK) {
        snprintf(err, sizeof err, "%s", sqlite3_errmsg(h));
        sqlite3_close(h);
        query_trace_end(&trace, 1);
        pl_fail_kind("database", "The database said: %s.", err);
    }
    track_database(nz(db));
    sqlite3_busy_timeout(h, 10000); /* rules run at the same time: wait for another's write, up to 10 seconds */
    if (sqlite3_prepare_v2(h, nz(sql), -1, &st, NULL) != SQLITE_OK) goto failed;
    int64_t supplied = pl_list_len(values);
    int expected = st ? sqlite3_bind_parameter_count(st) : 0;
    if (supplied != expected) {
        snprintf(err, sizeof err, "Incorrect number of bindings supplied. The current statement uses %d, and there are %lld supplied",
                 expected, (long long)supplied);
        goto failed;
    }
    const char *d = descs;
    for (int64_t i = 0; i < supplied; i++) {
        int64_t v = values->items[i];
        int k = (int)i + 1;
        int bind_rc;
        if (*d == 's') bind_rc = sqlite3_bind_text(st, k, nz((const char *)(intptr_t)v), -1, SQLITE_TRANSIENT);
        else if (*d == 'f') {
            double x;
            memcpy(&x, &v, sizeof x);
            bind_rc = sqlite3_bind_double(st, k, x);
        } else if (*d == 'C') bind_rc = sqlite3_bind_double(st, k, (double)v / pl_money_scale(d));
        else bind_rc = sqlite3_bind_int64(st, k, *d == 'b' ? (v != 0) : v);
        if (bind_rc != SQLITE_OK) goto failed;
        d = pl_skip_desc(d);
        if (*d == ',') d++;
    }
    Buf b = {0};
    buf_putc(&b, '[');
    int rows = 0, rc;
    while ((rc = sqlite3_step(st)) == SQLITE_ROW) append_query_row(&b, st, rows++);
    if (rc != SQLITE_DONE) goto failed;
    buf_putc(&b, ']');
    sqlite3_finalize(st);
    sqlite3_close(h);
    char *result = buf_take(&b);
    query_trace_end(&trace, 0);
    return result;
failed:
    if (!err[0]) snprintf(err, sizeof err, "%s", sqlite3_errmsg(h));
    sqlite3_finalize(st);
    sqlite3_close(h);
    query_trace_end(&trace, 1);
    pl_fail_kind("database", "The database said: %s.", err);
}

/* ── Kinds kept in a database by themselves: "the app keeps shards in the database "ops.db"." ──
   The list is a table with a row for each thing and a column for each field, and two columns of its own: _id and
   "_order" (where the thing is in the list). At the start the rows are read back (pl_db_rows); when a rule ends,
   pl_db_keep compares the list with what was written last time and writes only the rows that changed, in one
   transaction: things added at the end are inserted, a thing taken out is deleted, a changed thing is updated in
   place (its _id stays). A field the kind gained becomes a new column (old rows read it as empty); a field the kind
   lost keeps its column and values, which are read again if the field comes back. Texts and numbers are kept as
   SQLite values; yes/no, lists and things inside things as JSON (a BLOB), so nothing is read back as the wrong type. */

typedef struct {
    int64_t id;
    double order;
    char *json; /* the thing as JSON when it was last written; NULL right after reading (not compared yet) */
} Row;

typedef struct {
    char *file, *table;
    Row *rows;
    int n, cap;
} Kept;

static Kept *kept;
static int nkept;
static pthread_mutex_t kept_lock = PTHREAD_MUTEX_INITIALIZER;

static Kept *kept_of(const char *file, const char *table) {
    for (int i = 0; i < nkept; i++)
        if (!strcmp(kept[i].file, file) && !strcmp(kept[i].table, table)) return &kept[i];
    kept = realloc(kept, (size_t)(nkept + 1) * sizeof *kept);
    Kept *k = &kept[nkept++];
    memset(k, 0, sizeof *k);
    k->file = strdup(file);
    k->table = strdup(table);
    return k;
}

static void kept_row(Kept *k, int64_t id, double order, char *json) {
    if (k->n == k->cap) {
        k->cap = k->cap ? k->cap * 2 : 16;
        k->rows = realloc(k->rows, (size_t)k->cap * sizeof *k->rows);
    }
    k->rows[k->n++] = (Row){id, order, json};
}

static void quoted(Buf *b, const char *name) {
    buf_putc(b, '"');
    for (const char *p = name; *p; p++) {
        if (*p == '"') buf_putc(b, '"');
        buf_putc(b, *p);
    }
    buf_putc(b, '"');
}


#ifdef PL_INTERNAL_MIXED_FIXTURES
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#include <errno.h>
extern int sqlite3_deserialize(sqlite3 *, const char *, unsigned char *,
                               long long, long long, unsigned);
extern int sqlite3_exec(sqlite3 *, const char *, void *, void *, char **);
static _Thread_local sqlite3 *active_cap;
static sqlite3 *notes_cap;
static unsigned char *notes_image;
static pthread_once_t cap_once = PTHREAD_ONCE_INIT;
static void cap_close(sqlite3 *db) {
    if (!active_cap || db != active_cap) sqlite3_close(db);
}
static void cap_rollback(sqlite3 *db) {
    if (active_cap && db == active_cap) {
        sqlite3_exec(db,"ROLLBACK",NULL,NULL,NULL);
    }
    else sqlite3_close(db);
}
static void notes_shutdown(void) {
    if (notes_cap && sqlite3_close(notes_cap) == SQLITE_OK) free(notes_image);
}
static void notes_init(void) {
    pthread_once(&db_once, db_start);
    if (!have_sqlite) return;
    const char *text=getenv("PLAIN_PRIVATE_NOTES_FD");
    char *end=NULL;
    if (!text) return;
    long fd=strtol(text,&end,10);
    if (*end || fd<3 || fd>1000000) return;
    struct stat st;
    int flags=fcntl(fd,F_GETFL), seals=fcntl(fd,F_GET_SEALS);
    size_t cap=1024*1024;
    if (flags<0 || (flags&O_ACCMODE)!=O_RDONLY || seals<0 || (seals&15)!=15 ||
        fstat(fd,&st) || !S_ISREG(st.st_mode) || st.st_size<=0 || st.st_size>(off_t)cap) return;
    unsigned char *image=calloc(1,cap);
    if (!image) return;
    off_t pos=0;
    while(pos<st.st_size) {
        ssize_t n=pread(fd,image+pos,st.st_size-pos,pos);
        if (n<0 && errno==EINTR) continue;
        if (n<=0) { free(image); return; }
        pos+=n;
    }
    close(fd);
    sqlite3 *db=NULL;
    if (sqlite3_open(":memory:",&db)!=SQLITE_OK ||
        sqlite3_deserialize(db,"main",image,st.st_size,cap,0)!=SQLITE_OK ||
        sqlite3_exec(db,"PRAGMA temp_store=MEMORY; PRAGMA trusted_schema=OFF",NULL,NULL,NULL)!=SQLITE_OK) {
        if (db) sqlite3_close(db);
        free(image);
        return;
    }
    notes_image=image;
    notes_cap=db;
    atexit(notes_shutdown);
}
static void notes_select(void) {
    pthread_once(&cap_once,notes_init);
    if (!notes_cap) pl_fail_kind("database","Missing owned notes fixture capability.");
    active_cap=notes_cap;
}

#else
#define active_cap ((sqlite3 *)0)
#define cap_close(h) sqlite3_close(h)
#define cap_rollback(h) sqlite3_close(h)
#endif

static _Noreturn void kept_fail(sqlite3 *h, sqlite3_stmt *st) {
    char err[1024];
    snprintf(err, sizeof err, "%s", sqlite3_errmsg(h));
    if (st) sqlite3_finalize(st);
    cap_rollback(h);
    #ifdef PL_INTERNAL_MIXED_FIXTURES
    active_cap=NULL;
    #endif
    pthread_mutex_unlock(&kept_lock);
    pl_fail_kind("database", "The database said: %s.", err);
}

static sqlite3 *kept_open(const char *file) {
    pthread_once(&db_once, db_start);
    if (!have_sqlite) {
        pthread_mutex_unlock(&kept_lock);
        pl_fail_kind("database", PL_NO_SQLITE);
    }
    if (active_cap) return active_cap;
    sqlite3 *h;
    if (sqlite3_open(file, &h) != SQLITE_OK) kept_fail(h, NULL);
    track_database(file);
    sqlite3_busy_timeout(h, 10000);
    return h;
}

static void kept_run(sqlite3 *h, const char *sql) {
    sqlite3_stmt *st = NULL;
    if (sqlite3_prepare_v2(h, sql, -1, &st, NULL) != SQLITE_OK) kept_fail(h, st);
    int rc;
    while ((rc = sqlite3_step(st)) == SQLITE_ROW) {
    }
    if (rc != SQLITE_DONE) kept_fail(h, st);
    sqlite3_finalize(st);
}

static const char *skip_ws(const char *p) {
    while (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r') p++;
    return p;
}

/* The members of a JSON object: calls back with each key, its value and the value as written. */
typedef void (*Member)(void *ctx, const char *key, J *v, const char *raw, size_t n);
static void members(const char *text, Member f, void *ctx) {
    const char *p = skip_ws(text);
    if (*p != '{') return;
    p = skip_ws(p + 1);
    while (*p && *p != '}') {
        J *key = jparse(p);
        p = skip_ws(jparse_end());
        if (!key || key->type != J_STR || *p != ':') {
            jfree(key);
            return;
        }
        const char *start = skip_ws(p + 1);
        J *v = jparse(start);
        const char *end = jparse_end();
        if (!v) {
            jfree(key);
            return;
        }
        f(ctx, key->s, v, start, (size_t)(end - start));
        jfree(key);
        jfree(v);
        p = skip_ws(end);
        if (*p == ',') p = skip_ws(p + 1);
    }
}

typedef struct WriteGroup WriteGroup;

typedef struct {
    Kept *k;
    sqlite3 *h;
    sqlite3_stmt *st;
    Buf *sql;
    int count, slot, bind_status;
    /* Candidate column names and rows stay private until SQLite commits.
     * Unchanged row JSON is borrowed. */
    char **items, **cols;
    Row *rows;
    J *index_plan;
    int nitems, ncols, colcap;
    int pre, post, old_middle, new_middle, fresh;
    WriteGroup *group;
} Writing;

struct WriteGroup { sqlite3 *h; Writing *writes; int n; };

static void writing_discard(Writing *w) {
    if (w->index_plan) jfree(w->index_plan);
    for (int i = 0; i < w->nitems; i++) free(w->items[i]);
    free(w->items);
    free(w->rows);
    if (w->cols) {
        for (int i = 0; i < w->ncols; i++) free(w->cols[i]);
        free(w->cols);
    }
}

static _Noreturn void writing_error(Writing *w, const char *message) {
    char err[1024];
    snprintf(err, sizeof err, "%s", message);
    if (w->st) sqlite3_finalize(w->st);
    if (w->group) {
        WriteGroup *g = w->group;
        if (g->h) sqlite3_close(g->h);
        for (int i=0;i<g->n;i++) writing_discard(&g->writes[i]);
        pthread_mutex_unlock(&kept_lock);
        pl_fail_kind("database", "The database said: %s.", err);
    }
    cap_rollback(w->h); /* rolls back an uncommitted kept-table write */
#ifdef PL_INTERNAL_MIXED_FIXTURES
    active_cap = NULL;
#endif
    writing_discard(w);
    pthread_mutex_unlock(&kept_lock);
    pl_fail_kind("database", "The database said: %s.", err);
}

static _Noreturn void writing_fail(Writing *w) { writing_error(w, sqlite3_errmsg(w->h)); }

static void writing_open(Writing *w) {
    pthread_once(&db_once, db_start);
    if (!have_sqlite) {
        writing_discard(w);
        pthread_mutex_unlock(&kept_lock);
        pl_fail_kind("database", PL_NO_SQLITE);
    }
    if (active_cap) { w->h = active_cap; return; }
    if (sqlite3_open(w->k->file, &w->h) != SQLITE_OK) writing_fail(w);
    track_database(w->k->file);
    sqlite3_busy_timeout(w->h, 10000);
}

static void writing_run(Writing *w, const char *sql) {
    if (sqlite3_prepare_v2(w->h, sql, -1, &w->st, NULL) != SQLITE_OK) writing_fail(w);
    int rc;
    while ((rc = sqlite3_step(w->st)) == SQLITE_ROW) {
    }
    if (rc != SQLITE_DONE) writing_fail(w);
    sqlite3_finalize(w->st);
    w->st = NULL;
}

/* SQLite folds ASCII letters (not Unicode) in identifier comparisons. */
static int same_column(const char *a, const char *b) {
    while (*a && *b) {
        unsigned char x = *a++, y = *b++;
        if (x >= 'A' && x <= 'Z') x += 'a' - 'A';
        if (y >= 'A' && y <= 'Z') y += 'a' - 'A';
        if (x != y) return 0;
    }
    return *a == *b;
}

static void plan_column(void *ctx, const char *key, J *v, const char *raw, size_t n) {
    (void)v, (void)raw, (void)n;
    Writing *w = ctx;
    if (same_column(key, "_id") || same_column(key, "_order")) return;
    for (int i = 0; i < sqlite3_column_count(w->st); i++)
        if (same_column(sqlite3_column_name(w->st, i), key)) return;
    for (int i = 0; i < w->ncols; i++)
        if (same_column(w->cols[i], key)) return;
    if (w->ncols == w->colcap) {
        w->colcap = w->colcap ? w->colcap * 2 : 8;
        w->cols = realloc(w->cols, (size_t)w->colcap * sizeof *w->cols);
    }
    w->cols[w->ncols++] = strdup(key);
}

#include "db_migrations.h"
#include "db_renames.h"

/* Run fallible SQLite operations after releasing JSON iterator temporaries. */
static void add_columns(Writing *w) {
    if (w->ncols && !active_cap) {
        migration_ready(w);
        migration_check_retired(w);
    }
    for (int i = 0; i < w->ncols; i++) {
        Buf b = {0};
        buf_puts(&b, "ALTER TABLE ");
        quoted(&b, w->k->table);
        buf_puts(&b, " ADD COLUMN ");
        quoted(&b, w->cols[i]);
        writing_run(w, buf_take(&b));
        if (!active_cap) migration_append(w, w->cols[i]);
    }
}

/* The compiler passes quoted SQL and the columns of one checked kept model. No user data enters this plan. */
int64_t pl_db_indexes(const char *file, const char *table, const char *plan) {
#ifdef PL_INTERNAL_MIXED_FIXTURES
    (void)file; (void)table; (void)plan;
    pl_fail_kind("database", "Declared indexes are not available in sealed fixtures.");
#else
    if (pg_app_target || pg_selected(nz(file)))
        pl_fail_kind("database", "Declared indexes require an ordinary kept SQLite database.");
    pthread_mutex_lock(&kept_lock);
    Writing w = {.k = kept_of(nz(file), nz(table))};
    writing_open(&w);
    w.index_plan = jparse(plan);
    if (!w.index_plan || w.index_plan->type != J_ARR || w.index_plan->len != 2 ||
        w.index_plan->items[0]->type != J_ARR || w.index_plan->items[1]->type != J_ARR)
        writing_error(&w, "Invalid declared index plan");
    writing_run(&w, "BEGIN IMMEDIATE");
    Buf sql = {0};
    buf_puts(&sql, "SELECT * FROM ");
    quoted(&sql, table);
    buf_puts(&sql, " LIMIT 0");
    if (sqlite3_prepare_v2(w.h, buf_take(&sql), -1, &w.st, NULL) != SQLITE_OK) writing_fail(&w);
    J *columns = w.index_plan->items[0];
    for (int i = 0; i < columns->len; i++) {
        J *col = columns->items[i];
        if (col->type != J_STR) writing_error(&w, "Invalid declared index plan");
        plan_column(&w, col->s, NULL, NULL, 0);
    }
    sqlite3_finalize(w.st);
    w.st = NULL;
    add_columns(&w);
    J *entries = w.index_plan->items[1];
    for (int i = 0; i < entries->len; i++) {
        J *entry = entries->items[i];
        if (entry->type != J_ARR || entry->len != 2 ||
            entry->items[0]->type != J_STR || entry->items[1]->type != J_STR)
            writing_error(&w, "Invalid declared index plan");
        const char *name = entry->items[0]->s, *ddl = entry->items[1]->s;
        if (sqlite3_prepare_v2(w.h, "SELECT sql FROM sqlite_master WHERE name = ? COLLATE NOCASE",
                               -1, &w.st, NULL) != SQLITE_OK ||
            sqlite3_bind_text(w.st, 1, name, -1, SQLITE_TRANSIENT) != SQLITE_OK) writing_fail(&w);
        int rc = sqlite3_step(w.st);
        if (rc == SQLITE_ROW) {
            const unsigned char *defined = sqlite3_column_text(w.st, 0);
            if (!defined || strcmp((const char *)defined, ddl) != 0)
                writing_error(&w, "A declared index name is already used by a different schema");
        } else if (rc != SQLITE_DONE) writing_fail(&w);
        sqlite3_finalize(w.st);
        w.st = NULL;
        if (rc == SQLITE_DONE) writing_run(&w, ddl);
    }
    writing_run(&w, "COMMIT");
    cap_close(w.h);
    writing_discard(&w);
    pthread_mutex_unlock(&kept_lock);
    return 0;
#endif
}

static void name_column(void *ctx, const char *key, J *v, const char *raw, size_t n) {
    (void)v, (void)raw, (void)n;
    Writing *w = ctx;
    if (same_column(key, "_id") || same_column(key, "_order")) return;
    if (w->count++) buf_puts(w->sql, ", ");
    quoted(w->sql, key);
    if (w->slot) buf_puts(w->sql, " = ?"); /* an update: "name" = ? */
}

static void bind_value(void *ctx, const char *key, J *v, const char *raw, size_t n) {
    Writing *w = ctx;
    if (same_column(key, "_id") || same_column(key, "_order")) return;
    if (w->bind_status != SQLITE_OK) return;
    int at = ++w->slot;
    if (v->type == J_STR) w->bind_status = sqlite3_bind_text(w->st, at, v->s, -1, SQLITE_TRANSIENT);
    else if (v->type == J_NUM && v->is_float) w->bind_status = sqlite3_bind_double(w->st, at, v->d);
    else if (v->type == J_NUM) w->bind_status = sqlite3_bind_int64(w->st, at, v->i);
    else if (v->type == J_NULL) w->bind_status = sqlite3_bind_null(w->st, at);
    else w->bind_status = sqlite3_bind_blob(w->st, at, raw, (int)n, SQLITE_TRANSIENT); /* JSON */
}

static void kept_step(Writing *w) {
    if (sqlite3_step(w->st) != SQLITE_DONE) writing_fail(w);
    sqlite3_finalize(w->st);
    w->st = NULL;
}

static void update_row(Writing *w, int64_t id, const char *json) {
    Buf sql = {0};
    buf_puts(&sql, "UPDATE ");
    quoted(&sql, w->k->table);
    buf_puts(&sql, " SET ");
    w->sql = &sql, w->count = 0, w->slot = 1;
    members(json, name_column, w);
    if (!w->count) return;
    buf_puts(&sql, " WHERE _id = ?");
    if (sqlite3_prepare_v2(w->h, buf_take(&sql), -1, &w->st, NULL) != SQLITE_OK) writing_fail(w);
    w->slot = 0;
    members(json, bind_value, w);
    /* Let members release its parse temporaries before rolling back. */
    if (w->bind_status != SQLITE_OK || sqlite3_bind_int64(w->st, w->slot + 1, id) != SQLITE_OK) writing_fail(w);
    kept_step(w);
}

static int64_t insert_row(Writing *w, double order, const char *json) {
    Buf sql = {0};
    buf_puts(&sql, "INSERT INTO ");
    quoted(&sql, w->k->table);
    buf_puts(&sql, " (\"_order\"");
    w->sql = &sql, w->count = 1, w->slot = 0;
    members(json, name_column, w);
    buf_puts(&sql, ") VALUES (?");
    for (int i = 1; i < w->count; i++) buf_puts(&sql, ", ?");
    buf_puts(&sql, ")");
    if (sqlite3_prepare_v2(w->h, buf_take(&sql), -1, &w->st, NULL) != SQLITE_OK) writing_fail(w);
    if (sqlite3_bind_double(w->st, 1, order) != SQLITE_OK) writing_fail(w);
    w->slot = 1;
    members(json, bind_value, w);
    if (w->bind_status != SQLITE_OK) writing_fail(w);
    kept_step(w);
    return (int64_t)sqlite3_last_insert_rowid(w->h);
}

static void delete_row(Writing *w, int64_t id) {
    Buf sql = {0};
    buf_puts(&sql, "DELETE FROM ");
    quoted(&sql, w->k->table);
    buf_puts(&sql, " WHERE _id = ?");
    if (sqlite3_prepare_v2(w->h, buf_take(&sql), -1, &w->st, NULL) != SQLITE_OK) writing_fail(w);
    if (sqlite3_bind_int64(w->st, 1, id) != SQLITE_OK) writing_fail(w);
    kept_step(w);
}

/* The rows of the table, as a JSON list of things in their order; "" when the table is new (the program's own
   first things are kept then). */
static char *db_rows(const char *file, const char *table) {
    if (pg_app_target && !pg_selected(nz(file)))
        pl_fail_kind("database", "An app with shared memory cannot use SQLite.");
    if (pg_selected(nz(file))) {
        char *rows = pg_rows(file, nz(table));
        track_database(file);
        return rows;
    }
    file = nz(file), table = nz(table);
    pthread_mutex_lock(&kept_lock);
    Kept *k = kept_of(file, table);
    for (int i = 0; i < k->n; i++) free(k->rows[i].json);
    k->n = 0;
    sqlite3 *h = kept_open(file);
    sqlite3_stmt *st = NULL;
    if (sqlite3_prepare_v2(h, "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ? COLLATE NOCASE", -1, &st, NULL) !=
        SQLITE_OK)
        kept_fail(h, st);
    sqlite3_bind_text(st, 1, table, -1, SQLITE_TRANSIENT);
    int found = sqlite3_step(st) == SQLITE_ROW;
    sqlite3_finalize(st);
    Buf sql = {0};
    if (!found) {
        buf_puts(&sql, "CREATE TABLE ");
        quoted(&sql, table);
        buf_puts(&sql, " (_id INTEGER PRIMARY KEY, \"_order\" REAL NOT NULL)");
        kept_run(h, buf_take(&sql));
        cap_close(h);
        pthread_mutex_unlock(&kept_lock);
        return pl_strdup("");
    }
    buf_puts(&sql, "SELECT * FROM ");
    quoted(&sql, table);
    buf_puts(&sql, " ORDER BY \"_order\", _id");
    if (sqlite3_prepare_v2(h, buf_take(&sql), -1, &st, NULL) != SQLITE_OK) kept_fail(h, st);
    int n = sqlite3_column_count(st), idc = -1, orderc = -1;
    for (int c = 0; c < n; c++) {
        const char *name = sqlite3_column_name(st, c);
        if (same_column(name, "_id")) idc = c;
        else if (same_column(name, "_order")) orderc = c;
    }
    Buf b = {0};
    buf_putc(&b, '[');
    int rows = 0, rc;
    while ((rc = sqlite3_step(st)) == SQLITE_ROW) {
        buf_puts(&b, rows++ ? ", {" : "{");
        int fields = 0;
        for (int c = 0; c < n; c++) {
            int type = sqlite3_column_type(st, c);
            if (c == idc || c == orderc || type == SQLITE_NULL) continue;
            if (fields++) buf_puts(&b, ", ");
            json_text(&b, sqlite3_column_name(st, c));
            buf_puts(&b, ": ");
            if (type == SQLITE_INTEGER) {
                char tmp[32];
                snprintf(tmp, sizeof tmp, "%lld", (long long)sqlite3_column_int64(st, c));
                buf_puts(&b, tmp);
            } else if (type == SQLITE_FLOAT) json_float(&b, sqlite3_column_double(st, c));
            else if (type == SQLITE_TEXT) json_text(&b, (const char *)sqlite3_column_text(st, c));
            else buf_put(&b, sqlite3_column_blob(st, c), (size_t)sqlite3_column_bytes(st, c));
        }
        buf_putc(&b, '}');
        kept_row(k, idc >= 0 ? (int64_t)sqlite3_column_int64(st, idc) : rows,
                 orderc >= 0 ? sqlite3_column_double(st, orderc) : rows, NULL);
    }
    if (rc != SQLITE_DONE) kept_fail(h, st);
    buf_putc(&b, ']');
    sqlite3_finalize(st);
    cap_close(h);
    pthread_mutex_unlock(&kept_lock);
    return buf_take(&b);
}

/* The things of a JSON list, each as written. */
static char **split_items(const char *json, int *count) {
    char **out = NULL;
    int n = 0, cap = 0;
    const char *p = skip_ws(nz(json));
    if (*p == '[') {
        p = skip_ws(p + 1);
        while (*p && *p != ']') {
            J *v = jparse(p);
            const char *end = jparse_end();
            if (!v) break;
            jfree(v);
            if (n == cap) {
                cap = cap ? cap * 2 : 16;
                out = realloc(out, (size_t)cap * sizeof *out);
            }
            out[n++] = strndup(p, (size_t)(end - p));
            p = skip_ws(end);
            if (*p == ',') p = skip_ws(p + 1);
        }
    }
    *count = n;
    return out;
}

static int same(const char *a, const char *b) { return a && b && !strcmp(a, b); }

static void writing_plan(Writing *w) {
    int n=w->k->n, m=w->nitems;
    w->fresh = n > 0 && !w->k->rows[0].json && n == m;
    if (!w->fresh) {
        while (w->pre < n && w->pre < m && same(w->k->rows[w->pre].json,w->items[w->pre])) w->pre++;
        while (w->post < n-w->pre && w->post < m-w->pre &&
              same(w->k->rows[n-1-w->post].json,w->items[m-1-w->post])) w->post++;
    }
    w->old_middle = n-w->pre-w->post;
    w->new_middle = m-w->pre-w->post;
}

static void writing_stage(Writing *w) {
    Kept *k=w->k;
    int n=k->n, m=w->nitems, pre=w->pre, post=w->post;
    int olds=w->old_middle, news=w->new_middle, both=olds<news?olds:news;
    const char *table=k->table;
    char **items=w->items;
    if (w->fresh) {
        w->rows=malloc((size_t)m*sizeof *w->rows);
        for (int i=0;i<m;i++) w->rows[i]=(Row){k->rows[i].id,k->rows[i].order,items[i]};
        return;
    }
    if (!olds && !news) return;
    /* Another connection may have changed the table since we read its rows.
     * Plan from SQLite's schema under this transaction's write reservation. */
    if (news) {
        Buf schema = {0};
        buf_puts(&schema, "SELECT * FROM ");
        quoted(&schema, table);
        buf_puts(&schema, " LIMIT 0");
        if (sqlite3_prepare_v2(w->h, buf_take(&schema), -1, &w->st, NULL) != SQLITE_OK) writing_fail(w);
        for (int i = pre; i < pre + news; i++) members(items[i], plan_column, w);
        sqlite3_finalize(w->st);
        w->st = NULL;
    }
    add_columns(w);
    Row *rows = w->rows = malloc((size_t)(m ? m : 1) * sizeof *rows);
    for (int i = 0; i < pre; i++) rows[i] = k->rows[i];
    for (int i = 0; i < both; i++) { /* changed in place */
        Row *r = &k->rows[pre + i];
        update_row(w, r->id, items[pre + i]);
        rows[pre + i] = (Row){r->id, r->order, items[pre + i]};
    }
    for (int i = both; i < olds; i++) { /* taken out */
        delete_row(w, k->rows[pre + i].id);
    }
    double before = pre + both > 0 ? rows[pre + both - 1].order : 0;
    int has_after = post > 0;
    double after = has_after ? k->rows[n - post].order : 0;
    for (int i = both; i < news; i++) { /* added */
        double order = has_after ? (before + after) / 2 : before + 1;
        int64_t id = insert_row(w, order, items[pre + i]);
        rows[pre + i] = (Row){id, order, items[pre + i]};
        before = order;
    }
    for (int i = 0; i < post; i++) rows[pre + news + i] = k->rows[n - post + i];
}

static void writing_publish(Writing *w) {
    if (!w->rows) { writing_discard(w); return; }
    Kept *k=w->k;
    for (int i=w->pre;i<w->pre+w->old_middle;i++) free(k->rows[i].json);
    for (int i=w->pre;i<w->pre+w->new_middle;i++) w->items[i]=NULL;
    free(k->rows);
    k->rows=w->rows;
    k->n=w->nitems;
    k->cap=k->n ? k->n : 1;
    w->rows=NULL;
    writing_discard(w);
}

/* Write what changed in the list since it was read or written last. */
static int64_t db_keep(const char *file, const char *table, const char *json) {
    if (pg_app_target && !pg_selected(nz(file)))
        pl_fail_kind("database", "An app with shared memory cannot use SQLite.");
    if (pg_selected(nz(file))) {
        int64_t result = pg_keep(file, nz(table), nz(json));
        track_database(file);
        return result;
    }
    file = nz(file), table = nz(table);
    pthread_mutex_lock(&kept_lock);
    Kept *k = kept_of(file, table);
    int m;
    char **items = split_items(json, &m);
    int fresh = k->n > 0 && !k->rows[0].json;
    if (fresh && k->n == m) { /* just read back: these are the same things */
        for (int i = 0; i < m; i++) k->rows[i].json = items[i];
        free(items);
        pthread_mutex_unlock(&kept_lock);
        return 0;
    }
    int n = k->n, pre = 0, post = 0;
    while (pre < n && pre < m && same(k->rows[pre].json, items[pre])) pre++;
    while (post < n - pre && post < m - pre && same(k->rows[n - 1 - post].json, items[m - 1 - post])) post++;
    if (pre == n && pre == m) {
        for (int i = 0; i < m; i++) free(items[i]);
        free(items);
        pthread_mutex_unlock(&kept_lock);
        return 0;
    }
    Writing w = {.k = k, .items = items, .nitems = m, .pre = pre, .post = post,
                 .old_middle = n - pre - post, .new_middle = m - pre - post};
    writing_open(&w);
    writing_run(&w, "BEGIN IMMEDIATE");
    writing_stage(&w);
    writing_run(&w, "COMMIT");
    cap_close(w.h);

    writing_publish(&w);
    pthread_mutex_unlock(&kept_lock);
    return 0;
}

/* Explicit authored pair: one database path, two already-initialized kept tables.
 * Prepared connection, rows, and failure handler stay private until COMMIT. */
static void db_keep_pair(const char *file, const char *first, const char *first_json,
                     const char *second, const char *second_json) {
    if (pg_app_target) pl_fail_kind("database", "Shared PostgreSQL memory cannot use paired SQLite writes.");
    file=nz(file); first=nz(first); second=nz(second);
    if (pg_selected(file)) pl_fail_kind("database", "Paired kept writes require SQLite.");
    if (active_cap || !*file || !strcmp(file,":memory:") || same_column(first,second))
        pl_fail_kind("database","One SQLite change needs a persistent database and two distinct kept tables.");
    pthread_mutex_lock(&kept_lock);
    Kept *a=NULL,*b=NULL;
    for (int i=0;i<nkept;i++) if (!strcmp(file,kept[i].file)) {
        if (!strcmp(first,kept[i].table)) a=&kept[i];
        if (!strcmp(second,kept[i].table)) b=&kept[i];
    }
    if (!a || !b) {
        pthread_mutex_unlock(&kept_lock);
        pl_fail_kind("database","The SQLite change needs initialized kept tables.");
    }
    Writing w[2]={{.k=a},{.k=b}};
    w[0].items=split_items(first_json,&w[0].nitems);
    w[1].items=split_items(second_json,&w[1].nitems);
    for (int i=0;i<2;i++) writing_plan(&w[i]);
    if (!w[0].fresh && !w[1].fresh && !w[0].old_middle && !w[0].new_middle &&
        !w[1].old_middle && !w[1].new_middle) {
        for (int i=0;i<2;i++) writing_discard(&w[i]);
        pthread_mutex_unlock(&kept_lock);
        return;
    }
    pthread_once(&db_once, db_start);
    if (!have_sqlite) {
        for (int i=0;i<2;i++) writing_discard(&w[i]);
        pthread_mutex_unlock(&kept_lock);
        pl_fail_kind("database",PL_NO_SQLITE);
    }
    WriteGroup g={.writes=w,.n=2};
    int rc=sqlite3_open(file,&g.h);
    for (int i=0;i<2;i++) { w[i].h=g.h; w[i].group=&g; }
    if (rc != SQLITE_OK) writing_fail(&w[0]);
    track_database(file);
    sqlite3_busy_timeout(g.h,10000);
    writing_run(&w[0],"BEGIN IMMEDIATE");
    writing_stage(&w[0]); writing_stage(&w[1]);
    writing_run(&w[0],"COMMIT");
    sqlite3_close(g.h);
    writing_publish(&w[0]); writing_publish(&w[1]);
    pthread_mutex_unlock(&kept_lock);
}

void *pl_try_push(void);
void pl_try_pop(void);
_Noreturn void pl_fail_again(void);

/* The operation implementation cleans up before raising; this outer trap only finalizes
 * tracing and rethrows the original database error and its authored location. */
#define TRACE_DB(OP, CALL, T) \
    PlTrace trace = {0}; \
    db_trace_begin(&trace, (OP), NULL); \
    if (!trace.op) return CALL; \
    jmp_buf *trap = (jmp_buf *)pl_try_push(); \
    if (setjmp(*trap) != 0) { \
        pl_trace_end(&trace, 1); \
        pl_fail_again(); \
    } \
    T result = CALL; \
    pl_try_pop(); \
    pl_trace_end(&trace, 0); \
    return result

static void db_trace_begin(PlTrace *trace, PlTraceOp op, const char *remote) {
#ifdef PL_INTERNAL_MIXED_FIXTURES
    (void)trace; (void)op; (void)remote;
#else
    pl_trace_begin(trace, op, remote);
#endif
}

char *pl_db_query_at(const char *file, const char *sql, List *values, const char *descs,
                     const char *source, int32_t line) {
    TRACE_DB(PL_TRACE_QUERY, db_query_at(file, sql, values, descs, source, line), char *);
}
/* Keep the existing runtime entry for already-emitted native modules. */
char *pl_db_query(const char *db, const char *sql, List *values, const char *descs) {
    return pl_db_query_at(db, sql, values, descs, NULL, 0);
}

char *pl_db_rows(const char *file, const char *table) {
    TRACE_DB(PL_TRACE_LOAD, db_rows(file, table), char *);
}
int64_t pl_db_keep(const char *file, const char *table, const char *json) {
    TRACE_DB(PL_TRACE_KEEP, db_keep(file, table, json), int64_t);
}
#undef TRACE_DB

/* A paired write has one final outcome, including the outer commit. */
void pl_db_keep_pair(const char *file, const char *first, const char *first_json,
                     const char *second, const char *second_json) {
    PlTrace trace = {0};
    db_trace_begin(&trace, PL_TRACE_KEEP, NULL);
    if (!trace.op) {
        db_keep_pair(file, first, first_json, second, second_json);
        return;
    }
    jmp_buf *trap = (jmp_buf *)pl_try_push();
    if (setjmp(*trap) != 0) {
        pl_trace_end(&trace, 1);
        pl_fail_again();
    }
    db_keep_pair(file, first, first_json, second, second_json);
    pl_try_pop();
    pl_trace_end(&trace, 0);
}

#ifdef PL_INTERNAL_MIXED_FIXTURES
char *pl_test_notes_rows(void) {
    notes_select();
    char *result=pl_db_rows("<bound-notes>","notes");
    active_cap=NULL;
    return result;
}
int64_t pl_test_notes_keep(const char *json) {
    notes_select();
    int64_t result=pl_db_keep("<bound-notes>","notes",json);
    active_cap=NULL;
    return result;
}

#endif

#include "workspace_cache.h"

#include "db_page.h"
