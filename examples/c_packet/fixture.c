#include "plain_packet.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* Test-only instrumentation: one outstanding allocation per process. */
static uint8_t *live;

uint8_t *plain_packet_fixture(const PlainPacketHeader *h, const uint8_t *incoming,
                              size_t n, size_t *out) {
    if (h->tag == -1) return NULL;
    if (live || h->scale != 1.25) abort();
    if (h->tag == 0) {
        if (n) abort();
        *out = 0;
        return live = malloc(1);
    }
    if (n != 3 || incoming[0] != 42 || incoming[1] != 0 || incoming[2] != 255) abort();
    if (h->tag != 7 && h->tag != -2) abort();
    live = malloc(5);
    if (!live) abort();
    memcpy(live, (uint8_t[]){7, incoming[1], incoming[2], incoming[0], 125}, 5);
    *out = h->tag == -2 ? 1048577 : 5;
    return live;
}

void plain_packet_fixture_release(uint8_t *p) {
    if (!p || p != live) abort();
    live = NULL;
    memset(p, 99, 1);
    free(p);
    const char *name = getenv("PACKET_RELEASE_LOG");
    if (!name) abort();
    FILE *f = fopen(name, "ab");
    if (!f) abort();
    if (fputs("release\n", f) < 0 || fclose(f)) abort();
}
