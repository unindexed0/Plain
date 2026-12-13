/* WebAssembly has no Boehm GC: memory comes from malloc and is given back when the program ends.
 * Fine for programs that run and finish, as WebAssembly programs mostly do. */
#ifndef PLAIN_WASM_GC_H
#define PLAIN_WASM_GC_H
#include <stdlib.h>
#define GC_MALLOC(n) calloc(1, (n))
#define GC_MALLOC_ATOMIC(n) malloc(n)
#define GC_MALLOC_UNCOLLECTABLE(n) calloc(1, (n))
#define GC_REALLOC(p, n) realloc((p), (n))
#define GC_FREE(p) free(p)
#define GC_INIT() ((void)0)
#define GC_set_all_interior_pointers(x) ((void)0)
#define GC_set_warn_proc(x) ((void)0)
#define GC_expand_hp(x) ((void)0)
#define GC_set_free_space_divisor(x) ((void)0)
#define GC_base(p) ((void *)0)    /* so texts are never grown in place */
#define GC_allow_register_threads() ((void)0)
#endif
