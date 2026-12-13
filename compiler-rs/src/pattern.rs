//! Patterns written in a program are checked when compiling, with the same grammar and messages as
//! runtime/pattern.c and plainc/values.py: a copy of that compiler that only counts the instructions it would make.

const MAX_CODE: usize = 100000;
const MAX_COUNT: i64 = 1000;

type R<T> = Result<T, &'static str>;

struct P {
    p: Vec<u32>,
    i: usize,
    len: usize,
}

fn alnum(c: Option<u32>) -> bool {
    matches!(c, Some(c) if (48..=57).contains(&c) || (65..=90).contains(&c) || (97..=122).contains(&c))
}

fn is(c: Option<u32>, chars: &str) -> bool {
    matches!(c, Some(c) if chars.chars().any(|x| x as u32 == c))
}

impl P {
    fn emit(&mut self, k: usize) -> R<()> {
        if self.len + k > MAX_CODE {
            return Err("the pattern is too long");
        }
        self.len += k;
        Ok(())
    }

    fn peek(&self) -> Option<u32> {
        self.p.get(self.i).copied()
    }

    fn escape(&mut self) -> R<u32> {
        let e = self.peek().ok_or("it ends with \\")?;
        self.i += 1;
        Ok(e)
    }

    fn class(&mut self) -> R<()> {
        if is(self.peek(), "^") {
            self.i += 1;
        }
        let mut first = true;
        loop {
            let ch = self.peek().ok_or("a [ is not closed")?;
            if ch == ']' as u32 && !first {
                break;
            }
            first = false;
            self.i += 1;
            let mut lo = ch;
            if ch == '\\' as u32 {
                let e = self.escape()?;
                if is(Some(e), "dws") {
                    continue;
                }
                if is(Some(e), "DWS") {
                    return Err("\\D, \\W and \\S can't be inside [ ]");
                }
                if alnum(Some(e)) && !is(Some(e), "nt") {
                    return Err("it has an escape it does not know");
                }
                lo = escaped(e);
            }
            if is(self.peek(), "-") && self.i + 1 < self.p.len() && self.p[self.i + 1] != ']' as u32 {
                self.i += 1;
                let mut hi = self.peek().unwrap();
                self.i += 1;
                if hi == '\\' as u32 {
                    let e = self.escape()?;
                    if alnum(Some(e)) && !is(Some(e), "nt") {
                        return Err("it has an escape it does not know");
                    }
                    hi = escaped(e);
                }
                if hi < lo {
                    return Err("a range in [ ] is the wrong way round");
                }
            }
        }
        self.i += 1;
        self.emit(1)
    }

    fn atom(&mut self) -> R<bool> {
        let ch = match self.peek() {
            None => return Ok(false),
            Some(c) if c == '|' as u32 || c == ')' as u32 => return Ok(false),
            Some(c) => c,
        };
        self.i += 1;
        match char::from_u32(ch).unwrap_or('\0') {
            '(' => {
                if is(self.peek(), "?") {
                    if self.i + 1 < self.p.len() && self.p[self.i + 1] == ':' as u32 {
                        self.i += 2;
                    } else {
                        return Err("(? is only allowed as (?:");
                    }
                }
                self.alt()?;
                if !is(self.peek(), ")") {
                    return Err("a ( is not closed");
                }
                self.i += 1;
            }
            '[' => self.class()?,
            '*' | '+' | '?' | '{' => return Err("*, +, ? or { } has nothing to repeat"),
            '\\' => {
                let e = self.escape()?;
                if alnum(Some(e)) && !is(Some(e), "ntdwsDWS") {
                    return Err("it has an escape it does not know");
                }
                self.emit(1)?;
            }
            _ => self.emit(1)?,
        }
        Ok(true)
    }

    fn number(&mut self) -> Option<i64> {
        let (mut v, mut any) = (0i64, false);
        while let Some(c) = self.peek().filter(|c| (48..=57).contains(c)) {
            if v < 100000 {
                v = v * 10 + (c - 48) as i64;
            }
            self.i += 1;
            any = true;
        }
        if any {
            Some(v)
        } else {
            None
        }
    }

    fn seq(&mut self) -> R<()> {
        loop {
            let start = self.len;
            if !self.atom()? {
                return Ok(());
            }
            let q = self.peek();
            let (lo, hi) = if is(q, "*") {
                (0, -1)
            } else if is(q, "+") {
                (1, -1)
            } else if is(q, "?") {
                (0, 1)
            } else if is(q, "{") {
                self.i += 1;
                let lo = self.number().ok_or("{ } is not a count")?;
                let mut hi = lo;
                if is(self.peek(), ",") {
                    self.i += 1;
                    hi = self.number().unwrap_or(-1);
                }
                if !is(self.peek(), "}") {
                    return Err("{ } is not a count");
                }
                if lo > MAX_COUNT || hi > MAX_COUNT {
                    return Err("a count is too large");
                }
                if hi != -1 && hi < lo {
                    return Err("the counts in { } are the wrong way round");
                }
                (lo, hi)
            } else {
                continue;
            };
            self.i += 1;
            if is(self.peek(), "?") {
                self.i += 1;
            }
            if is(self.peek(), "*+?{") {
                return Err("*, +, ? or { } has nothing to repeat");
            }
            let blen = self.len - start;
            self.len = start;
            for _ in 0..lo {
                self.emit(blen)?;
            }
            if hi == -1 {
                self.emit(2)?;
                self.emit(blen)?;
                self.emit(2)?;
            } else {
                for _ in 0..(hi - lo) {
                    self.emit(1)?;
                    self.emit(blen)?;
                }
            }
        }
    }

    fn alt(&mut self) -> R<()> {
        let start = self.len;
        self.seq()?;
        if !is(self.peek(), "|") {
            return Ok(());
        }
        let alen = self.len - start;
        self.len = start;
        self.emit(1)?;
        self.emit(alen)?;
        self.emit(1)?;
        self.i += 1;
        self.alt()
    }
}

fn escaped(e: u32) -> u32 {
    if e == 'n' as u32 {
        10
    } else if e == 't' as u32 {
        9
    } else {
        e
    }
}

/// Why the pattern can't be used, or None. `whole`: it must match the whole text.
pub fn pattern_problem(source: &str, whole: bool) -> Option<&'static str> {
    let mut c = P { p: source.chars().map(|c| c as u32).collect(), i: 0, len: 0 };
    let r = c.alt().and_then(|_| if is(c.peek(), ")") { Err("a ) has no (") } else { Ok(()) }).and_then(|_| c.emit(if whole { 2 } else { 1 }));
    r.err()
}
