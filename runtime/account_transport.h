#ifndef PL_ACCOUNT_TRANSPORT_H
#define PL_ACCOUNT_TRANSPORT_H
#include <stddef.h>
#include <sys/types.h>

#define PL_ACCOUNT_FRAME 65536
typedef struct {
    int socket;
    pid_t child;
} PlAccountTransport;

/* Use under the exclusive account-owner lock. Initialize before web workers;
   close only after they have joined. No reconnect after an I/O failure. */
int pl_account_transport_open(PlAccountTransport *, const char *python, const char *bootstrap);
int pl_account_transport_call(PlAccountTransport *, const char *, char *, size_t);
void pl_account_transport_close(PlAccountTransport *);
#endif
