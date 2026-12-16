#ifndef PLAIN_PACKET_H
#define PLAIN_PACKET_H
#include <stddef.h>
#include <stdint.h>

/* Host C ABI (not a byte-serialized wire format). Both inputs are borrowed
 * and immutable for the duration of a call. Return NULL on failure. A
 * nonnull result is independently owned; its matching release must accept
 * that exact pointer once, including when the length is zero or rejected. */
typedef struct PlainPacketHeader {
    int64_t tag;
    double scale;
} PlainPacketHeader;
typedef uint8_t *(*PlainPacketCall)(const PlainPacketHeader *, const uint8_t *,
                                    size_t input_length, size_t *output_length);
typedef void (*PlainPacketRelease)(uint8_t *);

#endif
