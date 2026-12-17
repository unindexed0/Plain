#ifndef PL_ACCOUNT_APP_H
#define PL_ACCOUNT_APP_H
#include <stddef.h>

/* Private native app integration. Configure once before starting web workers
   with absolute trusted executable/module paths and server-generated JSON. */
int pl_account_app_configure(const char *, const char *, const char *);
int pl_account_app_start(void);
int pl_account_app_call(const char *, char *, size_t);
void pl_account_app_stop(void);
#endif
