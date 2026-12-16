#define _GNU_SOURCE
#include "../runtime/libs.h"
#include <assert.h>

int main(int argc, char **argv) {
    assert(argc == 2);
    const char *const libraries[] = {argv[1], NULL};
    const char *const missing[] = {"plain_test_value", "plain_test_missing", NULL};
    const char *const available[] = {"plain_test_value", NULL};
    void *slots[2] = {NULL, NULL};

    assert(!pl_load_functions(libraries, missing, slots));
    assert(!dlopen(argv[1], RTLD_NOW | RTLD_NOLOAD));
    assert(!slots[0] && !slots[1]);

    assert(pl_load_functions(libraries, available, slots));
    int (*value)(void) = (int (*)(void))slots[0];
    assert(value() == 17);
    void *loaded = dlopen(argv[1], RTLD_NOW | RTLD_NOLOAD);
    assert(loaded);
    dlclose(loaded);
    assert(value() == 17);
}
