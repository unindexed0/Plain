#define PLAIN_PRIVATE_SCALAR_STEPS
#define PLAIN_PRIVATE_CHANNEL_STEPS
#include "../runtime/core.c"

typedef struct {
    Channel *c;
    ChanClose *owner;
    int n, i, end;
} Work;
static int64_t sendnext(void *x, enum ChanStatus st, int64_t result) {
    Work *w=x;
    assert(st==CHAN_OK);
    if (w->i==w->n) {
        assert(channel_close(w->c,w->owner)==CHAN_OK);
        assert(channel_close(w->c,w->owner)==CHAN_CLOSED);
        return w->i;
    }
    return channel_step(w->c,CHAN_INT,1,w->i++,sendnext,w);
}
static int64_t readnext(void *x, enum ChanStatus st, int64_t result) {
    Work *w=x;
    if (st==CHAN_END) {
        assert(w->i==w->n);
        if (w->end++) return w->i;
    } else {
        assert(st==CHAN_OK && result==w->i++);
    }
    return channel_step(w->c,CHAN_INT,0,0,readnext,w);
}
static int64_t send_first(void *p) { return sendnext(p,CHAN_OK,0); }
static int64_t read_first(void *p) {
    return channel_step(((Work*)p)->c,CHAN_INT,0,0,readnext,p);
}
static int64_t reject_bool(void *p) {
    return channel_step(p,CHAN_BOOL,1,1,readnext,NULL);
}
static int64_t write_after_close(void *x, enum ChanStatus st, int64_t ignored) {
    (void)x;(void)ignored;assert(st==CHAN_CLOSED);return 37;
}
static int64_t closed_write(void *p) {
    return channel_step(p,CHAN_INT,1,9,write_after_close,NULL);
}
static Work *job(Channel *c,ChanClose *owner,int n) {
    Work *w=GC_MALLOC(sizeof *w);*w=(Work){.c=c,.owner=owner,.n=n};return w;
}
static int64_t blocked_next(void *p, enum ChanStatus st, int64_t ignored) {
    (void)ignored;assert(st==CHAN_OK);
    return channel_step(p,CHAN_INT,1,99,write_after_close,NULL);
}
static int64_t blocked_writer(void *p) {
    return channel_step(p,CHAN_INT,1,0,blocked_next,p);
}
static void await_park(Channel *c, int writer) {
    pthread_mutex_lock(&pool_mu);
    while (!(writer?c->writeq.head:c->readq.head)) pthread_cond_wait(pool_done,&pool_mu);
    pthread_mutex_unlock(&pool_mu);
}
int main(int argc,char **argv) {
    pl_init(argc,argv);
    for (int cap=1;cap<=4;cap++) {
        for (int order=0;order<2;order++) {
            ChanClose *owner,*alien;
            Channel *c=channel_new(CHAN_INT,cap,&owner);
            channel_new(CHAN_INT,1,&alien);
            assert(channel_close(c,alien)==CHAN_NOT_OWNER);
            BgJob *writer,*reader;
            if(order){
                writer=pl_job_start(send_first,job(c,owner,257));
                reader=pl_job_start(read_first,job(c,NULL,257));
            }else{
                reader=pl_job_start(read_first,job(c,NULL,257));
                writer=pl_job_start(send_first,job(c,owner,257));
            }
            assert(pl_job_wait(reader,"reader")==257 && pl_job_wait(writer,"writer")==257);
            assert(pl_job_wait(pl_job_start(closed_write,c),"late")==37);
            BgJob *wrong=pl_job_start(reject_bool,c);
            pthread_mutex_lock(&pool_mu);
            while(!wrong->done)pthread_cond_wait(pool_done,&pool_mu);
            assert(wrong->failed&&!strcmp(wrong->err_kind,"channel type"));
            assert(!c->size&&!c->readq.head&&!c->writeq.head&&!channel_pending);
            pthread_mutex_unlock(&pool_mu);
        }
    }
    ChanClose *oc,*oe,*oa,*ob;
    Channel *c=channel_new(CHAN_INT,1,&oc),*e=channel_new(CHAN_INT,1,&oe);
    BgJob *w=pl_job_start(blocked_writer,c);
    await_park(c,1);
    assert(channel_close(c,oc)==CHAN_OK);
    assert(pl_job_wait(w,"blocked writer")==37);
    assert(pl_job_wait(pl_job_start(read_first,job(c,NULL,1)),"drained")==1);
    BgJob *r=pl_job_start(read_first,job(e,NULL,0));
    await_park(e,0);
    assert(channel_close(e,oe)==CHAN_OK && pl_job_wait(r,"EOF")==0);
    Channel *a=channel_new(CHAN_INT,1,&oa),*b=channel_new(CHAN_INT,1,&ob);
    BgJob *r2=pl_job_start(read_first,job(a,NULL,0)),*w2=pl_job_start(blocked_writer,b);
    await_park(a,0);await_park(b,1);
    pool_stop();
    assert(r2->done&&r2->cancelled&&!r2->env && w2->done&&w2->cancelled&&!w2->env);
    assert(!a->readq.head&&!b->writeq.head&&!channel_pending&&!queue_waiting);
    puts("parked writer close, drain, empty-reader EOF, and shutdown detach passed");
    assert(pool_size==1);
    puts("one worker: 8 x 257 FIFO values, stable end, alien close/type/late send rejected");
}
