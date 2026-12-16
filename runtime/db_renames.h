/* Used only before a managed writer adds columns under its SQLite write lock. */
#define RENAME_TABLE "__plain_schema_renames_v1"
#define RENAME_DDL "CREATE TABLE \"" RENAME_TABLE "\" (version INTEGER PRIMARY KEY, from_name TEXT NOT NULL COLLATE NOCASE)"

static void migration_check_retired(Writing *w) {
    static const char inspect[] =
        "SELECT type,sql FROM main.sqlite_master WHERE name='" RENAME_TABLE
        "' COLLATE NOCASE OR (tbl_name='" RENAME_TABLE "' COLLATE NOCASE AND sql IS NOT NULL)";
    if (sqlite3_prepare_v2(w->h, inspect, -1, &w->st, NULL) != SQLITE_OK) writing_fail(w);
    int rc = sqlite3_step(w->st);
    if (rc == SQLITE_DONE) {
        sqlite3_finalize(w->st);
        w->st = NULL;
        return;
    }
    if (rc != SQLITE_ROW) writing_fail(w);
    const char *type = (const char *)sqlite3_column_text(w->st, 0);
    const char *ddl = (const char *)sqlite3_column_text(w->st, 1);
    if (!type || !ddl || strcmp(type,"table") || strcmp(ddl,RENAME_DDL)) migration_conflict(w);
    rc = sqlite3_step(w->st);
    if (rc == SQLITE_ROW) migration_conflict(w);
    if (rc != SQLITE_DONE) writing_fail(w);
    sqlite3_finalize(w->st);
    w->st = NULL;
    static const char rows[] =
        "SELECT r.from_name,m.table_name,m.column_name FROM \"" RENAME_TABLE "\" r "
        "LEFT JOIN \"" MIGRATION_TABLE "\" m ON r.version=m.version ORDER BY r.version";
    if (sqlite3_prepare_v2(w->h,rows,-1,&w->st,NULL) != SQLITE_OK) writing_fail(w);
    while ((rc=sqlite3_step(w->st)) == SQLITE_ROW) {
        const char *old=(const char *)sqlite3_column_text(w->st,0);
        const char *table=(const char *)sqlite3_column_text(w->st,1);
        const char *target=(const char *)sqlite3_column_text(w->st,2);
        if (!old || !*old || !table || !target || same_column(old,target)) migration_conflict(w);
        if (same_column(table,w->k->table)) {
            for (int i=0; i<w->ncols; i++) {
                if (same_column(old,w->cols[i])) {
                    sqlite3_finalize(w->st);
                    cap_rollback(w->h);
                    writing_discard(w);
                    pthread_mutex_unlock(&kept_lock);
                    pl_fail_kind("database","The database said: Cannot re-add a renamed column.");
                }
            }
        }
    }
    if (rc != SQLITE_DONE) writing_fail(w);
    sqlite3_finalize(w->st);
    w->st = NULL;
}
