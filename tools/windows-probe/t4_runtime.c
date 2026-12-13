#include <stdio.h>
#include "plain_rt.h"
void pl_init(int argc, char **argv);
void pl_say_text(const char *s);
int main(int argc, char **argv) {
    printf("t4 before init\n");
    fflush(stdout);
    pl_init(argc, argv);
    printf("t4 after init\n");
    fflush(stdout);
    pl_file = "probe.eng";
    printf("t4 tls ok\n");
    return 0;
}
