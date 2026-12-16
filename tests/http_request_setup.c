/* Fail either header allocation on a real easy handle without sending a request. */
#include "../runtime/core.c"
#include "../runtime/net.c"
#include <assert.h>

static struct curl_slist *(*append_header)(struct curl_slist *, const char *);
static void (*free_headers)(struct curl_slist *);
static void (*close_handle)(CURL *);
static int fail_at, additions, lists, handles;

static struct curl_slist *allocate_header(struct curl_slist *list, const char *value) {
    if (++additions == fail_at) return NULL;
    return append_header(list, value);
}

static void release_headers(struct curl_slist *list) {
    if (list) lists++;
    free_headers(list);
}

static void release_handle(CURL *easy) {
    assert(easy);
    handles++;
    close_handle(easy);
}

static CURLcode unexpected_transfer(CURL *easy) {
    (void)easy;
    abort(); /* An incomplete request must not be sent, even without a custom header. */
}

static void expect_setup_error(int allocation, const char *custom, const char *expected) {
    fail_at = allocation;
    additions = lists = handles = 0;
    if (setjmp(*(jmp_buf *)pl_try_push()) == 0) {
        pl_post_header("{}", "http://127.0.0.1/", 1, 1, 1, custom, "test");
        abort();
    }
    assert(!strcmp(pl_error_kind(), "network"));
    assert(!strcmp(pl_error_text(), expected));
    assert(additions == allocation && lists == allocation - 1 && handles == 1);
}

static int options, reject;

static CURLcode reject_option(CURL *easy, int option, ...) {
    (void)easy;
    (void)option;
    return ++options == reject ? (CURLcode)1 : CURLE_OK;
}

static void expect_option_error(int post, int index) {
    reject = index;
    fail_at = options = additions = lists = handles = 0;
    if (setjmp(*(jmp_buf *)pl_try_push()) == 0) {
        if (post) pl_post_header("{}", "http://127.0.0.1/", 1, 1, 2, "Accept", "test");
        else pl_fetch_with("http://127.0.0.1/", 1, 2);
        abort();
    }
    assert(!strcmp(pl_error_kind(), "network"));
    assert(!strcmp(pl_error_text(), post ? "I couldn't finish the request with a custom header."
                                         : "I couldn't prepare the request to http://127.0.0.1/."));
    assert(options == index && handles == 1 && lists == (post && index > 6));
}

int main(int argc, char **argv) {
    pl_init(argc, argv);
    pthread_once(&curl_once, net_start);
    if (!have_curl) return 77;
    if (argc == 4) {
        assert(!strcmp(pl_post_header("{}", argv[3], 1, 2, 1, "X-Probe", "test"), "posted"));
        assert(!strcmp(pl_fetch_with(argv[1], 2, 2), "fresh"));
        if (setjmp(*(jmp_buf *)pl_try_push()) == 0) {
            pl_fetch_with(argv[2], 2, 2);
            abort();
        }
        assert(!strcmp(pl_error_kind(), "network"));
        assert(strstr(pl_error_text(), "failed with status 404."));
        return 0;
    }
    append_header = pl_curl.slist_append;
    free_headers = pl_curl.slist_free_all;
    close_handle = pl_curl.easy_cleanup;
    pl_curl.slist_append = allocate_header;
    pl_curl.slist_free_all = release_headers;
    pl_curl.easy_cleanup = release_handle;
    pl_curl.easy_perform = unexpected_transfer;

    expect_setup_error(1, NULL, "I couldn't prepare the request to http://127.0.0.1/.");
    expect_setup_error(1, "Accept", "I couldn't finish the request with a custom header.");
    expect_setup_error(2, "Accept", "I couldn't finish the request with a custom header.");

    pl_curl.easy_setopt = reject_option;
    for (int i = 1; i <= 6; ++i) expect_option_error(0, i);
    for (int i = 1; i <= 9; ++i) expect_option_error(1, i);
}
