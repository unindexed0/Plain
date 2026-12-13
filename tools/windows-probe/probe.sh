#!/bin/sh
# Build small programs for Windows, from plain C up to a Plain program, to find where Windows programs break.
# Each is built three ways: as plain builds it now, with emulated thread-local memory (-femulated-tls, as GCC does
# on MinGW), and linked with lld. Usage: PLAIN_WINDOWS_GC=... sh tools/windows-probe/probe.sh OUT
set -u
out=$1
mkdir -p "$out"
here=$(dirname "$0")
root=$(cd "$here/../.." && pwd)
gc=$PLAIN_WINDOWS_GC
plain="$root/compiler-rs/target/release/plain"
echo 'say "t5 plain".' > "$out/t5.eng"
"$plain" ir "$out/t5.eng" | sed 's/@_setjmp(ptr \(%[A-Za-z0-9_.]*\))/@_setjmp(ptr \1, ptr null)/; s/declare i32 @_setjmp(ptr)/declare i32 @_setjmp(ptr, ptr)/' > "$out/t5.ll"

for way in now emutls lld; do
  extra=""
  link=""
  [ "$way" = emutls ] && extra="-femulated-tls"
  [ "$way" = lld ] && link="-fuse-ld=lld"
  cc() { clang --target=x86_64-w64-mingw32 -D__USE_MINGW_ANSI_STDIO=1 -O2 $extra -I "$gc/include" -I "$root/runtime" "$@"; }
  cc "$here/t1_hello.c" $link -static -o "$out/t1_hello_$way.exe" && echo "built t1 $way"
  cc "$here/t3_tls.c" $link -static -o "$out/t3_tls_$way.exe" && echo "built t3 $way"
  objs=""
  for f in core text list map files json crypto pattern time jsonpath; do
    cc -c "$root/runtime/$f.c" -o "$out/$f.$way.o" && objs="$objs $out/$f.$way.o"
  done
  cc "$here/t4_runtime.c" $objs $link -L "$gc/lib" -static -lgc -lbcrypt -lpthread -lm -o "$out/t4_runtime_$way.exe" && echo "built t4 $way"
  cc -Wno-override-module "$out/t5.ll" $objs $link -L "$gc/lib" -static -lgc -lbcrypt -lpthread -lm -o "$out/t5_plain_$way.exe" && echo "built t5 $way"
done
cc() { clang --target=x86_64-w64-mingw32 -O2 -I "$gc/include" "$@"; }
cc "$here/t2_gc.c" -L "$gc/lib" -static -lgc -lpthread -o "$out/t2_gc.exe" && echo built t2
ls -la "$out"/*.exe
