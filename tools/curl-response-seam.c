/* Standalone libcurl readiness client: one application thread,
 * stdin is the submission wake endpoint, stdout is completion. */
#include <assert.h>
#include <curl/curl.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

void *prepare(const char *url, void **handle);
void complete(void *data, int result);

typedef struct { CURL *easy; void *pending; } Job;
static void submit(CURLM *multi, Job *job, const char *url) {
    job->pending = prepare(url, &job->easy);
    assert(curl_easy_setopt(job->easy, CURLOPT_PROXY, "") == CURLE_OK);
    assert(curl_easy_setopt(job->easy, CURLOPT_PRIVATE, job) == CURLE_OK);
    assert(curl_multi_add_handle(multi, job->easy) == CURLM_OK);
}

int main(int argc, char **argv) {
    const char prefix[] = "http://127.0.0.1:";
    if (argc != 3) return 2;
    for (int i = 1; i < argc; i++) {
        if (strncmp(argv[i], prefix, sizeof prefix - 1) != 0) return 2;
        const char *port = argv[i] + sizeof prefix - 1;
        size_t digits = strspn(port, "0123456789");
        if (!digits || digits > 5 || strcmp(port + digits, "/") != 0) return 2;
    }
    CURLM *multi = curl_multi_init();
    assert(multi);
    Job jobs[2] = {0};
    bool submitted = false;
    unsigned finished = 0;
    submit(multi, &jobs[0], argv[1]);
    /* The test subprocess also has a hard outer timeout. */
    for (unsigned ticks = 0; finished != 2 && ticks < 200; ticks++) {
        int running;
        assert(curl_multi_perform(multi, &running) == CURLM_OK);
        int queued;
        CURLMsg *msg;
        while ((msg = curl_multi_info_read(multi, &queued)) != NULL) {
            assert(msg->msg == CURLMSG_DONE && msg->data.result == CURLE_OK);
            Job *job = NULL;
            long status = 0;
            assert(curl_easy_getinfo(msg->easy_handle, CURLINFO_PRIVATE, &job) == CURLE_OK);
            assert(curl_easy_getinfo(msg->easy_handle, CURLINFO_RESPONSE_CODE, &status) == CURLE_OK);
            assert(job && status == 200);
            CURLcode result = msg->data.result;
            assert(curl_multi_remove_handle(multi, job->easy) == CURLM_OK);
            complete(job->pending, result);
            *job = (Job){0};
            ++finished;
        }
        if (finished == 2)
            break;
        struct curl_waitfd wake = {STDIN_FILENO, CURL_WAIT_POLLIN, 0};
        assert(curl_multi_poll(multi, submitted ? NULL : &wake, !submitted, 100, NULL) == CURLM_OK);
        if (!submitted && (wake.revents & CURL_WAIT_POLLIN)) {
            char command;
            assert(read(STDIN_FILENO, &command, 1) == 1 && command == 'B');
            submit(multi, &jobs[1], argv[2]);
            submitted = true;
        }
    }
    assert(finished == 2 && !jobs[0].easy && !jobs[1].easy);
    assert(curl_multi_cleanup(multi) == CURLM_OK);
}
