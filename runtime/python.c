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
    char *text = buf_take(&out);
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
