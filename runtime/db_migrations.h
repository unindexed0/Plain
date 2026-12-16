/* Private to db.c. ALTER and its receipt use the caller's managed-row
 * transaction; this module never opens connections or starts transactions. */
#define MIGRATION_TABLE "__plain_schema_migrations_v1"
#define MIGRATION_DDL "CREATE TABLE \"" MIGRATION_TABLE "\" (version INTEGER PRIMARY KEY, table_name TEXT NOT NULL COLLATE NOCASE, column_name TEXT NOT NULL COLLATE NOCASE, UNIQUE(table_name, column_name))"

static _Noreturn void migration_conflict(Writing *w) {
    if (w->st) sqlite3_finalize(w->st);
    cap_rollback(w->h);
    writing_discard(w);
    pthread_mutex_unlock(&kept_lock);
    pl_fail_kind("database", "The migration journal has an incompatible schema or versions.");
}

static void migration_ready(Writing *w) {
    static const char inspect[] =
        "SELECT type,sql FROM main.sqlite_master WHERE name='" MIGRATION_TABLE
        "' COLLATE NOCASE OR (tbl_name='" MIGRATION_TABLE "' COLLATE NOCASE AND sql IS NOT NULL)";
    if (sqlite3_prepare_v2(w->h, inspect, -1, &w->st, NULL) != SQLITE_OK) writing_fail(w);
    int rc = sqlite3_step(w->st);
    if (rc == SQLITE_DONE) {
        sqlite3_finalize(w->st);
        w->st = NULL;
        writing_run(w, MIGRATION_DDL);
        return;
    }
    if (rc != SQLITE_ROW) writing_fail(w);
    const char *type = (const char *)sqlite3_column_text(w->st, 0);
    const char *ddl = (const char *)sqlite3_column_text(w->st, 1);
    if (!type || !ddl || strcmp(type, "table") || strcmp(ddl, MIGRATION_DDL))
        migration_conflict(w);
    rc = sqlite3_step(w->st);
    if (rc == SQLITE_ROW) migration_conflict(w);
    if (rc != SQLITE_DONE) writing_fail(w);
    sqlite3_finalize(w->st);
    w->st = NULL;
    static const char versions[] =
        "SELECT COUNT(*)=COALESCE(MAX(version),0) AND COALESCE(MIN(version),1)=1 FROM \"" MIGRATION_TABLE "\"";
    if (sqlite3_prepare_v2(w->h, versions, -1, &w->st, NULL) != SQLITE_OK ||
        sqlite3_step(w->st) != SQLITE_ROW) writing_fail(w);
    if (!sqlite3_column_int64(w->st, 0)) migration_conflict(w);
    sqlite3_finalize(w->st);
    w->st = NULL;
}

static void migration_append(Writing *w, const char *field) {
    static const char insert[] =
        "INSERT INTO \"" MIGRATION_TABLE "\" (version,table_name,column_name) "
        "SELECT COALESCE(MAX(version),0)+1,?,? FROM \"" MIGRATION_TABLE "\"";
    if (sqlite3_prepare_v2(w->h, insert, -1, &w->st, NULL) != SQLITE_OK ||
        sqlite3_bind_text(w->st, 1, w->k->table, -1, SQLITE_TRANSIENT) != SQLITE_OK ||
        sqlite3_bind_text(w->st, 2, field, -1, SQLITE_TRANSIENT) != SQLITE_OK ||
        sqlite3_step(w->st) != SQLITE_DONE) writing_fail(w);
    sqlite3_finalize(w->st);
    w->st = NULL;
}
