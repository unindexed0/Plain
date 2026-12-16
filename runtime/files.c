#if !defined(_WIN32) && !defined(__wasi__)
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif
#include <unistd.h>
#endif
#include <stdlib.h>
/* Files: read a whole file, write or add lines, check and delete. */
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>

#include "plain_rt.h"

char *pl_file_read(const char *path) {
    FILE *f = fopen(nz(path), "rb");
    if (!f) {
#ifdef __wasi__
        pl_fail_kind("file", "I can't read the file \"%s\". Check the path and the WASI host's preopened directories.", nz(path));
#else
        pl_fail_kind("file", "I can't read the file \"%s\".", nz(path));
#endif
    }
    Buf b = {0};
#ifdef __wasi__
    /* The default WASI stack is only 64 KiB; a full-page automatic buffer
     * can exhaust it before even reporting a failed open. */
    char chunk[4096];
#else
    char chunk[65536];
#endif
    size_t n;
    while ((n = fread(chunk, 1, sizeof chunk, f)) > 0) buf_put(&b, chunk, n);
    fclose(f);
    return buf_take(&b);
}

void pl_file_write(const char *path, const char *text, int32_t append) {
    FILE *f = fopen(nz(path), append ? "ab" : "wb");
    if (!f) {
#ifdef __wasi__
        pl_fail_kind("file", "I can't write to the file \"%s\". Check that the WASI host preopens a writable directory.", nz(path));
#else
        pl_fail_kind("file", "I can't write to the file \"%s\".", nz(path));
#endif
    }
    text = nz(text);
    size_t n = strlen(text);
    fwrite(text, 1, n, f);
    if (!n || text[n - 1] != '\n') fputc('\n', f);
    fclose(f);
}

int32_t pl_file_exists(const char *path) {
    struct stat st;
    return stat(nz(path), &st) == 0 && S_ISREG(st.st_mode);
}

void pl_file_delete(const char *path) {
    if (pl_file_exists(path) && remove(nz(path)) != 0) pl_fail_kind("file", "I can't delete the file \"%s\".", nz(path));
}

/* Stage beside the destination. link never replaces an existing entry.
 * Close everything before pl_fail_kind can unwind to a Plain handler. */
void pl_file_copy(const char *src, const char *dst, int64_t size, int64_t limit) {
#if !defined(_WIN32) && !defined(__wasi__)
    if (size > 0 && size <= 1048576 && limit >= 0) {
        FILE *in = fopen(nz(src), "rb");
        dst = nz(dst);
        const char *slash = strrchr(dst, '/');
        size_t dir = slash ? (size_t)(slash - dst + 1) : 0;
        static const char pattern[] = ".plain-copy-XXXXXX";
        char *tmp = malloc(dir + sizeof pattern);
        unsigned char *buf = malloc((size_t)size);
        int ok = 0;
        if (in && tmp && buf) {
            memcpy(tmp, dst, dir);
            memcpy(tmp + dir, pattern, sizeof pattern);
            int fd = mkstemp(tmp);
            if (fd >= 0) {
                FILE *out = fdopen(fd, "wb");
                if (!out) close(fd);
                else {
                    ok = 1;
                    while (limit) {
                        size_t want = (size_t)(limit < size ? limit : size);
                        size_t n = fread(buf, 1, want, in);
                        /* A full count need not mean the stream is error-free. */
                        if (ferror(in) || fwrite(buf, 1, n, out) != n || ferror(out)) {
                            ok = 0;
                            break;
                        }
                        limit -= (int64_t)n;
                        if (n < want) {
                            ok = feof(in);
                            break;
                        }
                    }
                    if (fclose(out)) ok = 0;
                }
                if (fclose(in)) ok = 0;
                in = NULL;
                if (ok) ok = link(tmp, dst) == 0;
                unlink(tmp);
            }
        }
        if (in) fclose(in);
        free(buf);
        free(tmp);
        if (ok) return;
    }
#endif
    pl_fail_kind("file", "I can't copy the file.");
}
