#ifndef PL_HTTP_PREVIEW_H
#define PL_HTTP_PREVIEW_H

/* Linux-only internal runtime boundary. None of these functions is emitted
 * by either stock compiler. GC-scanned handles/capsules remain owner-rooted
 * before publication and caller-rooted afterwards. */
enum { PL_HTTP_SLOTS = 2 };
typedef enum { HTTP_TRANSPORT, HTTP_STATUS, HTTP_PREPARE } HttpFailureKind;
typedef struct {
 HttpFailureKind kind;
 const char *url;
 const char *file;
 int line;
 int curl_result;
 long status, platform_errno;
} HttpFailure;

void *pl_job_start(int64_t (*stock)(void *), void *env);
int pl_http_pool_ready(void);
void *pl_http_pool_reserve(unsigned slot);
int pl_http_pool_abandoned(unsigned slot, const void *job);
int pl_http_pool_publish(unsigned slot, void *job, char *body, const HttpFailure *failure);
#endif
