/* A dedicated PostgreSQL database serializes one app's image and kept writes. */
static const PgOid app_text = 25, app_int8 = 20;
int pl_shared_active(void) { return pg_app_target != NULL; }

void pl_shared_abort(void) {
    if (pg_app_conn) {
        pg.finish(pg_app_conn);
        pg_app_conn = NULL;
    }
}
void pl_shared_begin(void) {
    if (pg_app_conn || !pg_app_target) pg_error(NULL, NULL, "Invalid shared app transaction");
    pg_app_conn = pg_connect(pg_app_target);
    if (!pg_app_conn) pg_error(NULL, NULL, "Could not connect to the shared PostgreSQL database");
    pg.clear(pg_exec(pg_app_conn, "BEGIN", 0, NULL, NULL));
    pg.clear(pg_exec(pg_app_conn, "SET LOCAL lock_timeout = '5s'", 0, NULL, NULL));
    pg.clear(pg_exec(pg_app_conn, "SET LOCAL statement_timeout = '10s'", 0, NULL, NULL));
    pg.clear(pg_exec(pg_app_conn, "SELECT pg_advisory_xact_lock(66229, 613)", 0, NULL, NULL));
}
void pl_shared_bootstrap(const char *database) {
    if (!pg_selected(database) || pg_app_target) pg_error(NULL, NULL, "Shared memory needs one PostgreSQL database");
    pthread_once(&pg_once, pg_load);
    if (!pg_ready) pg_error(NULL, NULL, "Shared memory needs libpq");
    pg_app_target = pl_strdup(database);
    track_database(pg_app_target);
    pl_shared_begin();
    pg.clear(pg_exec(pg_app_conn,
        "CREATE TABLE IF NOT EXISTS plain_shared_app_v1 (singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton), "
        "shape text NOT NULL, revision bigint NOT NULL DEFAULT 0, live bigint NOT NULL DEFAULT 0, "
        "csrf text NOT NULL CHECK(length(csrf)=64), image jsonb NOT NULL, CHECK(octet_length(image::text)<=8388608))",
        0, NULL, NULL));
}
static int64_t pg_app_number(PGresult *r, int col) {
    int64_t value;
    if (pg.is_null(r, 0, col) || !pl_match_int(pg.value(r, 0, col), &value) || value < 0)
        pg_error(pg_app_conn, r, "Invalid shared PostgreSQL app state");
    return value;
}
char *pl_shared_image(const char *shape, int64_t *revision, int64_t *live, char csrf[65], int create) {
    PGresult *r = pg_exec(pg_app_conn,
        "SELECT shape,revision,live,csrf,image FROM plain_shared_app_v1 WHERE singleton", 0, NULL, NULL);
    if (!pg.rows(r) && create) { pg.clear(r); return NULL; }
    if (pg.rows(r) != 1 || pg.is_null(r, 0, 0) || strcmp(pg.value(r, 0, 0), shape) ||
        pg.is_null(r, 0, 3) || strlen(pg.value(r, 0, 3)) != 64 || pg.is_null(r, 0, 4))
        pg_error(pg_app_conn, r, "Shared PostgreSQL app state is missing or has a different shape");
    *revision = pg_app_number(r, 1);
    *live = pg_app_number(r, 2);
    memcpy(csrf, pg.value(r, 0, 3), 65);
    char *image = pl_strdup(pg.value(r, 0, 4));
    pg.clear(r);
    return image;
}
int64_t pl_shared_commit(const char *shape, int64_t revision, const char *image, const char *csrf, int notify) {
    int64_t live = 0;
    if (revision < 0) {
        const PgOid oids[] = {app_text, app_text, app_text};
        const char *args[] = {shape, csrf, image};
        pg.clear(pg_exec(pg_app_conn, "INSERT INTO plain_shared_app_v1(shape,csrf,image) VALUES($1,$2,$3::jsonb)",
                         3, oids, args));
    } else {
        char prior[32];
        snprintf(prior, sizeof prior, "%lld", (long long)revision);
        const PgOid oids[] = {app_text, app_int8, app_int8};
        const char *args[] = {image, prior, notify ? "1" : "0"};
        PGresult *r = pg_exec(pg_app_conn,
            "UPDATE plain_shared_app_v1 SET image=$1::jsonb, revision=revision+1, "
            "live=live+CASE WHEN image->'globals' IS DISTINCT FROM ($1::jsonb)->'globals' THEN $3 ELSE 0 END "
            "WHERE singleton AND revision=$2 RETURNING live", 3, oids, args);
        if (pg.rows(r) != 1) pg_error(pg_app_conn, r, "The shared app changed before this request could commit");
        live = pg_app_number(r, 0);
        pg.clear(r);
    }
    pg.clear(pg_exec(pg_app_conn, "COMMIT", 0, NULL, NULL));
    pl_shared_abort();
    return live;
}
int64_t pl_shared_live(void) {
    if (!pg_app_target) return -1;
    PGconn *conn = pg_connect(pg_app_target);
    if (!conn) return -1;
    PGresult *r = pg.exec(conn, "SELECT live FROM plain_shared_app_v1 WHERE singleton", 0, NULL, NULL, NULL, NULL, 0);
    int64_t live = -1;
    if (pg_ok(r) && pg.rows(r) == 1 && !pg.is_null(r, 0, 0) &&
        !pl_match_int(pg.value(r, 0, 0), &live)) live = -1;
    if (r) pg.clear(r);
    pg.finish(conn);
    return live;
}
