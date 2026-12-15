#define main benchmark_main
#include "gc-list-slice.c"
#undef main
#include <assert.h>
int main(void) {
    uint64_t value = 42;
    assert(!elapsed(100, 0, &value) && value == 42);
    assert(!elapsed(0, 100, &value) && value == 42);
    assert(!elapsed(100, 99, &value) && value == 42);
    assert(elapsed(100, 100, &value) && value == 0);
    assert(elapsed(100, 101, &value) && value == 1);
}
