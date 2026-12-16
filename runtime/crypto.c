/* Passwords and secrets: SHA-256, HMAC, PBKDF2 and random bytes from the system.
 * "x hashed as a password" gives "pbkdf2-sha256$600000$<salt>$<key>" (hex), the same text the interpreter
 * makes with hashlib.pbkdf2_hmac, so either one can check a hash the other made. */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#if defined(__wasi__)
#include <unistd.h>
#elif defined(_WIN32)
#include <windows.h>
#include <bcrypt.h>
#else
#include <sys/random.h> /* getrandom on Linux, getentropy on macOS */
#endif

#include "plain_rt.h"

typedef struct {
    uint32_t h[8];
    uint64_t len;
    uint8_t buf[64];
    int used;
} Sha;

static const uint32_t K[64] = {
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5, 0xd807aa98, 0x12835b01,
    0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc,
    0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da, 0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147,
    0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070, 0x19a4c116, 0x1e376c08,
    0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3, 0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208,
    0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2};

#define ROR(x, n) (((x) >> (n)) | ((x) << (32 - (n))))

static void block(Sha *s, const uint8_t *p) {
    uint32_t w[64], v[8];
    for (int i = 0; i < 16; i++) w[i] = (uint32_t)p[4 * i] << 24 | (uint32_t)p[4 * i + 1] << 16 | (uint32_t)p[4 * i + 2] << 8 | p[4 * i + 3];
    for (int i = 16; i < 64; i++) {
        uint32_t s0 = ROR(w[i - 15], 7) ^ ROR(w[i - 15], 18) ^ (w[i - 15] >> 3);
        uint32_t s1 = ROR(w[i - 2], 17) ^ ROR(w[i - 2], 19) ^ (w[i - 2] >> 10);
        w[i] = w[i - 16] + s0 + w[i - 7] + s1;
    }
    uint32_t a = s->h[0], b = s->h[1], c = s->h[2], d = s->h[3], e = s->h[4], f = s->h[5], g = s->h[6], h = s->h[7];
    for (int i = 0; i < 64; i++) {
        uint32_t t1 = h + (ROR(e, 6) ^ ROR(e, 11) ^ ROR(e, 25)) + ((e & f) ^ (~e & g)) + K[i] + w[i];
        uint32_t t2 = (ROR(a, 2) ^ ROR(a, 13) ^ ROR(a, 22)) + ((a & b) ^ (a & c) ^ (b & c));
        h = g, g = f, f = e, e = d + t1, d = c, c = b, b = a, a = t1 + t2;
    }
    v[0] = a, v[1] = b, v[2] = c, v[3] = d, v[4] = e, v[5] = f, v[6] = g, v[7] = h;
    for (int i = 0; i < 8; i++) s->h[i] += v[i];
}

static void sha_init(Sha *s) {
    static const uint32_t start[8] = {0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
                                      0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19};
    memcpy(s->h, start, sizeof start);
    s->len = 0;
    s->used = 0;
}

static void sha_add(Sha *s, const uint8_t *p, size_t n) {
    s->len += n;
    while (n) {
        size_t room = (size_t)(64 - s->used), take = room < n ? room : n;
        memcpy(s->buf + s->used, p, take);
        s->used += (int)take, p += take, n -= take;
        if (s->used == 64) {
            block(s, s->buf);
            s->used = 0;
        }
    }
}

static void sha_end(Sha *s, uint8_t out[32]) {
    uint64_t bits = s->len * 8;
    uint8_t pad = 0x80, zero = 0, len[8];
    sha_add(s, &pad, 1);
    while (s->used != 56) sha_add(s, &zero, 1);
    for (int i = 0; i < 8; i++) len[i] = (uint8_t)(bits >> (56 - 8 * i));
    sha_add(s, len, 8);
    for (int i = 0; i < 8; i++)
        for (int j = 0; j < 4; j++) out[4 * i + j] = (uint8_t)(s->h[i] >> (24 - 8 * j));
}

/* HMAC-SHA256 with the key's inner and outer states prepared once (PBKDF2 calls it many times) */
typedef struct {
    Sha inner, outer;
} Hmac;

static void hmac_key(Hmac *m, const uint8_t *key, size_t n) {
    uint8_t k[64] = {0}, pad[64];
    if (n > 64) {
        Sha s;
        sha_init(&s);
        sha_add(&s, key, n);
        sha_end(&s, k);
    } else {
        memcpy(k, key, n);
    }
    for (int i = 0; i < 64; i++) pad[i] = k[i] ^ 0x36;
    sha_init(&m->inner);
    sha_add(&m->inner, pad, 64);
    for (int i = 0; i < 64; i++) pad[i] = k[i] ^ 0x5c;
    sha_init(&m->outer);
    sha_add(&m->outer, pad, 64);
}

static void hmac(const Hmac *m, const uint8_t *msg, size_t n, uint8_t out[32]) {
    Sha s = m->inner;
    uint8_t inner[32];
    sha_add(&s, msg, n);
    sha_end(&s, inner);
    s = m->outer;
    sha_add(&s, inner, 32);
    sha_end(&s, out);
}

int pl_hmac_sha256_matches(const char *key, const void *payload, size_t n, const char *signature) {
    if (!*key || strlen(signature) != 71 || strncmp(signature, "sha256=", 7)) return 0;
    Hmac h;
    uint8_t digest[32];
    hmac_key(&h, (const uint8_t *)key, strlen(key));
    hmac(&h, payload, n, digest);
    static const char digits[] = "0123456789abcdef";
    unsigned diff = 0;
    for (size_t i = 0; i < sizeof digest; i++) {
        diff |= (unsigned)(signature[7 + 2 * i] ^ digits[digest[i] >> 4]);
        diff |= (unsigned)(signature[8 + 2 * i] ^ digits[digest[i] & 15]);
    }
    return diff == 0;
}

void pl_hmac_sha256_hex(const void *key, size_t key_n, const void *payload, size_t n, char out[65]) {
    static const char hex[] = "0123456789abcdef";
    Hmac h;
    uint8_t digest[32];
    hmac_key(&h, key, key_n);
    hmac(&h, payload, n, digest);
    for (size_t i = 0; i < sizeof digest; i++) {
        out[2 * i] = hex[digest[i] >> 4];
        out[2 * i + 1] = hex[digest[i] & 15];
    }
    out[64] = 0;
}

/* PBKDF2-HMAC-SHA256 with one block of output: the 32 bytes a password hash keeps */
static void pbkdf2(const char *password, const uint8_t *salt, size_t salt_n, long iterations, uint8_t out[32]) {
    Hmac m;
    hmac_key(&m, (const uint8_t *)password, strlen(password));
    uint8_t first[64 + 4], u[32];
    memcpy(first, salt, salt_n);
    first[salt_n] = 0, first[salt_n + 1] = 0, first[salt_n + 2] = 0, first[salt_n + 3] = 1;
    hmac(&m, first, salt_n + 4, u);
    memcpy(out, u, 32);
    for (long i = 1; i < iterations; i++) {
        hmac(&m, u, 32, u);
        for (int j = 0; j < 32; j++) out[j] ^= u[j];
    }
}

/* bytes from the system's secure random source */
void pl_random_bytes(void *p, size_t n) {
    uint8_t *b = p;
    while (n) {
#if defined(__wasi__)
        size_t got = n < 256 ? n : 256;
        if (getentropy(b, got) != 0) pl_fail_kind("failure", "The system gave no random bytes.");
#elif defined(_WIN32)
        size_t got = n < 0x10000000 ? n : 0x10000000;
        if (BCryptGenRandom(NULL, b, (ULONG)got, BCRYPT_USE_SYSTEM_PREFERRED_RNG) != 0)
            pl_fail_kind("failure", "The system gave no random bytes.");
#elif defined(__APPLE__)
        size_t got = n < 256 ? n : 256;
        if (getentropy(b, got) != 0) pl_fail_kind("failure", "The system gave no random bytes.");
#else
        ssize_t got = getrandom(b, n, 0);
        if (got <= 0) pl_fail_kind("failure", "The system gave no random bytes.");
#endif
        b += got, n -= (size_t)got;
    }
}

static void hex(const uint8_t *p, size_t n, char *out) {
    for (size_t i = 0; i < n; i++) sprintf(out + 2 * i, "%02x", p[i]);
}

static int unhex(const char *s, uint8_t *out, size_t n) {
    for (size_t i = 0; i < n; i++) {
        unsigned v;
        if (sscanf(s + 2 * i, "%2x", &v) != 1) return 0;
        out[i] = (uint8_t)v;
    }
    return 1;
}

#define ITERATIONS 600000

char *pl_password_hash(const char *password) {
    uint8_t salt[16], key[32];
    pl_random_bytes(salt, sizeof salt);
    pbkdf2(nz(password), salt, sizeof salt, ITERATIONS, key);
    char out[160], salt_hex[33], key_hex[65];
    hex(salt, sizeof salt, salt_hex);
    hex(key, sizeof key, key_hex);
    snprintf(out, sizeof out, "pbkdf2-sha256$%d$%s$%s", ITERATIONS, salt_hex, key_hex);
    return pl_strdup(out);
}

/* "password matches the password hash h": any text that is not such a hash matches nothing */
int32_t pl_password_check(const char *password, const char *stored) {
    const char *s = nz(stored);
    long iterations;
    char salt_hex[33], key_hex[65];
    if (strncmp(s, "pbkdf2-sha256$", 14) != 0 ||
        sscanf(s + 14, "%ld$%32[0-9a-f]$%64[0-9a-f]", &iterations, salt_hex, key_hex) != 3 ||
        strlen(salt_hex) != 32 || strlen(key_hex) != 64 || iterations < 1 || iterations > 10000000)
        return 0;
    char again[160];
    snprintf(again, sizeof again, "pbkdf2-sha256$%ld$%s$%s", iterations, salt_hex, key_hex);
    if (strcmp(again, s) != 0) return 0;   /* exactly this form, nothing before or after */
    uint8_t salt[16], want[32], got[32];
    if (!unhex(salt_hex, salt, 16) || !unhex(key_hex, want, 32)) return 0;
    pbkdf2(nz(password), salt, 16, iterations, got);
    uint8_t diff = 0;
    for (int i = 0; i < 32; i++) diff |= got[i] ^ want[i];   /* the same time for any difference */
    return diff == 0;
}

/* Account links are bearer secrets, never ordinary 30-bit random IDs. */
char *pl_link_nonce(void) {
    unsigned char bytes[32];
    pl_random_bytes(bytes, sizeof bytes);
    char *result = pl_alloc_text(65);
    hex(bytes, sizeof bytes, result);
    return result;
}

char *pl_link_digest(const char *token) {
    if (strlen(token) != 64 || strspn(token, "0123456789abcdef") != 64) return "";
    static const char domain[] = "Plain account links v1";
    char *digest = pl_alloc_text(65);
    pl_hmac_sha256_hex(domain, sizeof domain - 1, token, 64, digest);
    return digest;
}

const char *pl_account_link_origin(void) {
    const char *s = getenv("PLAIN_PUBLIC_ORIGIN");
    if (s && !strncmp(s, "https://", 8)) {
        const char *p = s + 8;
        size_t host = strspn(p, "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-");
        p += host;
        if (*p == ':') {
            size_t digits = strspn(++p, "0123456789");
            if (!digits || digits > 5) host = 0;
            p += digits;
        }
        if (host && !*p) return s;
    }
    pl_fail_kind("email", "PLAIN_PUBLIC_ORIGIN must be an HTTPS origin for account links.");
}
