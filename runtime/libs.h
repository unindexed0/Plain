/* libcurl and SQLite, loaded when a program first needs them instead of linked in.
 *
 * So building a program needs neither library (nor its headers), and a program that never reaches the network
 * or a database runs on a computer without them. macOS has both; almost every Linux has both. The names below
 * are the libraries' own functions and constants (their numbers are part of their stable ABI), so the code that
 * uses them reads as it would with <curl/curl.h> and <sqlite3.h>. A program that needs a library the computer
 * doesn't have fails with a message that says what to install. */
#ifndef PL_LIBS_H
#define PL_LIBS_H

#include <dlfcn.h>
#include <stddef.h>
#ifdef PL_WITH_CURL_MULTI
#include <string.h>
#endif

static void *pl_open_library(const char *const *names) {
    for (int i = 0; names[i]; i++) {
        void *h = dlopen(names[i], RTLD_NOW | RTLD_LOCAL);
        if (h) return h;
    }
    return NULL;
}

/* Load every function of a table; 0 if the library or one of its functions is missing. */
static int pl_bind_functions(void *h, const char *const *names, void **slots) {
    if (!h) return 0;
    for (int i = 0; names[i]; i++) {
        slots[i] = dlsym(h, names[i]);
        if (!slots[i]) {
            /* A failed lookup must not retain the library or leave pointers into it. */
            for (int j = 0; j < i; j++) slots[j] = NULL;
            dlclose(h);
            return 0;
        }
    }
    return 1;
}

static inline int pl_load_functions(const char *const *libraries, const char *const *names, void **slots) {
    return pl_bind_functions(pl_open_library(libraries), names, slots);
}

#ifdef PL_WITH_CURL
typedef void CURL;
struct curl_slist;
typedef int CURLcode;
#define CURLE_OK 0
#define CURL_GLOBAL_DEFAULT 3L
#define CURLOPT_WRITEDATA 10001
#define CURLOPT_URL 10002
#define CURLOPT_PROXY 10004
#define CURLOPT_TIMEOUT 13
#define CURLOPT_POSTFIELDS 10015
#define CURLOPT_HTTPHEADER 10023
#define CURLOPT_FOLLOWLOCATION 52
#define CURLOPT_POSTFIELDSIZE 60
#define CURLOPT_NOSIGNAL 99
#define CURLOPT_WRITEFUNCTION 20011
#define CURLOPT_READFUNCTION 20012
#define CURLOPT_READDATA 10009
#define CURLOPT_UPLOAD 46
#define CURLOPT_USE_SSL 119
#define CURLOPT_MAIL_FROM 10186
#define CURLOPT_MAIL_RCPT 10187
#define CURLUSESSL_ALL 3L
#define CURLINFO_RESPONSE_CODE 0x200002

static struct {
    CURLcode (*global_init)(long);
    CURL *(*easy_init)(void);
    CURLcode (*easy_setopt)(CURL *, int, ...);
    CURLcode (*easy_perform)(CURL *);
    CURLcode (*easy_getinfo)(CURL *, int, ...);
    void (*easy_cleanup)(CURL *);
    const char *(*easy_strerror)(CURLcode);
    struct curl_slist *(*slist_append)(struct curl_slist *, const char *);
    void (*slist_free_all)(struct curl_slist *);
} pl_curl;

#ifdef PL_WITH_CURL_MULTI
/* Optional poll-based API (7.66+). Resolve against the easy handle's library
 * under net_start's pthread_once. A missing entry leaves init NULL and
 * the ordinary synchronous API usable. */
typedef void CURLM;
typedef int CURLMcode;
struct curl_waitfd;
struct CURLMsg;
typedef struct {
    CURLM *(*init)(void);
    CURLMcode (*add_handle)(CURLM *, CURL *);
    CURLMcode (*remove_handle)(CURLM *, CURL *);
    CURLMcode (*perform)(CURLM *, int *);
    struct CURLMsg *(*info_read)(CURLM *, int *);
    CURLMcode (*poll)(CURLM *, struct curl_waitfd *, unsigned int, int, int *);
    CURLMcode (*cleanup)(CURLM *);
    int async_dns;
} PlCurlMulti;

static PlCurlMulti pl_curl_multi;

static PlCurlMulti pl_bind_curl_multi(void *h) {
    PlCurlMulti api;
    /* CURLVERSION_FIRST has this stable ABI prefix. Require asynchronous
     * resolution before an owner may follow stock redirects/proxies. */
    struct {
        int age;
        const char *version;
        unsigned int version_num;
        const char *host;
        int features;
    } version;
    const void *(*version_info)(int) = dlsym(h, "curl_version_info");
    const void *data = version_info ? version_info(0) : NULL;
    if (!data) return (PlCurlMulti){0};
    memcpy(&version, data, sizeof version);
    api.async_dns = !!(version.features & (1 << 7));  /* CURL_VERSION_ASYNCHDNS */
#define PL_MULTI_BIND(name) \
    if (!(api.name = dlsym(h, "curl_multi_" #name))) return (PlCurlMulti){0}
    PL_MULTI_BIND(init);
    PL_MULTI_BIND(add_handle);
    PL_MULTI_BIND(remove_handle);
    PL_MULTI_BIND(perform);
    PL_MULTI_BIND(info_read);
    PL_MULTI_BIND(poll);
    PL_MULTI_BIND(cleanup);
#undef PL_MULTI_BIND
    return api;
}
#endif

/* 1 when libcurl is there (call it once, before any other curl_ function). */
static int pl_load_curl(void) {
    static const char *const libraries[] = {"libcurl.so.4", "libcurl-gnutls.so.4", "libcurl.so",
                                            "/usr/lib/libcurl.4.dylib", "libcurl.4.dylib", "libcurl.dylib", NULL};
    static const char *const names[] = {"curl_global_init", "curl_easy_init", "curl_easy_setopt", "curl_easy_perform",
                                        "curl_easy_getinfo", "curl_easy_cleanup", "curl_easy_strerror",
                                        "curl_slist_append", "curl_slist_free_all", NULL};
    void *h = pl_open_library(libraries);
    if (!pl_bind_functions(h, names, (void **)&pl_curl)) return 0;
#ifdef PL_WITH_CURL_MULTI
    pl_curl_multi = pl_bind_curl_multi(h);
#endif
    return 1;
}

#define PL_NO_CURL "This program reaches the network, which needs libcurl, and this computer doesn't have it. " \
                   "Install it (on Ubuntu or Debian: sudo apt install libcurl4)."
#define curl_global_init pl_curl.global_init
#define curl_easy_init pl_curl.easy_init
#define curl_easy_setopt pl_curl.easy_setopt
#define curl_easy_perform pl_curl.easy_perform
#define curl_easy_getinfo pl_curl.easy_getinfo
#define curl_easy_cleanup pl_curl.easy_cleanup
#define curl_easy_strerror pl_curl.easy_strerror
#define curl_slist_append pl_curl.slist_append
#define curl_slist_free_all pl_curl.slist_free_all
#endif

#ifdef PL_WITH_TLS
typedef struct ssl_st SSL;
typedef struct ssl_ctx_st SSL_CTX;
typedef struct ssl_method_st SSL_METHOD;

static struct {
    const SSL_METHOD *(*server_method)(void);
    SSL_CTX *(*ctx_new)(const SSL_METHOD *);
    long (*ctx_ctrl)(SSL_CTX *, int, long, void *);
    int (*certificate)(SSL_CTX *, const char *);
    int (*private_key)(SSL_CTX *, const char *, int);
    int (*check_key)(const SSL_CTX *);
    SSL *(*new_connection)(SSL_CTX *);
    int (*set_fd)(SSL *, int);
    int (*accept)(SSL *);
    int (*read)(SSL *, void *, int);
    int (*write)(SSL *, const void *, int);
    int (*error)(const SSL *, int);
    int (*shutdown)(SSL *);
    void (*free)(SSL *);
} pl_tls;

static int pl_load_tls(void) {
    static const char *const libraries[] = {"libssl.so.3", "libssl.so.1.1", "libssl.so", "libssl.3.dylib",
                                            "libssl.1.1.dylib", "libssl.dylib", NULL};
    static const char *const names[] = {"TLS_server_method", "SSL_CTX_new", "SSL_CTX_ctrl",
        "SSL_CTX_use_certificate_chain_file", "SSL_CTX_use_PrivateKey_file", "SSL_CTX_check_private_key",
        "SSL_new", "SSL_set_fd", "SSL_accept", "SSL_read", "SSL_write", "SSL_get_error", "SSL_shutdown", "SSL_free", NULL};
    return pl_load_functions(libraries, names, (void **)&pl_tls);
}
#endif

#ifdef PL_WITH_SQLITE
typedef struct sqlite3 sqlite3;
typedef struct sqlite3_stmt sqlite3_stmt;
typedef long long sqlite3_int64;
#define SQLITE_OK 0
#define SQLITE_ROW 100
#define SQLITE_DONE 101
#define SQLITE_INTEGER 1
#define SQLITE_FLOAT 2
#define SQLITE_TEXT 3
#define SQLITE_BLOB 4
#define SQLITE_NULL 5
#define SQLITE_TRANSIENT ((void (*)(void *)) - 1)

static struct {
    int (*open)(const char *, sqlite3 **);
    int (*close)(sqlite3 *);
    const char *(*errmsg)(sqlite3 *);
    int (*prepare_v2)(sqlite3 *, const char *, int, sqlite3_stmt **, const char **);
    int (*bind_text)(sqlite3_stmt *, int, const char *, int, void (*)(void *));
    int (*bind_double)(sqlite3_stmt *, int, double);
    int (*bind_int64)(sqlite3_stmt *, int, sqlite3_int64);
    int (*step)(sqlite3_stmt *);
    int (*column_count)(sqlite3_stmt *);
    const char *(*column_name)(sqlite3_stmt *, int);
    int (*column_type)(sqlite3_stmt *, int);
    sqlite3_int64 (*column_int64)(sqlite3_stmt *, int);
    double (*column_double)(sqlite3_stmt *, int);
    const unsigned char *(*column_text)(sqlite3_stmt *, int);
    int (*finalize)(sqlite3_stmt *);
    int (*bind_null)(sqlite3_stmt *, int);
    int (*bind_blob)(sqlite3_stmt *, int, const void *, int, void (*)(void *));
    const void *(*column_blob)(sqlite3_stmt *, int);
    int (*column_bytes)(sqlite3_stmt *, int);
    sqlite3_int64 (*last_insert_rowid)(sqlite3 *);
    int (*busy_timeout)(sqlite3 *, int);
    int (*open_v2)(const char *, sqlite3 **, int, const char *);
    int (*bind_parameter_count)(sqlite3_stmt *);
} pl_sqlite;

/* 1 when SQLite is there (call it once, before any other sqlite3_ function). */
static int pl_load_sqlite(void) {
    static const char *const libraries[] = {"libsqlite3.so.0", "libsqlite3.so", "/usr/lib/libsqlite3.dylib",
                                            "libsqlite3.dylib", NULL};
    static const char *const names[] = {"sqlite3_open", "sqlite3_close", "sqlite3_errmsg", "sqlite3_prepare_v2",
                                        "sqlite3_bind_text", "sqlite3_bind_double", "sqlite3_bind_int64",
                                        "sqlite3_step", "sqlite3_column_count", "sqlite3_column_name",
                                        "sqlite3_column_type", "sqlite3_column_int64", "sqlite3_column_double",
                                        "sqlite3_column_text", "sqlite3_finalize", "sqlite3_bind_null",
                                        "sqlite3_bind_blob", "sqlite3_column_blob", "sqlite3_column_bytes",
                                        "sqlite3_last_insert_rowid", "sqlite3_busy_timeout", "sqlite3_open_v2",
                                        "sqlite3_bind_parameter_count", NULL};
    return pl_load_functions(libraries, names, (void **)&pl_sqlite);
}

#define PL_NO_SQLITE "This program uses a database, which needs SQLite, and this computer doesn't have it. " \
                     "Install it (on Ubuntu or Debian: sudo apt install libsqlite3-0)."
#define sqlite3_open pl_sqlite.open
#define sqlite3_close pl_sqlite.close
#define sqlite3_errmsg pl_sqlite.errmsg
#define sqlite3_prepare_v2 pl_sqlite.prepare_v2
#define sqlite3_bind_text pl_sqlite.bind_text
#define sqlite3_bind_double pl_sqlite.bind_double
#define sqlite3_bind_int64 pl_sqlite.bind_int64
#define sqlite3_step pl_sqlite.step
#define sqlite3_column_count pl_sqlite.column_count
#define sqlite3_column_name pl_sqlite.column_name
#define sqlite3_column_type pl_sqlite.column_type
#define sqlite3_column_int64 pl_sqlite.column_int64
#define sqlite3_column_double pl_sqlite.column_double
#define sqlite3_column_text pl_sqlite.column_text
#define sqlite3_finalize pl_sqlite.finalize
#define sqlite3_bind_null pl_sqlite.bind_null
#define sqlite3_bind_blob pl_sqlite.bind_blob
#define sqlite3_column_blob pl_sqlite.column_blob
#define sqlite3_column_bytes pl_sqlite.column_bytes
#define sqlite3_last_insert_rowid pl_sqlite.last_insert_rowid
#define sqlite3_busy_timeout pl_sqlite.busy_timeout
#define sqlite3_open_v2 pl_sqlite.open_v2
#define sqlite3_bind_parameter_count pl_sqlite.bind_parameter_count
#endif

#endif
