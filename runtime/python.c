/* Calling Python functions: the values go in as JSON on stdin, the result comes back as JSON on stdout.
 * The runner is the same as in the interpreter (plainc/core.py, PY_RUNNER). */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "json.h"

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
    fputs(text, f);
    fclose(f);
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
    char *script = temp_with(runner), *input = temp_with(data.p), *errs = temp_with("");
    const char *py = getenv("PLAIN_PYTHON");
    Buf cmd = {0};
    buf_puts(&cmd, "\"");
    buf_puts(&cmd, py && *py ? py : "python3");
    buf_puts(&cmd, "\" ");
    buf_puts(&cmd, script);
    buf_puts(&cmd, " ");
    buf_puts(&cmd, name);
    buf_puts(&cmd, " < ");
    buf_puts(&cmd, input);
    buf_puts(&cmd, " 2> ");
    buf_puts(&cmd, errs);
    fflush(stdout);
    FILE *p = popen(cmd.p, "r");
    Buf out = {0};
    buf_puts(&out, "");
    char chunk[8192];
    size_t got;
    while (p && (got = fread(chunk, 1, sizeof chunk, p)) > 0) buf_put(&out, chunk, got);
    int status = p ? pclose(p) : -1;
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
