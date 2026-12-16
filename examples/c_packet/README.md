# Typed C packet ABI

This Linux native example uses the fixed ABI in
[`plain_packet.h`](../../runtime/plain_packet.h). Export a pair of functions
from a trusted C shared library:

```c
uint8_t *plain_packet_example(const PlainPacketHeader *header,
                              const uint8_t *input, size_t input_length,
                              size_t *output_length);
void plain_packet_example_release(uint8_t *owned);
```

The host C struct is exactly `int64_t tag; double scale;` in that order with
the host's natural alignment (do not pack it). This is a C ABI, not a file
or wire format. The function receives two immutable borrowed views: the
struct and the buffer plus its exact byte length. Zero bytes are data.
The views and the writable length slot are valid only until the call
returns. The library cannot retain, free, or modify the input.

```text
set answer to C packet "plain_packet_example" from "example" with 7 and 1.25 and payload.
```

The first argument is a Plain whole-number tag; the second is a decimal
scale. The last argument and assignment destination are standalone byte
buffer names. The quoted names are literal, with symbol prefix
`plain_packet_` and a simple library identifier (not a filesystem path).
C packet symbols have one library and cannot also be declared as scalar
C functions. This is not a pointer, a variadic call, or automatic layout
for arbitrary Plain kinds. Normal scalar C and Python FFI are unchanged.

The call returns NULL for failure (no owned result to release) or one
independently owned allocation, initialized for the reported byte length.
Return a non-NULL owned pointer even if its length is zero. Plain copies
those bytes into an independent buffer and invokes the same library's
`_release` exactly once; it also releases an owned result whose reported
length exceeds 1,048,576 bytes, before returning a `library` error. NULL
results also raise `library`. On failure the destination is unchanged.
No C pointer is exposed to a Plain program. Plain cannot validate the
actual allocation size or make a trusted C library safe if it violates
the ABI. This effect is not allowed in parallel/background work that
must be pure.

The shared library needs to be on the build and execution paths. Use
`LIBRARY_PATH` for native linking and `LD_LIBRARY_PATH` for loading.
Build the Rust compiler and run `bash tools/check_c_packet.sh` from the
repository root. The harness compiles a real fixture library and an
independent C control, then checks the interpreter and both native
compiler paths, including the release log and error behavior.
