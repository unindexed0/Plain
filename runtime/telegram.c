/* Telegram Bot API over libcurl, per-user memory for "their ..." and saving memory to disk.
 * Built only for bots (programs with "when someone sends ..."). */
#define PL_WITH_CURL
#include "libs.h"
#define GC_THREADS
#include <gc.h>
#include <pthread.h>
#include <stdio.h>
#include <errno.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "json.h"

char *pl_out_take(void);

/* ── HTTP ── */

static const char *api_base, *token;
static int idle_exit;

static size_t on_data(char *p, size_t size, size_t n, void *ud) {
    buf_put(ud, p, size * n);
    return size * n;
}

static J *api(const char *method, const char *body) {
    Buf url = {0}, resp = {0};
    buf_puts(&url, api_base);
    buf_puts(&url, "/bot");
    buf_puts(&url, token);
    buf_putc(&url, '/');
    buf_puts(&url, method);
    CURL *c = curl_easy_init();
    struct curl_slist *h = curl_slist_append(NULL, "Content-Type: application/json");
    curl_easy_setopt(c, CURLOPT_URL, url.p);
    curl_easy_setopt(c, CURLOPT_HTTPHEADER, h);
    curl_easy_setopt(c, CURLOPT_POSTFIELDS, body);
    curl_easy_setopt(c, CURLOPT_WRITEFUNCTION, on_data);
    curl_easy_setopt(c, CURLOPT_WRITEDATA, &resp);
    curl_easy_setopt(c, CURLOPT_TIMEOUT, 90L);
    curl_easy_setopt(c, CURLOPT_NOSIGNAL, 1L);
    CURLcode rc = curl_easy_perform(c);
    curl_slist_free_all(h);
    curl_easy_cleanup(c);
    if (rc != CURLE_OK) {
        fprintf(stderr, "Network problem while talking to Telegram: %s\n", curl_easy_strerror(rc));
        return NULL;
    }
    J *root = jparse(resp.p ? resp.p : "");
    J *ok = jget(root, "ok");
    if (!ok || !ok->i) {
        J *d = jget(root, "description");
        fflush(stdout);
        fprintf(stderr, "Telegram refused the request: %s\n", d && d->s ? d->s : "unknown error");
        exit(1);
    }
    return root;
}

/* ── memory: per-user variables and saving to disk ── */

typedef struct {
    long long chat;
    int64_t *cells;
    double oidc_until;       /* memory-only; never serialized as an app field */
} User;

typedef struct {
    const char *name, *desc;
    void *addr;
} Global;

/* Each visitor's (or chat's) values. Rules of a site run in several threads, each for one visitor at a time:
   the list of visitors is changed under a lock, and a thread keeps the visitor it works for. */
static User **users;
static int nusers, capusers, nslots;
static int *index_of;               /* open addressing on the visitor's number: a place in users plus 1, or 0 */
static int index_cap;
static pthread_mutex_t users_lock = PTHREAD_MUTEX_INITIALIZER;
static const char **slot_names, **slot_descs;
static _Thread_local long long cur_chat;
static _Thread_local User *cur_user;
static const char *persist_path;
static const Global *globals;
static int nglobals;

static int place(long long chat) {
    unsigned long long h = (unsigned long long)chat * 0x9E3779B97F4A7C15ULL;
    int i = (int)(h >> 40) & (index_cap - 1);
    while (index_of[i] && users[index_of[i] - 1]->chat != chat) i = (i + 1) & (index_cap - 1);
    return i;
}

static void reindex(void) {
    while (index_cap < 2 * (nusers + 1)) index_cap = index_cap ? index_cap * 2 : 64;
    index_of = GC_MALLOC_ATOMIC(index_cap * sizeof(int));
    memset(index_of, 0, index_cap * sizeof(int));
    for (int u = 0; u < nusers; u++) index_of[place(users[u]->chat)] = u + 1;
}

static User *find(long long chat) {
    if (!index_cap) return NULL;
    int i = index_of[place(chat)];
    return i ? users[i - 1] : NULL;
}

/* the visitor's values, made (zero, empty) the first time they are used */
static User *user(long long chat) {
    pthread_mutex_lock(&users_lock);
    User *u = find(chat);
    if (!u) {
        if (nusers == capusers) {
            capusers = capusers ? capusers * 2 : 16;
            User **grown = GC_MALLOC(capusers * sizeof *grown);
            if (users) memcpy(grown, users, nusers * sizeof *users);
            users = grown;
        }
        u = GC_MALLOC(sizeof *u);
        u->chat = chat;
        u->oidc_until = 0;
        u->cells = GC_MALLOC((nslots ? nslots : 1) * sizeof(int64_t));
        for (int k = 0; k < nslots; k++) u->cells[k] = pl_zero_slot(slot_descs[k]);
        users[nusers++] = u;
        if (2 * nusers > index_cap) reindex();
        else index_of[place(chat)] = nusers;
    }
    pthread_mutex_unlock(&users_lock);
    return u;
}

void *pl_user_slot(int k) {
    if (!cur_user) cur_user = user(cur_chat);
    return &cur_user->cells[k];
}

double pl_user_oidc_until(void) {
    if (!cur_user) {
        pthread_mutex_lock(&users_lock);
        cur_user = find(cur_chat);
        pthread_mutex_unlock(&users_lock);
    }
    return cur_user ? cur_user->oidc_until : 0;
}
void pl_user_set_oidc_until(double until) {
    if (!cur_user) cur_user = user(cur_chat);
    cur_user->oidc_until = until;
}

/* used by the web server (web.c): visitors are users too */
void pl_users_setup(int n, const char **names, const char **descs) {
    nslots = n;
    slot_names = names;
    slot_descs = descs;
}
void pl_use_user(long long id) {
    cur_chat = id;
    cur_user = NULL;
}
/* start a new visit: the visitor's values move to a new id (web.c gives it a new cookie) */
void pl_move_user(long long id) {
    pthread_mutex_lock(&users_lock);
    User *u = find(cur_chat);
    if (u) {
        u->chat = id;
        reindex();
    }
    pthread_mutex_unlock(&users_lock);
    cur_chat = id;
    cur_user = u;
}
static void save(void);
void pl_memory_save(void) {
    if (persist_path) save();
}
void (*pl_reply_hook)(const char *text);   /* set by the web server: replies go into the page */

static int64_t global_get(const Global *g) {
    if (*g->desc == 'b') return *(unsigned char *)g->addr & 1;
    return *(int64_t *)g->addr;
}

static void global_set(const Global *g, int64_t v) {
    if (*g->desc == 'b') *(unsigned char *)g->addr = v != 0;
    else *(int64_t *)g->addr = v;
}

static char *memory_image(void) {
    Buf b = {0};
    buf_puts(&b, "{\"globals\": {");
    for (int k = 0; k < nglobals; k++) {
        if (k) buf_puts(&b, ", ");
        json_text(&b, globals[k].name);
        buf_puts(&b, ": ");
        pl_json_write(&b, global_get(&globals[k]), globals[k].desc);
    }
    buf_puts(&b, "}, \"users\": {");
    for (int u = 0; u < nusers; u++) {
        char tmp[32];
        snprintf(tmp, sizeof tmp, "%s\"%lld\": {", u ? ", " : "", users[u]->chat);
        buf_puts(&b, tmp);
        for (int k = 0; k < nslots; k++) {
            if (k) buf_puts(&b, ", ");
            json_text(&b, slot_names[k]);
            buf_puts(&b, ": ");
            pl_json_write(&b, users[u]->cells[k], slot_descs[k]);
        }
        buf_putc(&b, '}');
    }
    buf_puts(&b, "}}");
    return buf_take(&b);
}

static void save(void) {
    const char *image = memory_image();
    Buf tmp = {0};
    buf_puts(&tmp, persist_path);
    buf_puts(&tmp, ".tmp");
    FILE *f = fopen(tmp.p, "wb");
    if (!f) {
        fprintf(stderr, "I can't save the memory to \"%s\".\n", persist_path);
        return;
    }
    fwrite(image, 1, strlen(image), f);
    fclose(f);
    rename(tmp.p, persist_path);
}

int pl_shared_active(void) __attribute__((weak));
char *pl_shared_image(const char *, int64_t *, int64_t *, char *, int) __attribute__((weak));
int64_t pl_shared_commit(const char *, int64_t, const char *, const char *, int) __attribute__((weak));
void pl_shared_web_key(const char *, int64_t) __attribute__((weak));

static const char *shared_shape;
static _Thread_local int64_t shared_revision;
static char shared_secret[65];

static void restore_memory(const char *image, int replace) {
    J *root = jparse(image);
    J *gs = jget(root, "globals"), *us = jget(root, "users");
    if (replace && (!gs || gs->type != J_OBJ || !us || us->type != J_OBJ)) {
        jfree(root);
        pl_fail_kind("database", "Invalid shared PostgreSQL app memory.");
    }
    if (replace) {
        users = NULL;
        nusers = capusers = index_cap = 0;
        index_of = NULL;
        cur_user = NULL;
    }
    for (int k = 0; k < nglobals; k++) {
        J *v = jget(gs, globals[k].name);
        if (v) global_set(&globals[k], pl_json_read(v, globals[k].desc));
    }
    for (int u = 0; us && us->type == J_OBJ && u < us->len; u++) {
        int64_t chat;
        if (replace || !pl_match_int(us->keys[u], &chat)) {
            /* Restore canonical secure 62-bit visitor IDs even from local memory.
             * Keep accepting the existing authored-number range (including older
             * signed chat IDs) for local storage. Shared memory stays canonical. */
            const char *id = us->keys[u];
            if (id[0] < '1' || id[0] > '9' || id[strspn(id, "0123456789")]) continue;
            char *end;
            errno = 0;
            long long parsed = strtoll(id, &end, 10);
            if (errno || *end || parsed <= 0 || parsed > 0x3FFFFFFFFFFFFFFFLL) continue;
            chat = parsed;
        }
        User *usr = user(chat);
        for (int k = 0; k < nslots; k++) {
            J *v = jget(us->items[u], slot_names[k]);
            if (v) usr->cells[k] = pl_json_read(v, slot_descs[k]);
        }
    }
    jfree(root);
}

void pl_memory_shared_load(void) {
    int64_t live;
    char secret[65];
    const char *image = pl_shared_image(shared_shape, &shared_revision, &live, secret, 0);
    if (memcmp(secret, shared_secret, sizeof secret))
        pl_fail_kind("database", "The shared PostgreSQL session key changed; restart this instance.");
    restore_memory(image, 1);
}

int64_t pl_memory_shared_commit(int notify) {
    return pl_shared_commit(shared_shape, shared_revision, memory_image(), shared_secret, notify);
}

void pl_persist(const char *path, const Global *table, int n) {
    globals = table;
    nglobals = n;
    if (pl_shared_active && pl_shared_active()) {
        Buf shape = {0};
        for (int k = 0; k < n; k++) {
            json_text(&shape, table[k].name);
            json_text(&shape, table[k].desc);
        }
        for (int k = 0; k < nslots; k++) {
            json_text(&shape, slot_names[k]);
            json_text(&shape, slot_descs[k]);
        }
        shared_shape = buf_take(&shape);
        int64_t live;
        shared_revision = -1;
        const char *image = pl_shared_image(shared_shape, &shared_revision, &live, shared_secret, 1);
        if (image) restore_memory(image, 1);
        else {
            unsigned char raw[32];
            pl_random_bytes(raw, sizeof raw);
            for (size_t k = 0; k < sizeof raw; k++) snprintf(shared_secret + 2*k, 3, "%02x", raw[k]);
        }
        live = pl_memory_shared_commit(0);
        pl_shared_web_key(shared_secret, live);
        return;
    }
    persist_path = pl_strdup(path);
    FILE *f = fopen(persist_path, "rb");
    if (!f) return;
    Buf b = {0};
    char chunk[65536];
    size_t got;
    while ((got = fread(chunk, 1, sizeof chunk, f)) > 0) buf_put(&b, chunk, got);
    fclose(f);
    restore_memory(b.p ? b.p : "", 0);
}

/* ── the bot loop ── */

static long long offset;
static char *cur_text, *cur_name;
static J *pending;
static int pending_i, handled;
static char **buttons;
static int nbuttons;

void pl_bot_start(int n, const char **names, const char **descs) {
    nslots = n;
    slot_names = names;
    slot_descs = descs;
    token = getenv("TELEGRAM_BOT_TOKEN");
    if (!token || !*token) {
        fprintf(stderr, "Set TELEGRAM_BOT_TOKEN to your bot's token first. You get one from @BotFather in Telegram.\n");
        exit(1);
    }
    api_base = getenv("TELEGRAM_API_URL");
    if (!api_base || !*api_base) api_base = "https://api.telegram.org";
    idle_exit = getenv("PLAIN_BOT_EXIT_WHEN_IDLE") != NULL;
    if (!pl_load_curl()) {
        fprintf(stderr, "%s\n", PL_NO_CURL);
        exit(1);
    }
    curl_global_init(CURL_GLOBAL_DEFAULT);
    fprintf(stderr, "The bot is running. Press Ctrl+C to stop.\n");
}

int pl_bot_next(void) {
    if (handled && persist_path) save();
    handled = 0;
    for (;;) {
        J *result = jget(pending, "result");
        while (result && pending_i < result->len) {
            J *u = result->items[pending_i++];
            J *id = jget(u, "update_id");
            if (id && id->i >= offset) offset = id->i + 1;
            J *m = jget(u, "message");
            J *t = jget(m, "text"), *chat = jget(m, "chat");
            if (!t || t->type != J_STR || !jget(chat, "id")) continue;
            J *fn = jget(jget(m, "from"), "first_name");
            cur_text = pl_strdup(t->s);
            cur_name = pl_strdup(fn && fn->s ? fn->s : "");
            pl_use_user(jget(chat, "id")->i);
            fprintf(stderr, "[%s] %s\n", cur_name, cur_text);
            handled = 1;
            return 1;
        }
        jfree(pending);
        pending = NULL;
        pending_i = 0;
        char body[160];
        snprintf(body, sizeof body, "{\"offset\":%lld,\"timeout\":%d,\"allowed_updates\":[\"message\"]}", offset,
                 idle_exit ? 0 : 30);
        pending = api("getUpdates", body);
        if (!pending) {
            if (idle_exit) return 0;
            sleep(3);
            continue;
        }
        J *r = jget(pending, "result");
        if (idle_exit && (!r || r->len == 0)) return 0;
    }
}

const char *pl_msg_text(void) { return nz(cur_text); }
const char *pl_msg_name(void) { return nz(cur_name); }
int pl_msg_is_number(void) { return pl_match_int(cur_text, NULL); }

long long pl_msg_number(void) {
    int64_t v;
    return pl_match_int(cur_text, &v) ? v : 0;
}

void pl_button(const char *s) {
    if (pl_reply_hook) return;
    char **grown = GC_MALLOC((nbuttons + 1) * sizeof *grown);
    if (buttons) memcpy(grown, buttons, nbuttons * sizeof *buttons);
    buttons = grown;
    buttons[nbuttons++] = pl_strdup(s);
}

void pl_out_reply(void) {
    char *text = pl_out_take();
    if (pl_reply_hook) {         /* a site: buttons under a message are for chats */
        pl_reply_hook(text);
        return;
    }
    Buf b = {0};
    char head[64];
    snprintf(head, sizeof head, "{\"chat_id\":%lld,\"text\":", cur_chat);
    buf_puts(&b, head);
    json_text(&b, *text ? text : " ");
    if (nbuttons) {
        buf_puts(&b, ",\"reply_markup\":{\"resize_keyboard\":true,\"keyboard\":[");
        for (int k = 0; k < nbuttons; k++) {
            if (k % 3 == 0) buf_puts(&b, k ? "],[" : "[");
            else buf_putc(&b, ',');
            buf_puts(&b, "{\"text\":");
            json_text(&b, buttons[k]);
            buf_putc(&b, '}');
        }
        buf_puts(&b, "]]}");
        nbuttons = 0;
        buttons = NULL;
    }
    buf_putc(&b, '}');
    jfree(api("sendMessage", b.p));
}
