#include <stdio.h>
#include <gc.h>
int main(void) {
    GC_set_all_interior_pointers(1);
    GC_INIT();
    char *p = GC_MALLOC(100);
    p[0] = 'x';
    printf("t2 gc %c\n", p[0]);
    return 0;
}
