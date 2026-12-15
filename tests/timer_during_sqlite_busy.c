/* On Linux, a foreground join can publish a timer while a worker is in SQLite. */
#include <assert.h>
#include <pthread.h>
#define PL_WITH_SQLITE
#include "../runtime/libs.h"

typedef int (*InstallBusy)(sqlite3 *,int (*)(void *,int),void *);
static InstallBusy install_busy;
static pthread_mutex_t gate_mu=PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t gate_cv=PTHREAD_COND_INITIALIZER;
static int busy_calls, release_busy;

static int gate_sqlite(void *unused,int attempt) {
    (void)unused;
    assert(attempt==0);
    pthread_mutex_lock(&gate_mu);
    busy_calls++;
    pthread_cond_broadcast(&gate_cv);
    while (!release_busy) pthread_cond_wait(&gate_cv,&gate_mu);
    pthread_mutex_unlock(&gate_mu);
    return 0; /* SQLite itself returns SQLITE_BUSY; no wall-time waiting. */
}
static int replace_busy_timeout(sqlite3 *h,int milliseconds) {
    (void)milliseconds;
    return install_busy(h,gate_sqlite,NULL);
}

#undef sqlite3_busy_timeout
#define sqlite3_busy_timeout replace_busy_timeout
#define Kept DbKeptForFixture
#include "../runtime/db.c"
#undef Kept
#undef sqlite3_busy_timeout
#include "../runtime/core.c"

static void execute(sqlite3 *h,const char *sql) {
    sqlite3_stmt *st=NULL;
    assert(sqlite3_prepare_v2(h,sql,-1,&st,NULL)==SQLITE_OK);
    assert(sqlite3_step(st)==SQLITE_DONE);
    assert(sqlite3_finalize(st)==SQLITE_OK);
}
static int64_t read_value(void *p) { return *(int*)p; }
static int64_t must_not_run(void *p) { (void)p; abort(); }
static int64_t locked_query(void *p) {
    (void)p;
    pl_file="worker-query.eng";
    pl_line=7;
    pl_db_query("busy-fixture.db","UPDATE assignment SET value=99",NULL,"");
    abort(); /* the real SQLite write lock must generate the failure */
}
static void expect(BgJob *j,const char *kind,const char *message) {
    if (!setjmp(*(jmp_buf*)pl_try_push())) {
        pl_job_wait(j,"ordinary result");
        abort();
    }
    assert(!strcmp(pl_error_kind(),kind));
    assert(!strcmp(pl_error_text(),message));
    if (!strcmp(kind,"database"))
        assert(caught.line==7 && !strcmp(caught.file,"worker-query.eng"));
}

int main(int argc,char **argv) {
    pl_init(argc,argv);
    static const char *const names[]={"libsqlite3.so.0","libsqlite3.so",NULL};
    void *lib=pl_open_library(names);
    assert(lib);
    install_busy=(InstallBusy)dlsym(lib,"sqlite3_busy_handler");
    assert(install_busy);
    pthread_once(&db_once,db_start);
    assert(have_sqlite);
    sqlite3 *locker=NULL;
    assert(sqlite3_open("busy-fixture.db",&locker)==SQLITE_OK);
    execute(locker,"CREATE TABLE assignment(value INTEGER)");
    execute(locker,"INSERT INTO assignment VALUES (42)");
    execute(locker,"BEGIN IMMEDIATE");

    int value=42;
    BgJob *due=pl_job_start_timer(must_not_run,&value,read_value,60000);
    BgJob *withdraw=pl_job_start_timer(must_not_run,&value,read_value,61000);
    BgJob *db=pl_job_start(locked_query,NULL);
    pthread_mutex_lock(&gate_mu);
    while (!busy_calls) pthread_cond_wait(&gate_cv,&gate_mu);
    pthread_mutex_unlock(&gate_mu);
    pthread_mutex_lock(&pool_mu);
    assert(pool_size==1 && timers==due && due->next==withdraw && timer_count==2);
    assert(!db->done && !db->queued && !queue_waiting);
    due->wake_at=(struct timespec){0,0}; /* one actual prepared timer due edge */
    pthread_mutex_unlock(&pool_mu);

    pl_job_cancel(db,"running database job");
    pl_job_cancel(db,"running database job again");
    assert(pl_job_wait(due,"due timer while SQLite owns worker")==42);
    pthread_mutex_lock(&pool_mu);
    assert(!db->done && !db->cancelled && timers==withdraw && timer_count==1);
    pthread_mutex_unlock(&pool_mu);
    pl_job_cancel(withdraw,"pending timer");
    pl_job_cancel(withdraw,"pending timer again");
    expect(withdraw,"cancelled","The background work was cancelled.");
    expect(withdraw,"cancelled","The background work was cancelled.");
    pthread_mutex_lock(&pool_mu);
    assert(!db->done && !db->cancelled && !timers && !timer_count);
    pthread_mutex_unlock(&pool_mu);

    pthread_mutex_lock(&gate_mu);
    release_busy=1;
    pthread_cond_broadcast(&gate_cv);
    pthread_mutex_unlock(&gate_mu);
    expect(db,"database","The database said: database is locked.");
    pl_job_cancel(db,"already failed database job");
    expect(db,"database","The database said: database is locked.");
    execute(locker,"ROLLBACK");
    assert(sqlite3_close(locker)==SQLITE_OK);
    assert(!strcmp(pl_db_query("busy-fixture.db","SELECT value FROM assignment",NULL,""),
                   "[{\"value\": 42}]"));
    assert(pl_job_wait(pl_job_start(read_value,&value),"independent worker recovery")==42);
    assert(busy_calls==1);
}
