/* Dates and times, written as text in ISO 8601: "2026-12-01", "2026-12-01T10:30:00", "2026-12-01T10:30:00+05:00".
 * Calendar arithmetic, formats and time zones. Time zones are read from the TZif files in /usr/share/zoneinfo by
 * this file itself (not by the C library), and plainc/values.py reads them the same way, so the interpreter and
 * native programs agree on every date. */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "plain_rt.h"

typedef struct {
    int64_t y, mo, d, h, mi, s;
    int has_time, has_zone;
    int64_t off;     /* seconds east of UTC */
} Moment;

static const char *MONTHS[] = {"January", "February", "March", "April", "May", "June", "July",
                               "August", "September", "October", "November", "December"};
static const char *WEEKDAYS[] = {"Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"};
static const int64_t UNIT_SECONDS[] = {1, 60, 3600, 86400, 604800};

static int64_t floor_div(int64_t a, int64_t b) { return a / b - ((a % b != 0) && ((a < 0) != (b < 0))); }
static int64_t floor_mod(int64_t a, int64_t b) { return a - floor_div(a, b) * b; }

static int leap(int64_t y) { return (y % 4 == 0 && y % 100 != 0) || y % 400 == 0; }

static int64_t month_days(int64_t y, int64_t m) {
    static const int n[] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
    return m == 2 && leap(y) ? 29 : n[m - 1];
}

/* days since 1970-01-01 (H. Hinnant's algorithm) */
static int64_t days_from_civil(int64_t y, int64_t m, int64_t d) {
    y -= m <= 2;
    int64_t era = floor_div(y, 400);
    int64_t yoe = y - era * 400;
    int64_t doy = (153 * (m + (m > 2 ? -3 : 9)) + 2) / 5 + d - 1;
    int64_t doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    return era * 146097 + doe - 719468;
}

static void civil_from_days(int64_t z, int64_t *y, int64_t *m, int64_t *d) {
    z += 719468;
    int64_t era = floor_div(z, 146097);
    int64_t doe = z - era * 146097;
    int64_t yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    int64_t doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    int64_t mp = (5 * doy + 2) / 153;
    *d = doy - (153 * mp + 2) / 5 + 1;
    *m = mp < 10 ? mp + 3 : mp - 9;
    *y = yoe + era * 400 + (*m <= 2);
}

/* the wall-clock seconds since 1970 of a moment (its own zone not taken away) */
static int64_t wall(const Moment *t) { return days_from_civil(t->y, t->mo, t->d) * 86400 + t->h * 3600 + t->mi * 60 + t->s; }

static void out_of_range(void) { pl_fail_kind("date", "The date is outside the years 1 to 9999."); }

static void set_wall(Moment *t, int64_t w) {
    int64_t days = floor_div(w, 86400), sec = floor_mod(w, 86400);
    civil_from_days(days, &t->y, &t->mo, &t->d);
    t->h = sec / 3600, t->mi = sec / 60 % 60, t->s = sec % 60;
    if (t->y < 1 || t->y > 9999) out_of_range();
}

static int digits(const char *s, int n, int64_t *out) {
    int64_t v = 0;
    for (int i = 0; i < n; i++) {
        if (s[i] < '0' || s[i] > '9') return 0;
        v = v * 10 + (s[i] - '0');
    }
    *out = v;
    return 1;
}

static int valid(const Moment *t) {
    return t->y >= 1 && t->mo >= 1 && t->mo <= 12 && t->d >= 1 && t->d <= month_days(t->y, t->mo) && t->h <= 23 &&
           t->mi <= 59 && t->s <= 59;
}

static int parse(const char *s, Moment *t) {
    memset(t, 0, sizeof *t);
    size_t n = strlen(s);
    if (n < 10 || !digits(s, 4, &t->y) || s[4] != '-' || !digits(s + 5, 2, &t->mo) || s[7] != '-' ||
        !digits(s + 8, 2, &t->d))
        return 0;
    size_t i = 10;
    if (i < n) {
        if ((s[i] != 'T' && s[i] != ' ') || n < i + 6 || !digits(s + i + 1, 2, &t->h) || s[i + 3] != ':' ||
            !digits(s + i + 4, 2, &t->mi))
            return 0;
        t->has_time = 1;
        i += 6;
        if (i < n && s[i] == ':') {
            if (n < i + 3 || !digits(s + i + 1, 2, &t->s)) return 0;
            i += 3;
        }
        if (i < n && s[i] == 'Z') t->has_zone = 1, i++;
        else if (i < n && (s[i] == '+' || s[i] == '-')) {
            int64_t oh, om;
            if (n < i + 6 || !digits(s + i + 1, 2, &oh) || s[i + 3] != ':' || !digits(s + i + 4, 2, &om) || oh > 23 ||
                om > 59)
                return 0;
            t->has_zone = 1, t->off = (s[i] == '-' ? -1 : 1) * (oh * 3600 + om * 60);
            i += 6;
        }
    }
    return i == n && valid(t);
}

static Moment read_moment(const char *s) {
    Moment t;
    if (!parse(nz(s), &t)) pl_fail_kind("date", "The date \"%s\" is not understood. Write it like 2026-12-01 or 2026-12-01T10:30:00.", nz(s));
    return t;
}

static char *show(const Moment *t) {
    char b[40];
    int k = snprintf(b, sizeof b, "%04lld-%02lld-%02lld", (long long)t->y, (long long)t->mo, (long long)t->d);
    if (t->has_time) k += snprintf(b + k, sizeof b - (size_t)k, "T%02lld:%02lld:%02lld", (long long)t->h, (long long)t->mi, (long long)t->s);
    if (t->has_zone) {
        if (t->off == 0) snprintf(b + k, sizeof b - (size_t)k, "Z");
        else {
            int64_t a = t->off < 0 ? -t->off : t->off;
            snprintf(b + k, sizeof b - (size_t)k, "%c%02lld:%02lld", t->off < 0 ? '-' : '+', (long long)(a / 3600), (long long)(a / 60 % 60));
        }
    }
    return pl_strdup(b);
}

char *pl_moment_now(void) {
    Moment t;
    memset(&t, 0, sizeof t);
    t.has_time = t.has_zone = 1;
    set_wall(&t, (int64_t)time(NULL));
    return show(&t);
}

/* unit: 0 second, 1 minute, 2 hour, 3 day, 4 week, 5 month, 6 year */
char *pl_time_add(const char *text, int64_t n, int32_t unit, int32_t before) {
    Moment t = read_moment(text);
    if (n > 1000000000000LL || n < -1000000000000LL) out_of_range();
    if (before) n = -n;
    if (unit >= 5) {
        if (n > 1000000 || n < -1000000) out_of_range();
        int64_t total = t.y * 12 + (t.mo - 1) + n * (unit == 6 ? 12 : 1);
        t.y = floor_div(total, 12), t.mo = floor_mod(total, 12) + 1;
        if (t.y < 1 || t.y > 9999) out_of_range();
        if (t.d > month_days(t.y, t.mo)) t.d = month_days(t.y, t.mo);
        return show(&t);
    }
    if (unit <= 2) t.has_time = 1;
    set_wall(&t, wall(&t) + n * UNIT_SECONDS[unit]);
    return show(&t);
}

int64_t pl_time_between(const char *a, const char *b, int32_t unit) {
    Moment x = read_moment(a), y = read_moment(b);
    if (x.has_zone != y.has_zone)
        pl_fail_kind("date", "\"%s\" and \"%s\" can't be compared: only one of them has a time zone.", nz(a), nz(b));
    int64_t ax = wall(&x) - x.off, by = wall(&y) - y.off;
    if (unit <= 4) {
        int64_t d = by - ax, u = UNIT_SECONDS[unit];
        return d < 0 ? -((-d) / u) : d / u;
    }
    int sign = 1;
    if (by < ax) {
        int64_t tmp = ax;
        ax = by, by = tmp, sign = -1;
    }
    Moment p, q;
    memset(&p, 0, sizeof p), memset(&q, 0, sizeof q);
    set_wall(&p, ax), set_wall(&q, by);
    int64_t months = (q.y * 12 + q.mo) - (p.y * 12 + p.mo);
    int64_t ps = p.d * 86400 + p.h * 3600 + p.mi * 60 + p.s, qs = q.d * 86400 + q.h * 3600 + q.mi * 60 + q.s;
    if (qs < ps) months--;
    return sign * (unit == 6 ? months / 12 : months);
}

/* ── time zones ── */

typedef struct {
    int64_t n;          /* transitions */
    int64_t *at;        /* UTC seconds */
    uint8_t *type;
    int64_t ntypes;
    int64_t *utoff;
    int has_rule;
    int64_t std_off, dst_off;   /* the rule after the last transition */
    int has_dst;
    int sr[4], er[4];           /* kind (0 J, 1 n, 2 M), a, b, c */
    int64_t stime, etime;
} Zone;

static int64_t be(const unsigned char *p, int n) {
    uint64_t v = 0;
    for (int i = 0; i < n; i++) v = (v << 8) | p[i];
    if (n == 4) return (int32_t)(uint32_t)v;
    return (int64_t)v;
}

static const char *tz_name(const char **p) {
    const char *s = *p;
    if (*s == '<') {
        while (*s && *s != '>') s++;
        if (*s != '>') return NULL;
        *p = s + 1;
        return *p;
    }
    const char *start = s;
    while ((*s >= 'a' && *s <= 'z') || (*s >= 'A' && *s <= 'Z')) s++;
    if (s - start < 3) return NULL;
    *p = s;
    return s;
}

/* [+-]hh[:mm[:ss]] in seconds */
static int tz_time(const char **p, int64_t *out) {
    const char *s = *p;
    int64_t sign = 1, v = 0, part = 0;
    if (*s == '+' || *s == '-') sign = *s == '-' ? -1 : 1, s++;
    if (*s < '0' || *s > '9') return 0;
    for (int k = 0; k < 3; k++) {
        part = 0;
        int nd = 0;
        while (*s >= '0' && *s <= '9' && nd < 3) part = part * 10 + (*s++ - '0'), nd++;
        if (!nd) return 0;
        v += part * (k == 0 ? 3600 : k == 1 ? 60 : 1);
        if (*s != ':' || k == 2) break;
        s++;
    }
    *out = sign * v;
    *p = s;
    return 1;
}

static int tz_number(const char **p, int *out) {
    const char *s = *p;
    int v = 0, nd = 0;
    while (*s >= '0' && *s <= '9' && nd < 4) v = v * 10 + (*s++ - '0'), nd++;
    if (!nd) return 0;
    *out = v;
    *p = s;
    return 1;
}

static int tz_rule(const char **p, int r[4], int64_t *when) {
    const char *s = *p;
    if (*s == 'J') {
        s++;
        r[0] = 0;
        if (!tz_number(&s, &r[1]) || r[1] < 1 || r[1] > 365) return 0;
    } else if (*s == 'M') {
        s++;
        r[0] = 2;
        if (!tz_number(&s, &r[1]) || *s++ != '.' || !tz_number(&s, &r[2]) || *s++ != '.' || !tz_number(&s, &r[3])) return 0;
        if (r[1] < 1 || r[1] > 12 || r[2] < 1 || r[2] > 5 || r[3] > 6) return 0;
    } else {
        r[0] = 1;
        if (!tz_number(&s, &r[1]) || r[1] > 365) return 0;
    }
    *when = 7200;
    if (*s == '/' && (s++, !tz_time(&s, when))) return 0;
    *p = s;
    return 1;
}

static int posix_tz(Zone *z, const char *s) {
    int64_t v;
    if (!tz_name(&s) || !tz_time(&s, &v)) return 0;
    z->std_off = -v, z->has_rule = 1;
    if (!*s) return 1;
    if (!tz_name(&s)) return 0;
    z->has_dst = 1, z->dst_off = z->std_off + 3600;
    if (*s && *s != ',') {
        if (!tz_time(&s, &v)) return 0;
        z->dst_off = -v;
    }
    if (!*s) {   /* no rule written: the rule of the United States */
        z->sr[0] = z->er[0] = 2, z->sr[1] = 3, z->sr[2] = 2, z->sr[3] = 0, z->er[1] = 11, z->er[2] = 1, z->er[3] = 0;
        z->stime = z->etime = 7200;
        return 1;
    }
    if (*s++ != ',' || !tz_rule(&s, z->sr, &z->stime) || *s++ != ',' || !tz_rule(&s, z->er, &z->etime)) return 0;
    return *s == 0;
}

static int64_t weekday_of(int64_t days) { return floor_mod(days + 4, 7); }   /* 0 Sunday */

static int64_t rule_day(const int r[4], int64_t y) {
    int64_t jan1 = days_from_civil(y, 1, 1);
    if (r[0] == 0) return jan1 + r[1] - 1 + (leap(y) && r[1] >= 60);
    if (r[0] == 1) return jan1 + r[1];
    int64_t first = days_from_civil(y, r[1], 1);
    int64_t d = 1 + floor_mod(r[3] - weekday_of(first), 7) + (r[2] - 1) * 7;
    while (d > month_days(y, r[1])) d -= 7;
    return first + d - 1;
}

static int64_t rule_offset(const Zone *z, int64_t t) {
    if (!z->has_dst) return z->std_off;
    int64_t y, m, d;
    civil_from_days(floor_div(t + z->std_off, 86400), &y, &m, &d);
    int64_t start = rule_day(z->sr, y) * 86400 + z->stime - z->std_off;
    int64_t end = rule_day(z->er, y) * 86400 + z->etime - z->dst_off;
    int dst = start < end ? (t >= start && t < end) : !(t >= end && t < start);
    return dst ? z->dst_off : z->std_off;
}

static int64_t zone_offset(const Zone *z, int64_t t) {
    if (z->n == 0 || t < z->at[0]) {
        if (z->n == 0 && z->has_rule) return rule_offset(z, t);
        return z->ntypes ? z->utoff[0] : 0;
    }
    int64_t lo = 0, hi = z->n - 1;     /* the last transition at or before t */
    while (lo < hi) {
        int64_t mid = (lo + hi + 1) / 2;
        if (z->at[mid] <= t) lo = mid;
        else hi = mid - 1;
    }
    if (lo == z->n - 1 && z->has_rule) return rule_offset(z, t);
    return z->utoff[z->type[lo]];
}

static void unknown_zone(const char *name) { pl_fail_kind("date", "I don't know the time zone \"%s\".", name); }

static int load_zone(const char *name, Zone *z) {
    memset(z, 0, sizeof *z);
    size_t len = strlen(name);
    if (!len || len > 200 || name[0] == '/' || strstr(name, "..")) return 0;
    for (size_t i = 0; i < len; i++) {
        char c = name[i];
        if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '/' || c == '_' || c == '-' || c == '+'))
            return 0;
    }
    char path[300];
    snprintf(path, sizeof path, "/usr/share/zoneinfo/%s", name);
    FILE *f = fopen(path, "rb");
    if (!f) return 0;
    unsigned char *b = malloc(1 << 20);
    size_t n = fread(b, 1, 1 << 20, f);
    fclose(f);
    int ok = 0;
    size_t pos = 0;
    if (n < 44 || memcmp(b, "TZif", 4)) goto done;
    int version = b[4];
    for (int pass = 0; pass < 2; pass++) {
        if (pos + 44 > n || memcmp(b + pos, "TZif", 4)) goto done;
        int64_t isut = be(b + pos + 20, 4), isstd = be(b + pos + 24, 4), leapc = be(b + pos + 28, 4);
        int64_t timec = be(b + pos + 32, 4), typec = be(b + pos + 36, 4), charc = be(b + pos + 40, 4);
        if (isut < 0 || isstd < 0 || leapc < 0 || timec < 0 || typec < 1 || charc < 0 || timec > 100000 || typec > 256) goto done;
        int w = pass == 0 ? 4 : 8;
        size_t need = (size_t)(timec * w + timec + typec * 6 + charc + leapc * (w + 4) + isstd + isut);
        pos += 44;
        if (pos + need > n) goto done;
        if (pass == 1 || version < '2') {
            z->n = timec, z->ntypes = typec;
            z->at = pl_alloc((timec ? timec : 1) * (int64_t)sizeof(int64_t));
            z->type = pl_alloc(timec ? timec : 1);
            z->utoff = pl_alloc(typec * (int64_t)sizeof(int64_t));
            for (int64_t i = 0; i < timec; i++) z->at[i] = be(b + pos + i * w, w);
            for (int64_t i = 0; i < timec; i++) {
                z->type[i] = b[pos + timec * w + i];
                if (z->type[i] >= typec) goto done;
            }
            for (int64_t i = 0; i < typec; i++) z->utoff[i] = be(b + pos + timec * w + timec + i * 6, 4);
            pos += need;
            if (pass == 1 && pos < n && b[pos] == '\n') {
                size_t e = pos + 1;
                while (e < n && b[e] != '\n') e++;
                if (e < n && e > pos + 1) {
                    char rule[256];
                    size_t rl = e - pos - 1 < 255 ? e - pos - 1 : 255;
                    memcpy(rule, b + pos + 1, rl);
                    rule[rl] = 0;
                    Zone r = *z;
                    if (posix_tz(&r, rule)) *z = r;
                    else goto done;
                }
            }
            ok = 1;
            break;
        }
        pos += need;
    }
done:
    free(b);
    return ok;
}

int pl_valid_visitor_zone(const char *name) {
    Zone zone;
    return !strcmp(name, "UTC") || (*name && strncmp(name, "posix/", 6) && strncmp(name, "right/", 6) && load_zone(name, &zone));
}

/* the zone's offset at a UTC moment; fixed offsets "+05:00" and "UTC" need no file */
static int64_t offset_in(const char *name, int64_t t, Zone *z, int *loaded) {
    if (!strcmp(name, "UTC") || !strcmp(name, "Z")) return 0;
    if ((name[0] == '+' || name[0] == '-') && strlen(name) == 6) {
        int64_t oh, om;
        if (digits(name + 1, 2, &oh) && name[3] == ':' && digits(name + 4, 2, &om) && oh <= 23 && om <= 59)
            return (name[0] == '-' ? -1 : 1) * (oh * 3600 + om * 60);
        unknown_zone(name);
    }
    if (!*loaded) {
        if (!load_zone(name, z)) unknown_zone(name);
        *loaded = 1;
    }
    return zone_offset(z, t);
}

char *pl_in_zone(const char *text, const char *zone) {
    Moment t = read_moment(text);
    zone = nz(zone);
    Zone z;
    int loaded = 0;
    int64_t utc;
    if (t.has_zone) utc = wall(&t) - t.off;
    else {   /* a time without a zone is a time in that zone */
        int64_t w = wall(&t);
        utc = w - offset_in(zone, w - offset_in(zone, w, &z, &loaded), &z, &loaded);
    }
    int64_t off = offset_in(zone, utc, &z, &loaded);
    Moment r;
    memset(&r, 0, sizeof r);
    r.has_time = r.has_zone = 1, r.off = off;
    set_wall(&r, utc + off);
    return show(&r);
}

/* ── formats: YYYY MM DD hh mm ss Month Weekday ── */

static const char *TOKENS[] = {"YYYY", "Month", "Weekday", "MM", "DD", "hh", "mm", "ss"};

static int token_at(const char *f) {
    for (int k = 0; k < 8; k++)
        if (!strncmp(f, TOKENS[k], strlen(TOKENS[k]))) return k;
    return -1;
}

char *pl_date_format(const char *text, const char *format) {
    Moment t = read_moment(text);
    Buf o = {0};
    buf_puts(&o, "");
    char tmp[16];
    for (const char *f = nz(format); *f;) {
        int k = token_at(f);
        if (k < 0) {
            buf_putc(&o, *f++);
            continue;
        }
        f += strlen(TOKENS[k]);
        int64_t v[] = {t.y, 0, 0, t.mo, t.d, t.h, t.mi, t.s};
        if (k == 1) buf_puts(&o, MONTHS[t.mo - 1]);
        else if (k == 2) buf_puts(&o, WEEKDAYS[weekday_of(days_from_civil(t.y, t.mo, t.d))]);
        else {
            snprintf(tmp, sizeof tmp, k == 0 ? "%04lld" : "%02lld", (long long)v[k]);
            buf_puts(&o, tmp);
        }
    }
    return buf_take(&o);
}

static int lower_eq(const char *a, const char *b, size_t n) {
    for (size_t i = 0; i < n; i++) {
        char x = a[i], y = b[i];
        if (x >= 'A' && x <= 'Z') x += 32;
        if (y >= 'A' && y <= 'Z') y += 32;
        if (x != y) return 0;
    }
    return 1;
}

char *pl_date_read(const char *text, const char *format) {
    const char *s = nz(text), *f = nz(format);
    Moment t;
    memset(&t, 0, sizeof t);
    int seen[8] = {0};
    while (*f) {
        int k = token_at(f);
        if (k < 0) {
            if (*s != *f) goto bad;
            s++, f++;
            continue;
        }
        f += strlen(TOKENS[k]);
        seen[k] = 1;
        if (k == 1 || k == 2) {
            const char **names = k == 1 ? MONTHS : WEEKDAYS;
            int found = -1;
            for (int i = 0; i < (k == 1 ? 12 : 7) && found < 0; i++)
                if (strlen(s) >= strlen(names[i]) && lower_eq(s, names[i], strlen(names[i]))) found = i;
            if (found < 0) goto bad;
            s += strlen(names[found]);
            if (k == 1) t.mo = found + 1;
            continue;
        }
        int max = k == 0 ? 4 : 2, nd = 0;
        int64_t v = 0;
        while (nd < max && *s >= '0' && *s <= '9') v = v * 10 + (*s++ - '0'), nd++;
        if (nd < (k == 0 ? 4 : 1)) goto bad;
        int64_t *slot[] = {&t.y, NULL, NULL, &t.mo, &t.d, &t.h, &t.mi, &t.s};
        *slot[k] = v;
    }
    if (*s || !seen[0] || !(seen[1] || seen[3]) || !seen[4]) goto bad;
    t.has_time = seen[5] || seen[6] || seen[7];
    if (!valid(&t)) goto bad;
    return show(&t);
bad:
    pl_fail_kind("date", "\"%s\" is not a date written as \"%s\".", nz(text), nz(format));
}
