/* setjmp and longjmp for WebAssembly: LLVM turns them into WebAssembly exceptions (-wasm-enable-sjlj);
 * the helpers it calls are in sjlj.c. */
#ifndef PLAIN_WASM_SETJMP_H
#define PLAIN_WASM_SETJMP_H
typedef unsigned long jmp_buf[8];
int setjmp(jmp_buf) __attribute__((returns_twice));
void longjmp(jmp_buf, int) __attribute__((noreturn));
#define _setjmp setjmp
#endif
