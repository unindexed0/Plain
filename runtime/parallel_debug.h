/* Included by the native debugger only in the parallel preview.
 * pool_mu -> task_state, console -> task_state. task_state never acquires
 * either lock. Snapshots contain copied metadata, not local-value addresses.
 */
#define DBG_MAX_FRAMES 24
#define DBG_PATH 384
#define DBG_LABEL 96
typedef enum { DBG_QUEUED, DBG_RUNNING, DBG_WAITING, DBG_STOPPED, DBG_DONE,
               DBG_FAILED, DBG_CANCELLED } DebugTaskState;
typedef struct {
    char display[DBG_LABEL], file[DBG_PATH];
    int call_line;
} DebugFrame;
typedef struct {
    DebugTaskState state;
    int target, line, count;
    char file[DBG_PATH];
    DebugFrame stack[DBG_MAX_FRAMES];
} DebugTask;
typedef struct DebugBreak {
    char *file;
    int line;
    struct DebugBreak *next;
} DebugBreak;

static pthread_mutex_t task_state = PTHREAD_MUTEX_INITIALIZER;
static DebugTask *tasks_list;
static size_t tasks_count, tasks_cap;
static DebugBreak *source_breaks;
static int step_task;
static _Thread_local int task_id;
static _Thread_local const char *task_source;
static _Thread_local int task_line;

static int add_task(const char *file, int line) {
    if (tasks_count == tasks_cap) {
        size_t n = tasks_cap ? tasks_cap * 2 : 16;
        if (n > INT32_MAX || n > SIZE_MAX / sizeof(*tasks_list)) abort();
        DebugTask *list = realloc(tasks_list, n * sizeof(*list));
        if (!list) abort();
        tasks_list = list;
        tasks_cap = n;
    }
    int id = (int)tasks_count++;
    DebugTask *t = &tasks_list[id];
    memset(t,0,sizeof(*t));
    t->state = DBG_QUEUED;
    t->line = line;
    snprintf(t->file, sizeof(t->file), "%s", file ? file : "");
    return id;
}

static void task_snapshot(DebugTask *t, DebugTaskState state, int target) {
    t->state = state;
    t->target = target;
    if (task_source) snprintf(t->file, sizeof(t->file), "%s", task_source);
    if (task_line) t->line = task_line;
    t->count = depth < DBG_MAX_FRAMES ? depth : DBG_MAX_FRAMES;
    for (int i=0; i<t->count; i++) {
        const Frame *f = &frames[depth - 1 - i];
        DebugFrame *out = &t->stack[i];
        snprintf(out->display, sizeof(out->display), "%s", f->display ? f->display : "");
        snprintf(out->file, sizeof(out->file), "%s", f->file ? f->file : "");
        out->call_line = f->call_line;
    }
}

int pl_dbg_create(const char *file, int line) {
    pthread_mutex_lock(&task_state);
    int id=add_task(file,line);
    pthread_mutex_unlock(&task_state);
    return id;
}
void pl_dbg_run(int id) {
    task_id=id;
    task_source=NULL;
    task_line=0;
    current_reading=NULL;
    depth=0;
    pthread_mutex_lock(&task_state);
    task_snapshot(&tasks_list[id], DBG_RUNNING, 0);
    pthread_mutex_unlock(&task_state);
}
void pl_dbg_complete(int failed) {
    pthread_mutex_lock(&task_state);
    /* Preserve metadata from the last executing/waiting sentence across unwind. */
    tasks_list[task_id].state=failed ? DBG_FAILED : DBG_DONE;
    tasks_list[task_id].target=0;
    pthread_mutex_unlock(&task_state);
}
void pl_dbg_cancel(int id) {
    if (!id) return;
    pthread_mutex_lock(&task_state);
    tasks_list[id].state=DBG_CANCELLED;
    pthread_mutex_unlock(&task_state);
}
void pl_dbg_wait(int id, int waiting) {
    if (!id) return; /* unpooled work is already complete */
    pthread_mutex_lock(&task_state);
    task_snapshot(&tasks_list[task_id], waiting ? DBG_WAITING : DBG_RUNNING, id);
    pthread_mutex_unlock(&task_state);
}

static void parallel_init(void) {
    pl_dbg_create("<main>",0);
    pl_dbg_run(0);
}
static void parallel_mode(int choice) {
    pthread_mutex_lock(&task_state);
    mode=choice;
    next_depth=depth;
    step_task=task_id;
    pthread_mutex_unlock(&task_state);
}
static int parallel_stop(int line, const char *file, int ours) {
    task_source=file;
    task_line=line;
    pthread_mutex_lock(&task_state);
    int stop = (step_task==task_id && (mode==STEP || (mode==NEXT && depth<=next_depth))) ||
        (ours && line>0 && line<=line_count && breakpoints[line-1]);
    for (DebugBreak *b=source_breaks; !stop && b; b=b->next)
        if (b->line==line && !strcmp(b->file,file)) stop=1;
    task_snapshot(&tasks_list[task_id], stop ? DBG_STOPPED : DBG_RUNNING, 0);
    pthread_mutex_unlock(&task_state);
    return stop;
}
static void parallel_continue(void) {
    pthread_mutex_lock(&task_state);
    task_snapshot(&tasks_list[task_id], DBG_RUNNING, 0);
    pthread_mutex_unlock(&task_state);
}

static const char *state_name[]={"queued","running","waiting","stopped","done","failed","cancelled"};
static void tasks_command(void) {
    pthread_mutex_lock(&task_state);
    for (size_t i=0; i<tasks_count; i++) {
        const DebugTask *t=&tasks_list[i];
        fprintf(stderr,"task %zu %s",i,state_name[t->state]);
        if (t->state==DBG_WAITING) fprintf(stderr," for task %d",t->target);
        fprintf(stderr," at %s:%d\n",t->file,t->line);
    }
    pthread_mutex_unlock(&task_state);
}

static void task_stack(const char *arg) {
    char *tail;
    long id=strtol(arg,&tail,10);
    pthread_mutex_lock(&task_state);
    if (!*arg || arg[strspn(arg,"0123456789")] || *tail || id<0 || (size_t)id>=tasks_count) {
        fputs("No task with that ID. Type tasks to see task IDs.\n",stderr);
    } else {
        const DebugTask *t=&tasks_list[id];
        fprintf(stderr,"task %ld %s at %s:%d\n",id,state_name[t->state],t->file,t->line);
        for (int i=0; i<t->count; i++)
            fprintf(stderr,"  in \"%s\", called at %s:%d\n",t->stack[i].display,t->stack[i].file,t->stack[i].call_line);
    }
    pthread_mutex_unlock(&task_state);
}

static int qualified_break(char *arg, int set) {
    char *colon=strrchr(arg,':');
    if (!colon) return 0;
    *colon=0;
    const char *n=colon+1;
    char *file=realpath(arg,NULL);
    long line=strtol(n,NULL,10);
    if (!file || !*n || n[strspn(n,"0123456789")] || line<1 || line>INT32_MAX) {
        fputs("Use break PATH:LINE with an existing source file.\n",stderr);
        free(file);
        return 1;
    }
    pthread_mutex_lock(&task_state);
    DebugBreak **ptr=&source_breaks;
    while (*ptr && ((*ptr)->line!=line || strcmp((*ptr)->file,file))) ptr=&(*ptr)->next;
    if (set && !*ptr) {
        DebugBreak *b=malloc(sizeof(*b));
        if (!b) abort();
        *b=(DebugBreak){file,(int)line,NULL};
        *ptr=b;
        file=NULL;
    } else if (!set && *ptr) {
        DebugBreak *b=*ptr;
        *ptr=b->next;
        free(b->file);
        free(b);
    }
    pthread_mutex_unlock(&task_state);
    fprintf(stderr,"%s %s:%ld\n",set?"Breakpoint":"Deleted breakpoint",arg,line);
    free(file);
    return 1;
}
