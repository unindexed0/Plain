#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <pthread.h>
#include <string.h>
#include <unistd.h>
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include "plain_rt.h"
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static int dispatch(int fd, const char *name, int op, const char *data, size_t n, char **out) {
    if (strcmp(name,"state.txt") || (op != 0 && op != 1)) return EINVAL;
    if (n > 4096) return EFBIG;
    int err = pthread_mutex_lock(&lock);
    if (err) return err;
    off_t pos = 0;
    if (op == 0) {
        Buf b = {0}; char chunk[4096];
        for (;;) {
            ssize_t got = pread(fd, chunk, sizeof chunk, pos);
            if (got < 0 && errno == EINTR) continue;
            if (got < 0) { err = errno; break; }
            if (!got) { *out = buf_take(&b); break; }
            buf_put(&b, chunk, (size_t)got);
            pos += got;
        }
    } else {
        while ((size_t)pos < n) {
            ssize_t put = pwrite(fd, data + pos, n - (size_t)pos, pos);
            if (put < 0 && errno == EINTR) continue;
            if (put <= 0) { err = put ? errno : EIO; break; }
            pos += put;
        }
        if (!err) {
            int r;
            do { r = ftruncate(fd, (off_t)n); } while (r && errno == EINTR);
            if (r) err = errno;
        }
    }
    pthread_mutex_unlock(&lock);
    return err;
}
static int fd(void) {
    const char *value=getenv("PLAIN_PRIVATE_STATE_FD");
    assert(value && *value);
    char *end=NULL;
    long res=strtol(value,&end,10);
    assert(!*end && res>=3 && res<1048576);
    return (int)res;
}
char *pl_test_state_read(void) {
    const char *name="state.txt";
    char *out=NULL;
    if (dispatch(fd(),name,0,NULL,0,&out)) pl_fail_kind("file","I can't read the file \"%s\".",name);
    return out;
}
void pl_test_state_write(const char *value) {
    const char *name="state.txt";
    int append=0;
    size_t n=strlen(value);
    char line[4096];
    if (n>=sizeof(line)) pl_fail_kind("file","Oversize fixture write");
    memcpy(line,value,n);
    if (!n || line[n-1]!='\n') line[n++]='\n';
    if (dispatch(fd(),name,append?2:1,line,n,NULL)) pl_fail_kind("file","I can't write to the file \"%s\".",name);
}
