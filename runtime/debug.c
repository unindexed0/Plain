/* Native sentence debugger. Generated tables point at the program's own storage. */
#include <ctype.h>
#include <errno.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "plain_rt.h"

typedef struct {
    const char *name, *desc;
    const void *address;
} Name;

typedef struct {
    const char *source, *reading;
} Line;

typedef struct {
    const char *display, *file;
    int call_line;
    const char *reading;
    const Name *locals;
    int count;
} Frame;

static const Name *globals;
static int global_count;
static const Line *lines;
static int line_count;
static unsigned char *breakpoints;
static pthread_mutex_t console = PTHREAD_MUTEX_INITIALIZER;
static enum { STEP, NEXT, CONTINUE } mode = STEP;
static int next_depth;
static _Thread_local const char *current_reading;
static _Thread_local Frame *frames;
static _Thread_local int depth, capacity;

#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
#include "parallel_debug.h"
#endif

static const char help[] =
    "step (s)       run the next sentence, going into commands and functions\n"
    "next (n)       run the next sentence, running commands and functions it calls in one go\n"
    "continue (c)   run until a stopping place or the end\n"
    "break N (b N)  stop at line N; delete N takes it away\n"
    "show NAME      the value of a name (also: print, p)\n"
    "names          every name and its value here\n"
    "where          the commands and functions that are running\n"
    "explain        how the compiler read this sentence\n"
#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
    "tasks          task states and task IDs\n"
    "where ID       a task's last published stack snapshot\n"
    "break PATH:N   stop at a source-qualified line\n"
#endif
    "quit (q)       stop the program";

static void say(const char *message) {
    fprintf(stderr, "%s\n", message);
    fflush(stderr);
}

static void finish(void) {
#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
    if (task_id==0) pl_dbg_complete(0);
    tasks_command();
#endif
    say("The program has finished.");
}

static void quit(int failed) {
    fflush(stdout);
    if (!failed) finish();
    exit(failed);
}

static int current_depth(void) { return depth; }
static void unwind(int saved) {
    if (depth > saved) current_reading = frames[saved].reading;
    depth = saved;
}

void pl_debug_enter(const char *display, const Name *locals, int count) {
    if (depth == capacity) {
        int next = capacity ? 2 * capacity : 16;
        Frame *grown = realloc(frames, sizeof *frames * (size_t)next);
        if (!grown) pl_fail("The debugger couldn't keep another call frame.");
        capacity = next;
        frames = grown;
    }
    frames[depth++] = (Frame){display, pl_file, pl_line, current_reading, locals, count};
}

void pl_debug_leave(void) {
    if (!depth) return;
    const Frame *frame = &frames[--depth];
    pl_line = frame->call_line;
    pl_file = frame->file;
    current_reading = frame->reading;
}

static void show_value(const Name *name) {
    Buf out = {0};
    int64_t slot = 0;
    switch (*name->desc) {
    case 'b': {
        unsigned char yes;
        memcpy(&yes, name->address, sizeof yes);
        slot = yes & 1;
        break;
    }
    case 'i': case 'f': case 'C':
        memcpy(&slot, name->address, sizeof slot);
        break;
    default: {
        void *p;
        memcpy(&p, name->address, sizeof p);
        slot = (int64_t)(intptr_t)p;
        break;
    }
    }
    pl_format(&out, slot, name->desc);
    fprintf(stderr, "%s: %s\n", name->name, out.p ? out.p : "");
}

static int possessive_matches(const char *name, const char *typed) {
    while (*name) {
        if (*name == '.') {
            if (strncmp(typed, "'s ", 3)) return 0;
            typed += 3;
        } else if (*name != *typed++) return 0;
        name++;
    }
    return !*typed;
}

static int matches_name(const Name *name, const char *typed) {
    return !strcmp(name->name, typed) || possessive_matches(name->name, typed);
}

static void names(const char *typed) {
    const Frame *frame = depth ? &frames[depth - 1] : NULL;
    if (frame)
        for (int i = 0; i < frame->count; i++) {
            const Name *name = &frame->locals[i];
            if (!typed || matches_name(name, typed)) {
                show_value(name);
                if (typed) return;
            }
        }
#ifndef PLAIN_PRIVATE_PARALLEL_DEBUG
    for (int i = 0; i < global_count; i++) {
        const Name *name = &globals[i];
        if (typed && !matches_name(name, typed)) continue;
        int local = 0;
        if (frame)
            for (int j = 0; j < frame->count; j++)
                if (!strcmp(name->name, frame->locals[j].name)) {
                    local = 1;
                    break;
                }
        if (local) continue;
        show_value(name);
        if (typed) return;
    }
#endif
    if (typed) fprintf(stderr, "There is no name \"%s\" here. Type names to see them all.\n", typed);
}

static int command_is(const char *command, const char *long_name, const char *abbrev) {
    return !strcmp(command, long_name) || (abbrev && !strcmp(command, abbrev));
}

/* Normalize the whitespace between the command's words, as the reference debugger does. */
static char *words(char *line) {
    char *in = line, *out = line;
    while (*in) {
        if (isspace((unsigned char)*in)) {
            do in++; while (isspace((unsigned char)*in));
            if (*in && out != line) *out++ = ' ';
        } else *out++ = *in++;
    }
    *out = 0;
    return line;
}

static void commands(int line, int failed) {
    char *input = NULL;
    size_t room = 0;
    for (;;) {
        fputs("(plain) ", stderr);
        fflush(stderr);
        errno = 0;
        if (getline(&input, &room, stdin) < 0) {
            if (errno == EINTR) {
                clearerr(stdin);
                continue;
            }
            quit(failed);
        }
        char *command = words(input);
        if (!*command) continue;
        char *rest = strchr(command, ' ');
        if (rest) *rest++ = 0;
        else rest = command + strlen(command);
        command = pl_lower(command);
        if (!failed && command_is(command, "step", "s")) {
#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
            parallel_mode(STEP);
#else
            mode = STEP;
#endif
            break;
        }
        if (!failed && command_is(command, "next", "n")) {
#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
            parallel_mode(NEXT);
#else
            mode = NEXT;
            next_depth = depth;
#endif
            break;
        }
        if (!failed && command_is(command, "continue", "c")) {
#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
            parallel_mode(CONTINUE);
#else
            mode = CONTINUE;
#endif
            break;
        }
        if (command_is(command, "quit", "q")) quit(failed);
#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
        if (!strcmp(command,"tasks")) { tasks_command();continue; }
        if (command_is(command,"where","bt") && *rest) { task_stack(rest);continue; }
#endif
        if (command_is(command, "break", "b") || command_is(command, "delete", "d")) {
#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
            if (qualified_break(rest,command_is(command,"break","b"))) continue;
#endif
            if (!*rest || rest[strspn(rest, "0123456789")]) {
                say("Write it like: break 12");
                continue;
            }
            unsigned long number = strtoul(rest, NULL, 10);
            int set = command_is(command, "break", "b");
#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
            pthread_mutex_lock(&task_state);
#endif
            if (number > 0 && number <= (unsigned long)line_count) breakpoints[number - 1] = set;
#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
            pthread_mutex_unlock(&task_state);
#endif
            fprintf(stderr, set ? "I will stop at line %s.\n" : "I will not stop at line %s.\n", rest);
        } else if (command_is(command, "show", "p") || !strcmp(command, "print")) {
            names(pl_lower(rest));
        } else if (!strcmp(command, "names")) {
            names(NULL);
        } else if (command_is(command, "where", "bt")) {
            fprintf(stderr, "line %d\n", line);
            for (int i = depth; i > 0; i--) {
                const Frame *frame = &frames[i - 1];
                fprintf(stderr, "  in \"%s\", called on line %d\n", frame->display, frame->call_line);
            }
        } else if (!strcmp(command, "explain")) {
            const char *reading = current_reading ? current_reading : "";
            say(*reading ? reading : "(nothing to show for this line)");
        } else if (command_is(command, "help", "h") || !strcmp(command, "?")) {
            say(help);
        } else {
            fprintf(stderr, "I don't know \"%s\". Type help to see what I understand.\n", command);
        }
    }
    free(input);
}

void pl_debug_at(int line, const char *file, int ours, const char *imported) {
    current_reading = ours && line > 0 && line <= line_count ? lines[line - 1].reading : imported;
#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
    pl_file=file;
    if (parallel_stop(line,file,ours)) {
        pthread_mutex_lock(&console);
        fprintf(stderr,"task %d stopped at %s:%d\n",task_id,file,line);
        commands(line,0);
        parallel_continue();
        pthread_mutex_unlock(&console);
    }
#else
    pthread_mutex_lock(&console);
    if (mode == STEP || (mode == NEXT && depth <= next_depth) ||
        (ours && line > 0 && line <= line_count && breakpoints[line - 1])) {
        if (!ours) fprintf(stderr, "%s, ", file);
        fprintf(stderr, "line %d: %s\n", line, ours && line <= line_count ? lines[line - 1].source : "");
        commands(line, 0);
    }
    pthread_mutex_unlock(&console);
#endif
}

static void stopped_on_error(void) {
    pthread_mutex_lock(&console);
    depth = 0;              /* a failure that went to the top has no active callers */
    say("The program stopped here. You can look at the names; quit ends it.");
    commands(pl_line, 1);
    pthread_mutex_unlock(&console);
}

void pl_debug_begin(const Line *readings, int nlines, const Name *names_, int nnames) {
    lines = readings;
    line_count = nlines;
    globals = names_;
    global_count = nnames;
    breakpoints = calloc((size_t)nlines, 1);
    if (nlines && !breakpoints) pl_fail("The debugger couldn't set up its stopping places.");
    pl_debug_finished = finish;
    pl_debug_failed = stopped_on_error;
    pl_debug_depth = current_depth;
    pl_debug_unwind = unwind;
#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
    parallel_init();
#endif
    say("Debugging. Type help to see the commands; \"continue\" runs the program.");
}

void pl_debug_end(void) {
    finish();
}
