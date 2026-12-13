/* WebAssembly (WASI) runs one thread: creating one fails, so the runtime does the work itself, in order,
 * which gives the same results ("at the same time" and "in the background" are checked to allow this). */
#ifndef PLAIN_WASM_PTHREAD_H
#define PLAIN_WASM_PTHREAD_H
typedef int pthread_t;
typedef int pthread_mutex_t;
typedef int pthread_cond_t;
typedef int pthread_once_t;
typedef int pthread_attr_t;
#define PTHREAD_MUTEX_INITIALIZER 0
#define PTHREAD_COND_INITIALIZER 0
#define PTHREAD_ONCE_INIT 0
static inline int pthread_create(pthread_t *t, const pthread_attr_t *a, void *(*f)(void *), void *arg) {
    (void)t, (void)a, (void)f, (void)arg;
    return 11; /* EAGAIN */
}
static inline int pthread_join(pthread_t t, void **r) { (void)t, (void)r; return 0; }
static inline int pthread_detach(pthread_t t) { (void)t; return 0; }
static inline int pthread_mutex_init(pthread_mutex_t *m, const void *a) { (void)m, (void)a; return 0; }
static inline int pthread_mutex_destroy(pthread_mutex_t *m) { (void)m; return 0; }
static inline int pthread_mutex_lock(pthread_mutex_t *m) { (void)m; return 0; }
static inline int pthread_mutex_unlock(pthread_mutex_t *m) { (void)m; return 0; }
static inline int pthread_cond_wait(pthread_cond_t *c, pthread_mutex_t *m) { (void)c, (void)m; return 0; }
static inline int pthread_cond_signal(pthread_cond_t *c) { (void)c; return 0; }
static inline int pthread_cond_broadcast(pthread_cond_t *c) { (void)c; return 0; }
static inline int pthread_once(pthread_once_t *o, void (*f)(void)) {
    if (!*o) *o = 1, f();
    return 0;
}
#endif
