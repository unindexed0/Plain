/* Optional libpq backend; confined to the db translation unit. */
#ifndef PL_POSTGRES_H
#define PL_POSTGRES_H

typedef struct pg_conn PGconn;
typedef struct pg_result PGresult;
typedef unsigned int PgOid;

static struct {
    PGconn *(*connect)(const char *const *, const char *const *, int);
    int (*status)(const PGconn *);
    void (*finish)(PGconn *);
    PGresult *(*exec)(PGconn *, const char *, int, const PgOid *, const char *const *, const int *, const int *, int);
    int (*result_status)(const PGresult *);
    char *(*error_field)(const PGresult *, int);
    void (*clear)(PGresult *);
    int (*rows)(const PGresult *);
    int (*fields)(const PGresult *);
    char *(*name)(const PGresult *, int);
    PgOid (*type)(const PGresult *, int);
    char *(*value)(const PGresult *, int, int);
    int (*is_null)(const PGresult *, int, int);
    void (*(*notice)(PGconn *, void (*)(void *, const char *), void *))(void *, const char *);
} pg;

static pthread_once_t pg_once = PTHREAD_ONCE_INIT;
static int pg_ready;
/* Only the opt-in multi-instance transaction borrows a thread's connection. */
static _Thread_local PGconn *pg_app_conn;
static const char *pg_app_target;

static void pg_release(PGconn *conn) {
    if (conn && conn != pg_app_conn) pg.finish(conn);
}

static void pg_load(void) {
    static const char *const libs[] = {"libpq.so.5", "libpq.so", "libpq.5.dylib", "libpq.dylib", NULL};
    static const char *const names[] = {
        "PQconnectdbParams", "PQstatus", "PQfinish", "PQexecParams", "PQresultStatus",
        "PQresultErrorField", "PQclear", "PQntuples", "PQnfields", "PQfname",
        "PQftype", "PQgetvalue", "PQgetisnull", "PQsetNoticeProcessor", NULL,
    };
    pg_ready = pl_load_functions(libs, names, (void **)&pg);
}

static int pg_selected(const char *db) {
    return !strncmp(db, "postgresql://", 13) || !strncmp(db, "postgres://", 11);
}

static void pg_no_notice(void *arg, const char *msg) { (void)arg; (void)msg; }

static PGconn *pg_connect(const char *db) {
    const char *const names[] = {"dbname", "connect_timeout", "client_encoding", NULL};
    const char *const values[] = {db, "5", "UTF8", NULL};
    PGconn *conn = pg.connect(names, values, 1);
    if (conn && pg.status(conn) == 0) {
        pg.notice(conn, pg_no_notice, NULL);
        return conn;
    }
    if (conn) pg.finish(conn);
    return NULL;
}

static _Noreturn void pg_error_at(PGconn *conn, PGresult *result, const char *message, const QueryTrace *trace) {
    char text[2048];
    snprintf(text, sizeof text, "%s", nz(message));
    size_t len = strlen(text);
    while (len && text[len - 1] == '.') text[--len] = 0;
    if (result) pg.clear(result);
    pg_release(conn);
    query_trace_end(trace, 1);
    pl_fail_kind("database", "The database said: %s.", text);
}

static _Noreturn void pg_error(PGconn *conn, PGresult *result, const char *message) {
    pg_error_at(conn, result, message, NULL);
}

static PGconn *pg_open_at(const char *db, const QueryTrace *trace) {
    if (pg_app_target) {
        if (!pg_app_conn || strcmp(db, pg_app_target))
            pg_error_at(NULL, NULL, "An app with shared memory uses its one PostgreSQL database inside a request", trace);
        return pg_app_conn;
    }
    pthread_once(&pg_once, pg_load);
    if (!pg_ready) pg_error_at(NULL, NULL, "This program reaches PostgreSQL, which needs libpq, and this computer doesn't have it. "
                                      "Install it (on Ubuntu or Debian: sudo apt install libpq5).", trace);
    PGconn *conn = pg_connect(db);
    if (!conn) pg_error_at(NULL, NULL, "Could not connect to PostgreSQL", trace);
    return conn;
}

static PGconn *pg_open(const char *db) {
    return pg_open_at(db, NULL);
}

static int pg_ok(PGresult *res) {
    return res && (pg.result_status(res) == 1 || pg.result_status(res) == 2); /* COMMAND_OK or TUPLES_OK */
}

static PGresult *pg_require_at(PGconn *conn, PGresult *result, const QueryTrace *trace) {
    if (!pg_ok(result)) {
        const char *primary = result ? pg.error_field(result, 'M') : NULL;
        pg_error_at(conn, result, primary ? primary : "PostgreSQL could not execute the statement", trace);
    }
    return result;
}

static PGresult *pg_require(PGconn *conn, PGresult *result) {
    return pg_require_at(conn, result, NULL);
}

static PGresult *pg_exec(PGconn *conn, const char *sql, int n, const PgOid *oids, const char *const *values) {
    return pg_require(conn, pg.exec(conn, sql, n, oids, values, NULL, NULL, 0));
}

static int pg_healthy(const char *db) {
    pthread_once(&pg_once, pg_load);
    if (!pg_ready) return 0;
    PGconn *conn = pg_connect(db);
    if (!conn) return 0;
    PGresult *result = pg.exec(conn, "SELECT 1", 0, NULL, NULL, NULL, NULL, 0);
    int ok = pg_ok(result);
    if (result) pg.clear(result);
    pg.finish(conn);
    return ok;
}

static int pg_digit(char c) { return c >= '0' && c <= '9'; }

/* PostgreSQL also supports NaN/Infinity; Plain's JSON uses null for those. */
static int pg_json_number(const char *p) {
    if (*p == '-') p++;
    if (*p == '0') p++;
    else {
        if (!pg_digit(*p)) return 0;
        do { p++; } while (pg_digit(*p));
    }
    if (*p == '.') {
        p++;
        if (!pg_digit(*p)) return 0;
        do { p++; } while (pg_digit(*p));
    }
    if (*p == 'E' || *p == 'e') {
        p++;
        if (*p == '-' || *p == '+') p++;
        if (!pg_digit(*p)) return 0;
        do { p++; } while (pg_digit(*p));
    }
    return *p == 0;
}

static void pg_json_value(Buf *buf, PGresult *res, int row, int col) {
    PgOid oid = pg.type(res, col);
    if (pg.is_null(res, row, col) || oid == 17) { buf_puts(buf, "null"); return; }
    const char *value = pg.value(res, row, col);
    switch (oid) {
    case 16: buf_puts(buf, *value == 't' ? "true" : "false"); break;
    case 20: case 21: case 23: case 26: case 700: case 701: case 1700:
        buf_puts(buf, pg_json_number(value) ? value : "null"); break;
    case 114: case 3802: buf_puts(buf, value); break;
    default: json_text(buf, value);
    }
}

static void pg_money(char *out, size_t size, int64_t value, const char *desc) {
    int64_t scale = (int64_t)pl_money_scale(desc);
    uint64_t mag = value < 0 ? (uint64_t)(-(value + 1)) + 1 : (uint64_t)value;
    unsigned digits = 0;
    for (int64_t b = scale; b > 1; b /= 10) digits++;
    if (digits) snprintf(out, size, "%s%llu.%0*llu", value < 0 ? "-" : "",
                         (unsigned long long)(mag / (uint64_t)scale), (int)digits,
                         (unsigned long long)(mag % (uint64_t)scale));
    else snprintf(out, size, "%lld", (long long)value);
}

static char *pg_query(const char *db, const char *sql, List *values, const char *descs, const QueryTrace *trace) {
    PGconn *conn = pg_open_at(db, trace);
    int64_t supplied = pl_list_len(values);
    if (supplied < 0 || supplied > 65535)
        pg_error_at(conn, NULL, "PostgreSQL accepts at most 65535 query parameters", trace);
    PgOid *oids = calloc((size_t)supplied, sizeof *oids);
    const char **args = calloc((size_t)supplied, sizeof *args);
    char (*formatted)[64] = calloc((size_t)supplied, sizeof *formatted);
    if (supplied && (!oids || !args || !formatted)) {
        free(oids); free(args); free(formatted);
        pg_error_at(conn, NULL, "PostgreSQL query parameters could not be allocated", trace);
    }
    const char *d = descs;
    for (int64_t i = 0; i < supplied; i++) {
        int64_t v = values->items[i];
        args[i] = formatted[i];
        if (*d == 's') { oids[i] = 25; args[i] = nz((const char *)(intptr_t)v); }
        else if (*d == 'b') { oids[i] = 16; args[i] = v ? "true" : "false"; }
        else if (*d == 'f') {
            double x;
            memcpy(&x, &v, sizeof x);
            oids[i] = 701;
            snprintf(formatted[i], sizeof formatted[i], "%.17g", x);
        } else if (*d == 'C') {
            oids[i] = 1700;
            pg_money(formatted[i], sizeof formatted[i], v, d);
        } else {
            oids[i] = 20;
            snprintf(formatted[i], sizeof formatted[i], "%lld", (long long)v);
        }
        d = pl_skip_desc(d);
        if (*d == ',') d++;
    }
    PGresult *res = pg.exec(conn, sql, (int)supplied, oids, args, NULL, NULL, 0);
    free(oids); free(args); free(formatted);
    pg_require_at(conn, res, trace);
    Buf b = {0};
    buf_putc(&b, '[');
    for (int row = 0; row < pg.rows(res); row++) {
        buf_puts(&b, row ? ", {" : "{");
        for (int col = 0; col < pg.fields(res); col++) {
            if (col) buf_puts(&b, ", ");
            json_text(&b, pg.name(res, col));
            buf_puts(&b, ": ");
            pg_json_value(&b, res, row, col);
        }
        buf_putc(&b, '}');
    }
    buf_putc(&b, ']');
    pg.clear(res);
    pg_release(conn);
    return buf_take(&b);
}

static char *pg_identifier(const char *table) {
    size_t len = strlen(table);
    if (len < 1 || len > 63) pg_error(NULL, NULL, "A PostgreSQL collection name must be 1 to 63 UTF-8 bytes");
    Buf b = {0};
    buf_putc(&b, '"');
    for (size_t i = 0; i < len; i++) {
        if (table[i] == '"') buf_putc(&b, '"');
        buf_putc(&b, table[i]);
    }
    buf_putc(&b, '"');
    return buf_take(&b);
}

static char *pg_rows(const char *db, const char *table) {
    char *target = pg_identifier(table);
    PGconn *conn = pg_open(db);
    const PgOid text = 25;
    const char *args[] = {target};
    PGresult *present = pg_exec(conn, "SELECT to_regclass($1)", 1, &text, args);
    int exists = !pg.is_null(present, 0, 0);
    pg.clear(present);
    if (!exists) {
        pg_release(conn);
        return pl_strdup("");
    }
    char sql[256];
    snprintf(sql, sizeof sql, "SELECT \"_plain_row\" FROM %s ORDER BY \"_order\"", target);
    PGresult *res = pg_exec(conn, sql, 0, NULL, NULL);
    Buf b = {0};
    buf_putc(&b, '[');
    for (int i = 0; i < pg.rows(res); i++) {
        if (i) buf_puts(&b, ", ");
        if (pg.is_null(res, i, 0) || pg.type(res, 0) != 3802)
            pg_error(conn, res, "Invalid PostgreSQL collection row");
        buf_puts(&b, pg.value(res, i, 0));
    }
    buf_putc(&b, ']');
    pg.clear(res);
    pg_release(conn);
    return buf_take(&b);
}

static int64_t pg_keep(const char *db, const char *table, const char *json) {
    char *target = pg_identifier(table);
    PGconn *conn = pg_open(db);
    char sql[1024];
    snprintf(sql, sizeof sql, "CREATE TABLE IF NOT EXISTS %s (\"_order\" bigint PRIMARY KEY, \"_plain_row\" jsonb NOT NULL)", target);
    pg.clear(pg_exec(conn, sql, 0, NULL, NULL));
    snprintf(sql, sizeof sql,
             "WITH incoming AS (SELECT value, ordinality FROM jsonb_array_elements($1::jsonb) WITH ORDINALITY), "
             "remove AS (DELETE FROM %s WHERE \"_order\" > (SELECT count(*) FROM incoming)) "
             "INSERT INTO %s AS current (\"_order\", \"_plain_row\") SELECT ordinality, value FROM incoming "
             "ON CONFLICT (\"_order\") DO UPDATE SET \"_plain_row\" = EXCLUDED.\"_plain_row\" "
             "WHERE current.\"_plain_row\" IS DISTINCT FROM EXCLUDED.\"_plain_row\"", target, target);
    const PgOid text = 25;
    const char *args[] = {json};
    pg.clear(pg_exec(conn, sql, 1, &text, args));
    pg_release(conn);
    return 0;
}
#endif
