#include "account_app.h"
#include "account_transport.h"
#include <pthread.h>
#include <string.h>
#include <stdlib.h>
#include <sys/stat.h>
#include <unistd.h>
#include "plain_rt.h"
#include "json.h"

static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static PlAccountTransport transport = {.socket = -1};
static const char *python, *bootstrap, *initialize;
static int configured, started, available;
static const char *signup_role;

int pl_account_app_configure(const char *interpreter, const char *worker, const char *frame) {
    pthread_mutex_lock(&lock);
    int ok = !configured && !started && interpreter && worker && frame;
    if (ok) {
        python = interpreter;
        bootstrap = worker;
        initialize = frame;
        configured = 1;
    }
    pthread_mutex_unlock(&lock);
    return ok;
}

int pl_account_app_configured(void) { return configured; }
const char *pl_account_signup_role(void) { return signup_role; }

int pl_account_app_from_environment(void) {
    const char *interpreter = getenv("PLAIN_MFA_PYTHON");
    const char *worker = getenv("PLAIN_MFA_PROVIDER");
    const char *database = getenv("PLAIN_MFA_DATABASE");
    const char *origin = getenv("PLAIN_MFA_ORIGIN");
    const char *role = getenv("PLAIN_MFA_SIGNUP_ROLE");
    struct stat file;
    if (!interpreter || !worker || !database || !origin ||
        interpreter[0] != '/' || worker[0] != '/' || database[0] != '/' ||
        lstat(worker, &file) != 0 || !S_ISREG(file.st_mode) || file.st_uid != geteuid() ||
        (file.st_mode & 0022) || (role && (!*role || strlen(role) > 128))) return 0;
    Buf args = {0};
    buf_puts(&args, "[\"initialize\","); json_text(&args, database);
    buf_putc(&args, ','); json_text(&args, origin); buf_putc(&args, ']');
    signup_role = role;
    return pl_account_app_configure(interpreter, worker, args.p);
}

int pl_account_app_start(void) {
    pthread_mutex_lock(&lock);
    int result = !configured;
    if (configured && !started) {
        char response[128];
        available = pl_account_transport_open(&transport, python, bootstrap)
            && pl_account_transport_call(&transport, initialize, response, sizeof response)
            && !strcmp(response, "[\"ready\", null]");
        if (!available) pl_account_transport_close(&transport);
        result = available;
    }
    started = 1;
    pthread_mutex_unlock(&lock);
    return result;
}

int pl_account_app_call(const char *request, char *response, size_t capacity) {
    if (!response || !capacity) return 0;
    response[0] = 0;
    pthread_mutex_lock(&lock);
    if (available && !pl_account_transport_call(&transport, request, response, capacity)) {
        available = 0;
        pl_account_transport_close(&transport);
    }
    int ok = available;
    pthread_mutex_unlock(&lock);
    return ok;
}

void pl_account_app_stop(void) {
    pthread_mutex_lock(&lock);
    available = 0;
    pl_account_transport_close(&transport);
    pthread_mutex_unlock(&lock);
}
