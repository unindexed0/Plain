/* The helpers LLVM 18 calls for setjmp/longjmp in WebAssembly (the Emscripten ABI, with WebAssembly
 * exceptions carrying the longjmp). One thread, so plain globals are enough. */
#if __clang_major__ < 19
#include <stdint.h>
#include <stdlib.h>

typedef struct {
    uintptr_t id;
    uint32_t label;
} Entry;

static uint32_t next_id, temp;

uint32_t getTempRet0(void) { return temp; }

Entry *saveSetjmp(uintptr_t *env, uint32_t label, Entry *table, uint32_t size) {
    env[0] = ++next_id;
    for (uint32_t i = 0; i < size; i++)
        if (table[i].id == 0) {
            table[i].id = next_id;
            table[i].label = label;
            table[i + 1].id = 0;
            temp = size;
            return table;
        }
    size *= 2;
    table = realloc(table, sizeof(Entry) * (size + 1));
    table[size / 2].id = 0;
    table = saveSetjmp(env, label, table, size);
    temp = size;
    return table;
}

uint32_t testSetjmp(uintptr_t id, Entry *table, uint32_t size) {
    for (uint32_t i = 0; i < size && table[i].id; i++)
        if (table[i].id == id) return table[i].label;
    return 0;
}

static struct {
    void *env;
    int val;
} longjmp_args;

void __wasm_longjmp(void *env, int val) {
    longjmp_args.env = env;
    longjmp_args.val = val;
    __builtin_wasm_throw(1, &longjmp_args);
}
#endif
