#include <stdio.h>
_Thread_local const char *where = "start";
int main(void) { where = "set"; printf("t3 tls %s\n", where); return 0; }
