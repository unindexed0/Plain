#include <assert.h>
#include <setjmp.h>
#include "db.c"
extern void pl_init(int, char **);
extern char *pl_error_kind(void), *pl_error_text(void);

static void reject(const char *sql, List *v, const char *desc, const char *error) {
    jmp_buf *trap = pl_try_push();
    if (!setjmp(*trap)) {
        pl_db_query(":memory:",sql,v,desc);
        fprintf(stderr, "unexpected success: %s\n",sql); exit(1);
    }
    assert(!strcmp(pl_error_kind(), "database"));
    assert(strstr(pl_error_text(), error));
}
static int (*real_bind)(sqlite3_stmt *,int,sqlite3_int64);
static int bind_error(sqlite3_stmt *st, int k, sqlite3_int64 v) {
    (void)k; return real_bind(st, 50, v);
}
static int (*real_step)(sqlite3_stmt *);
static int (*real_finalize)(sqlite3_stmt *);
static int (*real_close)(sqlite3 *);
static int steps, finalized, closed;
static int counted_step(sqlite3_stmt *s) { steps++; return real_step(s); }
static int counted_finalize(sqlite3_stmt *s) { finalized++; return real_finalize(s); }
static int counted_close(sqlite3 *s) { closed++; return real_close(s); }
int main(int argc, char **argv) {
    pl_init(argc, argv);
    int64_t vs[]={10,20,30};
    List a={.items=vs,.len=1}, b={.items=vs,.len=3};
    pthread_once(&db_once,db_start);
    assert(have_sqlite);
    real_step=pl_sqlite.step; pl_sqlite.step=counted_step;
    real_finalize=pl_sqlite.finalize; pl_sqlite.finalize=counted_finalize;
    real_close=pl_sqlite.close; pl_sqlite.close=counted_close;
    reject("select ?",NULL,"","Incorrect number of bindings");
    reject("select 1",&a,"i","Incorrect number of bindings");
    reject("select ?3",&a,"i","uses 3");
    reject("select :a, :a",&b,"i,i,i","uses 1");
    assert(!steps && finalized==4 && closed==4);
    pl_db_query(":memory:","select ?3",&b,"i,i,i");
    pl_db_query(":memory:","select :a, :a",&a,"i");
    pl_db_query(":memory:","select '?' /* ? */",NULL,"");
    assert(steps==6 && finalized==7 && closed==7);
    real_bind=pl_sqlite.bind_int64;
    pl_sqlite.bind_int64=bind_error;
    reject("select ?",&a,"i","column index out of range");
    pl_sqlite.bind_int64=real_bind;
    assert(steps==6 && finalized==8 && closed==8);
}
