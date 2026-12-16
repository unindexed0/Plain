#include "plain_packet.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

extern uint8_t *plain_packet_fixture(const PlainPacketHeader *, const uint8_t *, size_t, size_t *);
extern void plain_packet_fixture_release(uint8_t *);

int main(void) {
    PlainPacketHeader h = {7, 1.25};
    const uint8_t input[] = {42, 0, 255};
    uint8_t copy[5] = {0};
    size_t length = 0;
    uint8_t *result = plain_packet_fixture(&h, input, sizeof input, &length);
    assert(result && length == sizeof copy);
    memcpy(copy, result, length);
    plain_packet_fixture_release(result);
    for (size_t i = 0; i < length; i++) printf("%u\n", copy[i]);
    printf("%u\n", input[0]);
    return 0;
}
