#include <assert.h>
#include "http_preview.h"
#include <unistd.h>
#include <fcntl.h>

#define PL_CURLINFO_OS_ERRNO 0x200019
struct CURLMsg {int msg; CURL *easy; union {void *unused; CURLcode result;} data;};
struct curl_waitfd {int fd;short events,revents;};
extern int GC_thread_is_registered(void);
enum State {FREE,QUEUED,LIVE,QUARANTINED};
typedef struct {
 enum State state;
 char *url;
 const char *file;
 int line;
 long platform_errno;
 int prepare_failed;
 void *job;
 HttpResponse response;
 HttpTransfer transfer;
} Request;
static Request requests[PL_HTTP_SLOTS];
static pthread_mutex_t mu=PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t cv=PTHREAD_COND_INITIALIZER;
enum OwnerPhase { OWNER_STARTING, OWNER_ACCEPTING, OWNER_STOPPING, OWNER_RETIRED };
/* Exactly one owner generation per process; retirement is permanent. */
static enum OwnerPhase phase;
static CURLM *quarantined_multi;
static int fd[2];

static void wake(void){
 // Nonblocking. Full pipe or hard write failure only loses a hint.
 (void)write(fd[1],"x",1);
}
/* A slot is unavailable until owner publication and worker dequeue. */
static void *submit(char *url,const char *file,int line){
 pthread_mutex_lock(&mu);
 void *found=NULL;
 if(phase==OWNER_ACCEPTING&&!quarantined_multi)
 for(int i=0;i<PL_HTTP_SLOTS;i++)if(requests[i].state==FREE){
  found=pl_http_pool_reserve(i);
  if(found)requests[i]=(Request){.state=QUEUED,.url=url,.job=found,.file=file,.line=line};
  if(found){wake();break;}
 }
 pthread_mutex_unlock(&mu);return found;
}
static void done(Request *r,int cancel){
 assert(r->state==QUARANTINED||(!r->transfer.easy&&!r->transfer.headers));
 char *body=NULL;
 HttpFailure *failure=NULL;
 if(!cancel){
  if(r->prepare_failed||r->response.rc||r->response.status>=400){
   failure=pl_alloc(sizeof *failure);
   HttpFailureKind kind=r->prepare_failed?HTTP_PREPARE:r->response.rc?HTTP_TRANSPORT:HTTP_STATUS;
   *failure=(HttpFailure){kind,r->url,r->file,r->line,r->response.rc,r->response.status,r->platform_errno};
  }else body=buf_take(&r->response.body);
 }
 pthread_mutex_lock(&mu);
 assert((r->state==LIVE||r->state==QUARANTINED)&&r->job);
 if(!pl_http_pool_publish((unsigned)(r-requests),r->job,body,failure))abort();
 if(r->state==QUARANTINED){
  /* Keep the callback target address live, but this multi will no longer
   * perform a request. Drop the retained Plain-side body allocation. */
  r->response.body=(Buf){0};r->job=NULL;
 }else *r=(Request){0};
 pthread_mutex_unlock(&mu);
}
static int release(CURLM *m,Request *r){
 if(pl_curl_multi.remove_handle(m,r->transfer.easy))return 0;
 release_request(&r->transfer);return 1;
}

/* A hard multi error stops admission. Never replay an admitted GET. If
 * detach cannot be proven, keep the curl handle and callback storage alive
 * rather than free a possibly attached handle. This quarantines at most
 * one reactor and two transfers until process exit. */
static void drain_broken(CURLM *m){
 pthread_mutex_lock(&mu);phase=OWNER_RETIRED;pthread_mutex_unlock(&mu);
 int quarantine=0;
 for(int i=0;i<PL_HTTP_SLOTS;i++){
  pthread_mutex_lock(&mu);Request *r=&requests[i];
  if(r->state==FREE||r->state==QUARANTINED){pthread_mutex_unlock(&mu);continue;}
  r->state=LIVE;pthread_mutex_unlock(&mu);
  if(r->transfer.easy&&!release(m,r)){
   pthread_mutex_lock(&mu);r->state=QUARANTINED;pthread_mutex_unlock(&mu);
   quarantine=1;
  }
  r->response.rc=2;
  done(r,0);
 }
 if(quarantine||pl_curl_multi.cleanup(m)){
  pthread_mutex_lock(&mu);quarantined_multi=m;pthread_mutex_unlock(&mu);
 }
}
static void *run_owner(void *arg){
 CURLM *m=NULL;
 if(GC_thread_is_registered()){
  pthread_once(&curl_once,net_start);
  if(pl_curl_multi.init&&pl_curl_multi.async_dns)m=pl_curl_multi.init();
 }
 pthread_mutex_lock(&mu);phase=m?OWNER_ACCEPTING:OWNER_RETIRED;pthread_cond_broadcast(&cv);pthread_mutex_unlock(&mu);
 if(!m)return NULL;
 for(;;){
  pthread_mutex_lock(&mu);int stopping=phase!=OWNER_ACCEPTING;
  for(int i=0;i<PL_HTTP_SLOTS;i++){
   Request *r=&requests[i];
   if(r->state==FREE)continue;
   int cancelled=pl_http_pool_abandoned(i,r->job);
   if(r->state==LIVE&&!stopping&&!cancelled)continue;
     enum State old=r->state;
   r->state=LIVE;
   pthread_mutex_unlock(&mu);
   if(stopping||cancelled){
    if(old==LIVE&&!release(m,r)){drain_broken(m);return NULL;}
    done(r,1);
   }else{
    r->transfer.easy=curl_easy_init();
    if(!r->transfer.easy) {
     r->response.rc=2;done(r,0);
    }else if(!stage_request(&r->transfer,&r->response,r->url,NULL,NULL,60,NULL,NULL)
             ||pl_curl_multi.add_handle(m,r->transfer.easy)){
     release_request(&r->transfer);r->prepare_failed=1;done(r,0);
    }
   }
   pthread_mutex_lock(&mu);
  }
  pthread_mutex_unlock(&mu);
  if(stopping)break;
  int running,n;
  if(pl_curl_multi.perform(m,&running)){drain_broken(m);return NULL;}
  struct CURLMsg *msg;
  while((msg=pl_curl_multi.info_read(m,&n))){
   for(int i=0;i<PL_HTTP_SLOTS;i++){
    Request *r=&requests[i];
    pthread_mutex_lock(&mu);int hit=r->state==LIVE&&r->transfer.easy==msg->easy;pthread_mutex_unlock(&mu);
    if(!hit)continue;
    if(msg->msg!=1){drain_broken(m);return NULL;}
    capture_response(&r->response,r->transfer.easy,msg->data.result);
    if(curl_easy_getinfo(r->transfer.easy,PL_CURLINFO_OS_ERRNO,&r->platform_errno)!=CURLE_OK)r->platform_errno=-1;
    if(!release(m,r)){drain_broken(m);return NULL;}
    done(r,0);break;
   }
  }
  struct curl_waitfd p={fd[0],1,0};
  if(pl_curl_multi.poll(m,&p,1,50,&n)){drain_broken(m);return NULL;}
  if(p.revents&1){char bytes[32];(void)read(fd[0],bytes,sizeof bytes);}
 }
 int rc=pl_curl_multi.cleanup(m);
 pthread_mutex_lock(&mu);if(rc)quarantined_multi=m;phase=OWNER_RETIRED;pthread_mutex_unlock(&mu);
 return NULL;
}

static pthread_once_t once_owner=PTHREAD_ONCE_INIT;
static pthread_t dedicated;
static void shutdown_owner(void){
 pthread_mutex_lock(&mu);
 if(phase==OWNER_ACCEPTING)phase=OWNER_STOPPING;
 wake();
 pthread_mutex_unlock(&mu);
 pthread_join(dedicated,NULL);close(fd[0]);close(fd[1]);
}
static void start_owner(void){
 if(pipe(fd))goto retired;
 for(int i=0;i<2;i++)if(fcntl(fd[i],F_SETFL,O_NONBLOCK)<0)goto fail;
 if(pthread_create(&dedicated,NULL,run_owner,NULL))goto fail;
 pthread_mutex_lock(&mu);while(phase==OWNER_STARTING)pthread_cond_wait(&cv,&mu);
 int ok=phase==OWNER_ACCEPTING;pthread_mutex_unlock(&mu);
 if(ok){if(!atexit(shutdown_owner))return;shutdown_owner();return;}
 pthread_join(dedicated,NULL);
fail:
 close(fd[0]);close(fd[1]);
retired:
 pthread_mutex_lock(&mu);phase=OWNER_RETIRED;pthread_mutex_unlock(&mu);
}
void *pl_job_start_http_probe(int64_t (*stock)(void *),void *env,char *url,const char *file,int32_t line){
 if(pl_http_pool_ready())pthread_once(&once_owner,start_owner);
 void *j=submit(url,file,line);
 return j?j:pl_job_start(stock,env);
}
