/* Private read-only keyset paging. Compiler supplies SQL from validated literal
 * identifiers; values and the remaining page limit are bound separately. */
#include <math.h>

static int page_bind(sqlite3_stmt *st, int slot, int64_t raw, char kind) {
    if (kind == 's')
        return sqlite3_bind_text(st, slot, nz((const char *)(intptr_t)raw), -1, SQLITE_TRANSIENT);
    if (kind == 'f') {
        double n;
        memcpy(&n, &raw, sizeof n);
        return sqlite3_bind_double(st, slot, n);
    }
    return sqlite3_bind_int64(st, slot, raw);
}

static int page_branch(sqlite3 *db, sqlite3_stmt **st, const char *sql, List *values,
                       const char *descs, int binds, Buf *json, int *rows) {
    if (sqlite3_prepare_v2(db, sql, -1, st, NULL) != SQLITE_OK) return 0;
    for (int i = 0; i < binds; i++) {
        if (page_bind(*st, i+1, values->items[i], *descs) != SQLITE_OK) return 0;
        descs = pl_skip_desc(descs);
        if (*descs == ',') descs++;
    }
    if (sqlite3_bind_int64(*st, binds+1, 50-*rows) != SQLITE_OK) return 0;
    int rc;
    while ((rc = sqlite3_step(*st)) == SQLITE_ROW) {
        if (*rows >= 50) return 0;
        append_query_row(json, *st, (*rows)++);
    }
    if (rc != SQLITE_DONE) return 0;
    sqlite3_finalize(*st); *st = NULL;
    return 1;
}

char *pl_db_page(const char *path, const char *table, const char *first, const char *later,
                 List *values, const char *descs) {
    if (pg_app_target || pg_selected(path) || active_cap)
        pl_fail_kind("database", "Database pages require ordinary local SQLite, outside scoped storage.");
    if (pl_list_len(values) != (later[0] ? 3 : 1))
        pl_fail_kind("database", "Incorrect database page cursor bindings.");
    if (later[0]) {
        const char *sort = pl_skip_desc(descs);
        if (*sort == ',') sort++;
        if (*sort == 'f') {
            double value;
            memcpy(&value, &values->items[1], sizeof value);
            if (!isfinite(value)) pl_fail_kind("database", "The database said: A page cursor must be finite.");
        }
    }
    pthread_once(&db_once, db_start);
    if (!have_sqlite) pl_fail_kind("database", PL_NO_SQLITE);
    sqlite3 *db = NULL;
    sqlite3_stmt *st = NULL;
    char err[1024] = {0};
    if (sqlite3_open_v2(path, &db, 1, NULL) != SQLITE_OK) goto failed; /* READONLY */
    sqlite3_busy_timeout(db, 10000);
    if (sqlite3_prepare_v2(db, "BEGIN", -1, &st, NULL) != SQLITE_OK ||
        sqlite3_step(st) != SQLITE_DONE) goto failed;
    sqlite3_finalize(st); st = NULL;
    if (sqlite3_prepare_v2(db, "SELECT name,type FROM pragma_table_info(?, 'main') WHERE pk > 0",
                           -1, &st, NULL) != SQLITE_OK ||
        sqlite3_bind_text(st, 1, table, -1, SQLITE_TRANSIENT) != SQLITE_OK) goto failed;
    int rc = sqlite3_step(st);
    if (rc != SQLITE_ROW && rc != SQLITE_DONE) goto failed;
    if (rc != SQLITE_ROW || !same_column(nz((const char *)sqlite3_column_text(st,0)), "_id") ||
        !same_column(nz((const char *)sqlite3_column_text(st,1)), "INTEGER")) goto key_error;
    rc = sqlite3_step(st);
    if (rc == SQLITE_ROW) goto key_error;
    if (rc != SQLITE_DONE) goto failed;
    sqlite3_finalize(st); st = NULL;

    int rows = 0;
    Buf out = {0};
    buf_putc(&out, '[');
    if (!page_branch(db, &st, first, values, descs, later[0] ? 3 : 1, &out, &rows)) goto failed;
    if (later[0] && rows < 50 && !page_branch(db, &st, later, values, descs, 2, &out, &rows)) goto failed;
    buf_putc(&out, ']');
    sqlite3_close(db);
    return buf_take(&out);
key_error:
    snprintf(err, sizeof err, "A database page needs one INTEGER PRIMARY KEY named _id");
failed:
    if (!err[0]) snprintf(err, sizeof err, "%s", db ? sqlite3_errmsg(db) : "Could not open the database");
    if (st) sqlite3_finalize(st);
    if (db) sqlite3_close(db);
    pl_fail_kind("database", "The database said: %s.", err);
}
