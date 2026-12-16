/* Calling Python functions: the values go in as JSON on stdin, the result comes back as JSON on stdout.
 * The runner is the same as in the interpreter (plainc/core.py, PY_RUNNER). */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#if defined(__linux__)
#include <errno.h>
#include <fcntl.h>
#include <spawn.h>
#include <sys/wait.h>
#endif

#include "json.h"
#include "archive_runner.h"

static const char *runner =
    "import json, sys, importlib\n"
    "parts, err = sys.argv[1].split('.'), None\n"
    "for k in range(len(parts) - 1, -1, -1):\n"
    "    try:\n"
    "        f = importlib.import_module('.'.join(parts[:k]) or 'builtins')\n"
    "        break\n"
    "    except ImportError as e:\n"
    "        err = err or e\n"
    "for p in parts[k:]:\n"
    "    if err and not hasattr(f, p):\n"
    "        raise err\n"
    "    f = getattr(f, p)\n"
    "out, sys.stdout = sys.stdout, sys.stderr\n"
    "out.write(json.dumps(f(*json.load(sys.stdin))))\n";

#if defined(__linux__)
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <spawn.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <time.h>

#define PY_LIMIT (1024 * 1024)
static pthread_mutex_t worker_lock = PTHREAD_MUTEX_INITIALIZER;
static int worker_socket = -1;
static pid_t worker_pid;
static unsigned worker_calls;
extern char **environ;

/* BEGIN GENERATED PYTHON WORKER */
static const char worker_code[] =
    "import importlib, json, os, sys, traceback\n"
    "\n"
    "LIMIT = 1048576\n"
    "ITEMS = 256\n"
    "proto = os.fdopen(os.dup(1), \"wb\", buffering=0)\n"
    "os.dup2(2, 1)\n"
    "sys.stdout = sys.stderr\n"
    "requests = sys.stdin.buffer\n"
    "for _ in range(1024):\n"
    "    line = requests.readline(LIMIT + 1)\n"
    "    if not line or len(line) > LIMIT or not line.endswith(b\"\\n\"):\n"
    "        break\n"
    "    try:\n"
    "        name, args = json.loads(line)\n"
    "        if any(isinstance(x, list) and len(x) > ITEMS for x in args):\n"
    "            raise ValueError(\"Python batch arguments are limited to 256 items\")\n"
    "        parts, err = name.split(\".\"), None\n"
    "        for k in range(len(parts) - 1, -1, -1):\n"
    "            try:\n"
    "                f = importlib.import_module(\".\".join(parts[:k]) or \"builtins\")\n"
    "                break\n"
    "            except ImportError as e:\n"
    "                err = err or e\n"
    "        for p in parts[k:]:\n"
    "            if err and not hasattr(f, p):\n"
    "                raise err\n"
    "            f = getattr(f, p)\n"
    "        value = f(*args)\n"
    "        if isinstance(value, list) and len(value) > ITEMS:\n"
    "            raise ValueError(\"Python batch results are limited to 256 items\")\n"
    "        payload = [\"ok\", json.dumps(value)]\n"
    "    except Exception as e:\n"
    "        payload = [\"error\", traceback.format_exception_only(type(e), e)[-1].strip().splitlines()[-1][:4096]]\n"
    "    reply = json.dumps(payload).encode(\"ascii\") + b\"\\n\"\n"
    "    if len(reply) > LIMIT:\n"
    "        reply = b'[\"error\", \"Python worker response exceeds the 1 MiB limit.\"]\\n'\n"
    "    while reply:\n"
    "        n = proto.write(reply)\n"
    "        if not n:\n"
    "            raise BrokenPipeError()\n"
    "        reply = reply[n:]\n";
/* END GENERATED PYTHON WORKER */

static void worker_stop(void) {
    if (worker_socket >= 0) close(worker_socket);
    worker_socket = -1;
    if (worker_pid > 0) {
        kill(worker_pid, SIGKILL);
        while (waitpid(worker_pid, NULL, 0) < 0 && errno == EINTR) {}
        worker_pid = 0;
    }
}

static void worker_exit(void) {
    pthread_mutex_lock(&worker_lock);
    worker_stop();
    pthread_mutex_unlock(&worker_lock);
}

static int worker_start(void) {
    int fds[2];
    if (socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, fds)) return 0;
    /* Keep private descriptors distinct from the child's stdin/stdout/stderr. */
    for (int i = 0; i < 2; i++) if (fds[i] < 3) {
        int dup = fcntl(fds[i], F_DUPFD_CLOEXEC, 3);
        if (dup < 0) { close(fds[0]); close(fds[1]); return 0; }
        close(fds[i]); fds[i] = dup;
    }
    posix_spawn_file_actions_t actions;
    int err = posix_spawn_file_actions_init(&actions);
    if (err) { close(fds[0]); close(fds[1]); return 0; }
    const char *py = getenv("PLAIN_PYTHON");
    if (!py || !*py) py = "python3";
    char *call[] = {(char *)py, "-c", (char *)worker_code, NULL};
    pid_t spawned;
    err = posix_spawn_file_actions_adddup2(&actions, fds[1], STDIN_FILENO);
    if (!err) err = posix_spawn_file_actions_adddup2(&actions, fds[1], STDOUT_FILENO);
    if (!err) err = posix_spawnp(&spawned, py, &actions, NULL, call, environ);
    posix_spawn_file_actions_destroy(&actions);
    close(fds[1]);
    if (err) { close(fds[0]); return 0; }
    worker_pid = spawned;
    worker_socket = fds[0];
    worker_calls = 0;
    static int registered;
    if (!registered) { atexit(worker_exit); registered = 1; }
    return 1;
}

static int64_t worker_milliseconds(void) {
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now)) return -1;
    return (int64_t)now.tv_sec * 1000 + now.tv_nsec / 1000000;
}

static int worker_ready(short events, int64_t deadline) {
    while (1) {
        int64_t now = worker_milliseconds();
        if (now < 0 || now >= deadline) return 0;
        struct pollfd p = {worker_socket, events, 0};
        int ok = poll(&p, 1, (int)(deadline - now));
        if (ok < 0 && errno == EINTR) continue;
        return ok > 0 && (p.revents & events);
    }
}

static const char *worker_reply(const char *name, const char *data, char **raw) {
    Buf packet = {0}, response = {0};
    buf_putc(&packet, '[');
    json_text(&packet, name);
    buf_putc(&packet, ',');
    buf_puts(&packet, data);
    buf_puts(&packet, "]\n");
    if (packet.n > PY_LIMIT) return "Python worker request exceeds the 1 MiB limit.";
    const char *error = "Python worker stopped, timed out or returned an invalid response; call was not retried.";
    pthread_mutex_lock(&worker_lock);
    if (worker_socket < 0 && !worker_start()) goto done;
    int64_t started = worker_milliseconds();
    if (started < 0) goto broken;
    int64_t deadline = started + 5000;
    size_t sent = 0;
    while (sent < packet.n) {
        if (!worker_ready(POLLOUT, deadline)) goto broken;
        ssize_t n = send(worker_socket, packet.p + sent, packet.n - sent, MSG_DONTWAIT | MSG_NOSIGNAL);
        if (n < 0 && (errno == EINTR || errno == EAGAIN)) continue;
        if (n <= 0) goto broken;
        sent += (size_t)n;
    }
    while (response.n < PY_LIMIT) {
        if (!worker_ready(POLLIN, deadline)) goto broken;
        char block[8192];
        size_t capacity = PY_LIMIT - response.n;
        ssize_t n = recv(worker_socket, block, capacity < sizeof block ? capacity : sizeof block, MSG_DONTWAIT);
        if (n < 0 && (errno == EINTR || errno == EAGAIN)) continue;
        if (n <= 0) goto broken;
        buf_put(&response, block, (size_t)n);
        if (block[n - 1] == '\n') {
            response.p[response.n - 1] = 0;
            J *message = jparse(response.p);
            const char *end = jparse_end();
            int good = message && end && !*end && message->type == J_ARR && message->len == 2 &&
                message->items[0]->type == J_STR && message->items[1]->type == J_STR;
            if (good && !strcmp(message->items[0]->s, "ok")) {
                *raw = pl_strdup(message->items[1]->s);
                error = NULL;
            } else if (good && !strcmp(message->items[0]->s, "error")) {
                error = pl_strdup(message->items[1]->s);
            } else good = 0;
            jfree(message);
            if (!good) goto broken;
            if (++worker_calls == 1024) worker_stop();
            goto done;
        }
    }
broken:
    worker_stop();
done:
    pthread_mutex_unlock(&worker_lock);
    return error;
}
#endif

static char *temp_with(const char *text) {
    const char *dir = getenv("TMPDIR");
    Buf b = {0};
    buf_puts(&b, dir && *dir ? dir : "/tmp");
    buf_puts(&b, "/plain-py-XXXXXX");
    char *path = buf_take(&b);
    int fd = mkstemp(path);
    if (fd < 0) pl_fail_kind("python", "I can't make a temporary file to call Python.");
    FILE *f = fdopen(fd, "wb");
    if (!f) {
        close(fd);
        unlink(path);
        pl_fail_kind("python", "I can't write a temporary file to call Python.");
    }
    int wrote = fputs(text, f);
    int closed = fclose(f);
    if (wrote == EOF || closed) {
        unlink(path);
        pl_fail_kind("python", "I can't write a temporary file to call Python.");
    }
    return path;
}

static char *read_all(const char *path) {
    Buf b = {0};
    buf_puts(&b, "");
    char chunk[8192];
    size_t got;
    FILE *f = fopen(path, "rb");
    while (f && (got = fread(chunk, 1, sizeof chunk, f)) > 0) buf_put(&b, chunk, got);
    if (f) fclose(f);
    return buf_take(&b);
}

/* Reserved archive calls use a fixed argv and file actions, never shell syntax.
   The paths chosen by the Plain program are passed through JSON on stdin. */
static int archive_process(const char *python, const char *script, const char *name,
                           const char *input, const char *output, const char *errors) {
#if defined(__linux__)
    posix_spawn_file_actions_t acts;
    if (posix_spawn_file_actions_init(&acts)) return -1;
    pid_t pid;
    extern char **environ;
    char *const argv[] = {(char *)python, "-I", (char *)script, (char *)name, NULL};
    int failed = posix_spawn_file_actions_addopen(&acts, 0, input, O_RDONLY, 0)
        || posix_spawn_file_actions_addopen(&acts, 1, output, O_WRONLY | O_TRUNC, 0)
        || posix_spawn_file_actions_addopen(&acts, 2, errors, O_WRONLY | O_TRUNC, 0)
        || posix_spawnp(&pid, python, &acts, NULL, argv, environ);
    posix_spawn_file_actions_destroy(&acts);
    if (failed) return -1;
    int status = -1;
    pid_t got;
    do { got = waitpid(pid, &status, 0); } while (got < 0 && errno == EINTR);
    return got == pid ? status : -1;
#else
    (void)python; (void)script; (void)name; (void)input; (void)output; (void)errors;
    return -1;
#endif
}

/* name: "statistics.median" (checked by the compiler: letters, digits, "_" and "."); args: JSON of each value.
 * The answer must fit desc, the type the program said the function gives back (want: that type in words). */
int64_t pl_py_call(const char *name, int32_t n, char **args, const char *desc, const char *want) {
    Buf data = {0};
    buf_putc(&data, '[');
    for (int i = 0; i < n; i++) {
        if (i) buf_puts(&data, ", ");
        buf_puts(&data, args[i]);
    }
    buf_putc(&data, ']');
    int standard_archive = !strncmp(name, "_plain_std_archive.", sizeof "_plain_std_archive." - 1);
    char *text = NULL;
    const char *mode = getenv("PLAIN_PYTHON_MODE");
    if (!standard_archive && mode && !strcmp(mode, "reuse")) {
#if defined(__linux__)
        fflush(stdout);
        const char *error = worker_reply(name, data.p, &text);
        if (error) pl_fail_kind("python", "The Python function \"%s\" failed: %s", name, error);
#else
        pl_fail_kind("python", "Python worker reuse is supported on Linux only.");
#endif
    } else {
        char *script = temp_with(standard_archive ? archive_runner : runner), *input = temp_with(data.p), *errs = temp_with("");
        const char *py = getenv("PLAIN_PYTHON");
        Buf out = {0};
        int status;
        if (standard_archive) {
            char *output = temp_with("");
            status = archive_process(py && *py ? py : "python3", script, name, input, output, errs);
            buf_puts(&out, read_all(output));
            unlink(output);
        } else {
            Buf cmd = {0};
            buf_puts(&cmd, "\"");
            buf_puts(&cmd, py && *py ? py : "python3");
            buf_puts(&cmd,  "\" ");
            buf_puts(&cmd, script);
            buf_puts(&cmd, " ");
            buf_puts(&cmd, name);
            buf_puts(&cmd, " < ");
            buf_puts(&cmd, input);
            buf_puts(&cmd, " 2> ");
            buf_puts(&cmd, errs);
            fflush(stdout);
            FILE *p = popen(cmd.p, "r");
            buf_puts(&out, "");
            char chunk[8192];
            size_t got;
            while (p && (got = fread(chunk, 1, sizeof chunk, p)) > 0) buf_put(&out, chunk, got);
            status = p ? pclose(p) : -1;
        }
        char *err = read_all(errs);
        if (status != 0) {
            /* the last line that is not blank */
            char *last = NULL;
            for (char *line = strtok(err, "\n"); line; line = strtok(NULL, "\n"))
                for (char *c = line; *c; c++)
                    if (*c != ' ' && *c != '\t' && *c != '\r') {
                        last = line;
                        break;
                    }
            unlink(script), unlink(input), unlink(errs);
            pl_fail_kind("python", "The Python function \"%s\" failed: %s", name, last ? last : "no answer");
        }
        unlink(script), unlink(input), unlink(errs);
        fputs(err, stderr);    /* what the function printed */
        text = buf_take(&out);
    }
    J *root = jparse(text);
    const char *rest = jparse_end();
    while (rest && (*rest == ' ' || *rest == '\n' || *rest == '\t' || *rest == '\r')) rest++;
    if (!root || (rest && *rest) || !pl_json_fits(root, desc)) {
        jfree(root);
        if (strlen(text) > 60) strcpy(text + 57, "...");
        pl_fail_kind("python", "The Python function \"%s\" gave back %s, which is not %s.", name, text, want);
    }
    int64_t v = pl_json_read(root, desc);
    jfree(root);
    return v;
}
