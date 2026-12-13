//! Dates written in a program are checked when compiling, by the same rules as runtime/time.c and plainc/values.py.

/// What "the ... at the path" gives, in the order runtime/jsonpath.c numbers them.
pub const JSON_WANTS: [&str; 11] = ["text", "int", "float", "bool", "json", "items", "keys", "shape", "texts", "ints", "floats"];

pub const TIME_UNITS: [&str; 7] = ["second", "minute", "hour", "day", "week", "month", "year"];

fn digits(s: &[u8], i: usize, n: usize) -> Option<i64> {
    let part = s.get(i..i + n)?;
    if part.iter().all(|c| c.is_ascii_digit()) {
        Some(part.iter().fold(0, |v, c| v * 10 + (c - b'0') as i64))
    } else {
        None
    }
}

fn month_days(y: i64, m: i64) -> i64 {
    let leap = (y % 4 == 0 && y % 100 != 0) || y % 400 == 0;
    if m == 2 && leap {
        29
    } else {
        [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][(m - 1) as usize]
    }
}

/// Is it a date or a time in ISO 8601, as Plain reads them: "2026-12-01", "2026-12-01T10:30[:00][Z|+05:00]".
pub fn is_moment(text: &str) -> bool {
    let s = text.as_bytes();
    let n = s.len();
    if n < 10 || s[4] != b'-' || s[7] != b'-' {
        return false;
    }
    let (y, mo, d) = match (digits(s, 0, 4), digits(s, 5, 2), digits(s, 8, 2)) {
        (Some(y), Some(mo), Some(d)) => (y, mo, d),
        _ => return false,
    };
    let (mut h, mut mi, mut sec) = (0, 0, 0);
    let mut i = 10;
    if i < n {
        if (s[i] != b'T' && s[i] != b' ') || n < i + 6 || s[i + 3] != b':' {
            return false;
        }
        match (digits(s, i + 1, 2), digits(s, i + 4, 2)) {
            (Some(a), Some(b)) => (h, mi) = (a, b),
            _ => return false,
        }
        i += 6;
        if i < n && s[i] == b':' {
            match digits(s, i + 1, 2) {
                Some(v) => sec = v,
                None => return false,
            }
            i += 3;
        }
        if i < n && s[i] == b'Z' {
            i += 1;
        } else if i < n && (s[i] == b'+' || s[i] == b'-') {
            match (digits(s, i + 1, 2), digits(s, i + 4, 2)) {
                (Some(oh), Some(om)) if n >= i + 6 && s[i + 3] == b':' && oh <= 23 && om <= 59 => i += 6,
                _ => return false,
            }
        }
    }
    i == n && y >= 1 && (1..=12).contains(&mo) && d >= 1 && d <= month_days(y, mo) && h <= 23 && mi <= 59 && sec <= 59
}
