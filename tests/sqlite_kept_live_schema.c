#include <assert.h>
#include <setjmp.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>
#include "db.c"
extern void pl_init(int, char **);
extern void *pl_try_push(void);
extern char *pl_error_kind(void), *pl_error_text(void);
static void sql(sqlite3 *db, const char *text) {
    sqlite3_stmt *s = NULL;
    assert(sqlite3_prepare_v2(db, text, -1, &s, NULL) == SQLITE_OK);
    int rc; while ((rc = sqlite3_step(s)) == SQLITE_ROW) {}
    assert(rc == SQLITE_DONE);
    sqlite3_finalize(s);
}
static int (*real_bind_text)(sqlite3_stmt *, int, const char *, int, void (*)(void *));
static int reject_silver(sqlite3_stmt *stmt, int index, const char *value, int size, void (*destroy)(void *)) {
    if (!strcmp(value, "silver")) return real_bind_text(stmt, 1000, value, size, destroy);
    return real_bind_text(stmt, index, value, size, destroy);
}
static int (*real_open)(const char *, sqlite3 **);
static int capped_open(const char *path, sqlite3 **db) {
    int rc = real_open(path, db);
    if (rc == SQLITE_OK) sql(*db, "PRAGMA max_page_count=1");
    return rc;
}
int main(int argc, char **argv) {
    assert(argc == 2);
    pl_init(argc, argv);
    assert(pl_load_sqlite());
    const char *file = argv[1];
    sqlite3 *db = NULL;
    assert(sqlite3_open(file, &db) == SQLITE_OK);
    sql(db, "CREATE TABLE ItEmS (_ID INTEGER PRIMARY KEY, _OrDeR REAL, name TEXT)");
    sql(db, "INSERT INTO items VALUES (7, 1, 'existing')");
    sql(db, "CREATE TABLE \xC3\x85 (_id INTEGER PRIMARY KEY, _order REAL)");
    assert(!strcmp(pl_db_rows(file, "\xC3\xA5"), ""));
    const char *raw = pl_db_rows(file, "items");
    assert(!strcmp(raw, "[{\"name\": \"existing\"}]"));
    assert(!pl_db_keep(file, "items", raw));
    sql(db, "ALTER TABLE items ADD COLUMN TIER");
    sql(db, "CREATE TRIGGER stop_update BEFORE UPDATE ON items BEGIN SELECT RAISE(ABORT, 'rejected'); END");
    const char *change = "[{\"name\": \"existing\", \"tier\": \"silver\", \"note\": \"new\"}]";
    if (!setjmp(*(jmp_buf *)pl_try_push())) {
        pl_db_keep(file, "items", change);
        return 2;
    }
    if (strcmp(pl_error_kind(), "database") || !strstr(pl_error_text(), "rejected")) {
        fprintf(stderr, "%s: %s\n", pl_error_kind(), pl_error_text());
        return 3;
    }
    sqlite3_stmt *s = NULL;
    assert(sqlite3_prepare_v2(db, "SELECT note FROM items", -1, &s, NULL) != SQLITE_OK);
    sqlite3_finalize(s);
    assert(sqlite3_prepare_v2(db,"SELECT _id,name,tier FROM items",-1,&s,NULL)==SQLITE_OK);
    assert(sqlite3_step(s)==SQLITE_ROW && sqlite3_column_int64(s,0)==7 && !strcmp((const char*)sqlite3_column_text(s,1),"existing") && sqlite3_column_type(s,2)==SQLITE_NULL);
    assert(sqlite3_step(s)==SQLITE_DONE); sqlite3_finalize(s);
    Kept *k=kept_of(file,"items"); assert(k->n==1 && k->rows[0].id==7 && !strstr(k->rows[0].json,"tier"));
    sql(db, "DROP TRIGGER stop_update");
    real_bind_text = pl_sqlite.bind_text;
    pl_sqlite.bind_text = reject_silver;
    if (!setjmp(*(jmp_buf *)pl_try_push())) {
        pl_db_keep(file, "items", change);
        return 5;
    }
    pl_sqlite.bind_text = real_bind_text;
    assert(!strcmp(pl_error_kind(), "database"));
    assert(sqlite3_prepare_v2(db, "SELECT note FROM items", -1, &s, NULL) != SQLITE_OK);
    sqlite3_finalize(s);
    assert(k->n == 1 && k->rows[0].id == 7 && !strstr(k->rows[0].json, "silver"));
    assert(!pl_db_keep(file, "items", change));
    assert(!pl_db_keep(file, "items", change));
    assert(sqlite3_prepare_v2(db, "SELECT _id,name,tier,note FROM items", -1, &s, NULL) == SQLITE_OK);
    assert(sqlite3_step(s) == SQLITE_ROW);
    assert(sqlite3_column_int64(s, 0) == 7);
    assert(!strcmp((const char *)sqlite3_column_text(s, 1), "existing"));
    assert(!strcmp((const char *)sqlite3_column_text(s, 2), "silver"));
    assert(!strcmp((const char *)sqlite3_column_text(s, 3), "new"));
    assert(sqlite3_step(s) == SQLITE_DONE);
    sqlite3_finalize(s);
    sqlite3_close(db);
    sqlite3 *out = NULL;
    assert(sqlite3_open(file, &out) == SQLITE_OK);
    char *big = malloc(65536);
    strcpy(big, "[{\"name\":\"");
    memset(big + 10, 'a', 65000);
    strcpy(big + 65010, "\",\"later\":1}]");
    real_open = pl_sqlite.open;
    pl_sqlite.open = capped_open;
    if (!setjmp(*(jmp_buf *)pl_try_push())) {
        pl_db_keep(file, "items", big);
        return 4;
    }
    pl_sqlite.open = real_open;
    assert(strstr(pl_error_text(), "database or disk is full"));
    assert(sqlite3_prepare_v2(out,"SELECT later FROM items",-1,&s,NULL)!=SQLITE_OK);
    sqlite3_finalize(s);
    assert(k->n==1 && k->rows[0].id==7);
    assert(strstr(k->rows[0].json,"silver"));
    assert(!pl_db_keep(file,"items",big));
    free(big);
    sqlite3_close(out);
    puts("schema refresh, rollback, retry, and unchanged rerun passed");
}
