//! From source text to canonical tokens: sentences, tokens, normalization, synonyms.
//! Mirrors plainc/syntax.py.

use std::collections::{HashMap, HashSet};

use indexmap::IndexMap;

use crate::pyfmt::float_repr;

pub const LEXICON_JSON: &str = include_str!("../../lexicon.json");

#[derive(Clone, Debug)]
pub struct EngError {
    pub message: String,
    pub line: u32,
    pub file: String,
    pub ambiguity: bool,
    pub token_span: Option<((u32, u32), (u32, u32))>,
    pub range: Option<[u32; 4]>, // UTF-16 start line/column, end line/column, all zero-based
    pub more: Vec<EngError>, // the other problems found in the same program, after this one
}

impl EngError {
    pub fn new(message: impl Into<String>, line: u32, file: &str) -> EngError {
        EngError { message: message.into(), line, file: file.to_string(), ambiguity: false, token_span: None, range: None, more: vec![] }
    }

    /// This problem and the others found with it, each with its file and line.
    pub fn report(&self, default_file: &str) -> String {
        std::iter::once(self).chain(self.more.iter()).map(|e| e.one_report(default_file)).collect::<Vec<_>>().join("\n\n")
    }

    pub fn one_report(&self, default_file: &str) -> String {
        let file = crate::pyfmt::basename(if self.file.is_empty() { default_file } else { &self.file });
        if self.line > 0 {
            format!("{}, line {}:\n{}", file, self.line, self.message)
        } else if !file.is_empty() {
            format!("{}:\n{}", file, self.message)
        } else {
            self.message.clone()
        }
    }
}

pub type Res<T> = Result<T, EngError>;

pub struct Lexicon {
    pub articles: HashSet<String>,
    pub filler: HashSet<String>,
    pub label_words: HashSet<String>,
    pub contractions: HashMap<String, String>,
    pub numbers: HashMap<String, i64>,
    pub repeat_words: HashMap<String, i64>,
    pub symbols: HashMap<String, String>,
    pub phrases: HashMap<Vec<String>, String>,
    pub max_phrase: usize,
    pub phrase_starts: HashSet<(String, String)>,
    pub print_forms: HashSet<String>,
    pub single_forms: Vec<String>,
    pub protected: HashSet<String>,
    pub currencies: IndexMap<String, (String, u32)>, // "usd" -> ("dollars", 2)
}

impl Lexicon {
    pub fn load() -> Lexicon {
        Self::from_json(LEXICON_JSON)
    }

    pub fn from_json(json: &str) -> Lexicon {
        let data: serde_json::Value = serde_json::from_str(json).expect("lexicon.json");
        let strings = |k: &str| -> HashSet<String> {
            data[k].as_array().unwrap().iter().map(|v| v.as_str().unwrap().to_string()).collect()
        };
        let ints = |k: &str| -> HashMap<String, i64> {
            data[k].as_object().unwrap().iter().map(|(a, b)| (a.clone(), b.as_i64().unwrap())).collect()
        };
        let texts = |k: &str| -> HashMap<String, String> {
            data[k].as_object().unwrap().iter().map(|(a, b)| (a.clone(), b.as_str().unwrap().to_string())).collect()
        };
        let mut phrases: IndexMap<Vec<String>, String> = IndexMap::new();
        for (kw, forms) in data["words"].as_object().unwrap() {
            for form in forms.as_array().unwrap() {
                let key: Vec<String> = form.as_str().unwrap().split_whitespace().map(String::from).collect();
                phrases.insert(key, kw.clone());
            }
        }
        let max_phrase = phrases.keys().map(|p| p.len()).max().unwrap_or(1);
        let phrase_starts = phrases.keys().filter(|p| p.len() > 1).map(|p| (p[0].clone(), p[1].clone())).collect();
        let print_forms = phrases
            .iter()
            .filter(|(p, kw)| (kw.as_str() == "PRINT" || kw.as_str() == "REPLY") && p.len() == 1)
            .map(|(p, _)| p[0].clone())
            .collect();
        let mut single_forms: Vec<String> = phrases.keys().filter(|p| p.len() == 1).map(|p| p[0].clone()).collect();
        single_forms.sort();
        Lexicon {
            articles: strings("articles"),
            filler: strings("filler"),
            label_words: strings("label_words"),
            contractions: texts("contractions"),
            numbers: ints("numbers"),
            repeat_words: ints("repeat_words"),
            symbols: texts("symbols"),
            phrases: phrases.into_iter().collect(),
            max_phrase,
            phrase_starts,
            print_forms,
            single_forms,
            protected: HashSet::new(),
            currencies: data["currencies"]
                .as_object()
                .map(|o| {
                    o.iter()
                        .map(|(k, v)| (k.clone(), (v["name"].as_str().unwrap().to_string(), v["digits"].as_u64().unwrap() as u32)))
                        .collect()
                })
                .unwrap_or_default(),
        }
    }
}

#[derive(Clone, Debug)]
pub struct Tok {
    pub kind: String, // WORD NUM DEC STR COMMA LP RP SYM or a canonical keyword (PRINT, IS, ...)
    pub value: String, // lowercase word / string / keyword source text; digits for NUM
    pub num: i64,
    pub dec: f64,
    pub text: String, // original spelling
    pub sym: bool,    // operator written as a symbol (+ * >) rather than a word
    pub pos: usize,   // place in the sentence after synonyms are applied
}

impl Tok {
    pub fn new(kind: &str, value: &str, text: &str) -> Tok {
        Tok { kind: kind.into(), value: value.into(), num: 0, dec: 0.0, text: text.into(), sym: false, pos: 0 }
    }
    pub fn word(value: &str, text: &str) -> Tok {
        Tok::new("WORD", value, text)
    }
    pub fn int(n: i64, text: &str) -> Tok {
        Tok { kind: "NUM".into(), value: n.to_string(), num: n, dec: 0.0, text: text.into(), sym: false, pos: 0 }
    }
    pub fn is_word(&self, values: &[&str]) -> bool {
        self.kind == "WORD" && values.contains(&self.value.as_str())
    }
}

#[derive(Clone, Debug)]
pub struct Sentence {
    pub text: String,
    pub line: u32,
    pub file: String,
    pub header_colon: bool,
    pub(crate) origins: Option<std::rc::Rc<[SourceOrigin]>>,
}

pub fn normalize_quotes(src: &str) -> String {
    src.replace(['\u{201c}', '\u{201d}'], "\"").replace(['\u{2018}', '\u{2019}'], "'")
}

fn is_apostrophe(s: &[char], i: usize) -> bool {
    i > 0 && i + 1 < s.len() && s[i - 1].is_alphanumeric() && s[i + 1].is_alphanumeric()
}

pub fn is_comment(line: &str) -> bool {
    let s = line.trim().to_lowercase();
    s.starts_with("note:") || s.starts_with('#')
}

const CONTINUE_WORDS: [&str; 6] = ["and", "or", "with", "of", "to", "by"];

pub fn continues(text: &str) -> bool {
    let t = text.trim_end();
    if t.is_empty() || t.ends_with(['.', ':', '"', '\'']) {
        return false;
    }
    if t.ends_with(',') {
        return true;
    }
    let lower = t.to_lowercase();
    let words: Vec<&str> = lower.split_whitespace().collect();
    let n = words.len();
    CONTINUE_WORDS.contains(&words[n - 1])
        || (n > 1 && ((words[n - 2] == "and" && words[n - 1] == "then") || (words[n - 2] == "followed" && words[n - 1] == "by")))
}

/// One-based physical line and Unicode scalar column; None denotes a synthetic join.
pub type SourceOrigin = Option<(u32, u32)>;

trait LineOrigins {
    fn new_line(line: u32, raw: &str) -> Self;
    fn join(&mut self, previous: &str, line: u32, raw: &str);
}

impl LineOrigins for () {
    fn new_line(_: u32, _: &str) -> Self {}
    fn join(&mut self, _: &str, _: u32, _: &str) {}
}

impl LineOrigins for Vec<SourceOrigin> {
    fn new_line(line: u32, raw: &str) -> Self {
        raw.chars().enumerate().map(|(i, _)| Some((line, i as u32 + 1))).collect()
    }

    fn join(&mut self, previous: &str, line: u32, raw: &str) {
        self.truncate(previous.chars().count());
        self.push(None);
        let left = raw.chars().take_while(|c| c.is_whitespace()).count() as u32;
        self.extend(raw.trim().chars().enumerate().map(|(i, _)| Some((line, left + i as u32 + 1))));
    }
}

fn logical_lines<M: LineOrigins>(src: &str) -> Vec<(u32, String, M)> {
    let mut out: Vec<(u32, String, M)> = Vec::new();
    for (k, raw) in normalize_quotes(src).split('\n').enumerate() {
        if raw.trim().is_empty() || is_comment(raw) {
            continue;
        }
        let line = k as u32 + 1;
        let start = raw.trim().to_lowercase();
        if let Some(last) = out.last_mut() {
            if continues(&last.1) || start.starts_with("and then ") || start.starts_with("followed by ") {
                let previous = last.1.trim_end();
                last.2.join(previous, line, raw);
                last.1 = format!("{} {}", previous, raw.trim());
                continue;
            }
        }
        out.push((line, raw.to_string(), M::new_line(line, raw)));
    }
    out
}

pub fn split_sentences(src: &str, file: &str) -> Res<Vec<Sentence>> {
    split_sentences_impl(src, file, |sentence, _: &(), _, _| sentence)
}

/// Pair each sentence with the origin of every normalized character.
#[allow(dead_code)] // Span-aware parser consumers are not wired yet.
pub fn split_sentences_with_origins(src: &str, file: &str) -> Res<Vec<(Sentence, Vec<SourceOrigin>)>> {
    split_sentences_impl(src, file, |sentence, mapping: &Vec<SourceOrigin>, begin, buf| {
        let left = begin + buf.chars().take_while(|c| c.is_whitespace()).count();
        let right = left + sentence.text.chars().count();
        (sentence, mapping[left..right].to_vec())
    })
}

pub(crate) fn split_authored_sentences(src: &str, file: &str, last_line: u32) -> Res<Vec<Sentence>> {
    split_sentences_impl(src, file, |mut sentence, mapping: &Vec<SourceOrigin>, begin, buf| {
        if sentence.line <= last_line {
            let left = begin + buf.chars().take_while(|c| c.is_whitespace()).count();
            let range = &mapping[left..left + sentence.text.chars().count()];
            if range.iter().flatten().all(|&(line, _)| line <= last_line) {
                sentence.origins = Some(std::rc::Rc::from(range));
            }
        }
        sentence
    })
}

fn split_sentences_impl<M: LineOrigins, T>(
    src: &str, file: &str, project: impl Fn(Sentence, &M, usize, &str) -> T,
) -> Res<Vec<T>> {
    let mut out = Vec::new();
    for (lineno, raw, mapping) in logical_lines::<M>(src) {
        let raw: Vec<char> = raw.chars().collect();
        let mut buf = String::new();
        let mut quote: Option<char> = None;
        let mut i = 0;
        let mut begin = 0;
        let push = |out: &mut Vec<_>, buf: &str, colon: bool, begin: usize| {
            let text = buf.trim();
            if !text.is_empty() {
                let sentence = Sentence { text: text.to_string(), line: lineno, file: file.to_string(), header_colon: colon, origins: None };
                out.push(project(sentence, &mapping, begin, buf));
            }
        };
        while i < raw.len() {
            let ch = raw[i];
            if let Some(q) = quote {
                buf.push(ch);
                if ch == '\\' && i + 1 < raw.len() {
                    buf.push(raw[i + 1]);
                    i += 2;
                    continue;
                }
                if ch == q && !(q == '\'' && is_apostrophe(&raw, i)) {
                    quote = None;
                }
            } else if ch == '"' || (ch == '\'' && !(i > 0 && raw[i - 1].is_alphanumeric())) {
                quote = Some(ch);
                buf.push(ch);
            } else if ch == '.' && !(i > 0 && i + 1 < raw.len() && raw[i - 1].is_ascii_digit() && raw[i + 1].is_ascii_digit()) {
                push(&mut out, &buf, false, begin);
                buf.clear();
                begin = i + 1;
            } else if ch == ':' && !(i > 0 && i + 1 < raw.len() && raw[i - 1].is_ascii_digit() && raw[i + 1].is_ascii_digit()) {
                let rest: String = raw[i + 1..].iter().collect();
                let rest = rest.trim().trim_matches('.').trim().to_string();
                push(&mut out, &buf, !rest.is_empty(), begin);
                buf.clear();
                begin = i + 1;
            } else {
                buf.push(ch);
            }
            i += 1;
        }
        if quote.is_some() {
            return Err(EngError::new("A quote is opened but never closed.", lineno, file));
        }
        push(&mut out, &buf, false, begin);
    }
    Ok(out)
}

fn escape(c: char) -> char {
    match c {
        'n' => '\n',
        't' => '\t',
        c => c,
    }
}

pub fn tokenize(text: &str, line: u32, file: &str) -> Res<Vec<Tok>> {
    tokenize_impl(text, line, file, |token, _, _| token)
}

/// Pair each raw token with zero-based scalar offsets [start, end).
#[allow(dead_code)] // Canonical provenance is not wired yet.
pub fn tokenize_with_offsets(text: &str, line: u32, file: &str) -> Res<Vec<(Tok, std::ops::Range<usize>)>> {
    tokenize_impl(text, line, file, |token, start, end| (token, start..end))
}

fn tokenize_impl<T>(
    text: &str, line: u32, file: &str, project: impl Fn(Tok, usize, usize) -> T,
) -> Res<Vec<T>> {
    let s: Vec<char> = text.chars().collect();
    let mut toks = Vec::new();
    let mut i = 0;
    let slice = |a: usize, b: usize| -> String { s[a..b].iter().collect() };
    while i < s.len() {
        let ch = s[i];
        if ch.is_whitespace() {
            i += 1;
        } else if ch == '"' || (ch == '\'' && !(i > 0 && s[i - 1].is_alphanumeric())) {
            let mut j = i + 1;
            let mut value = String::new();
            while j < s.len() && !(s[j] == ch && !(ch == '\'' && is_apostrophe(&s, j))) {
                if s[j] == '\\' && j + 1 < s.len() {
                    value.push(escape(s[j + 1]));
                    j += 2;
                    continue;
                }
                value.push(s[j]);
                j += 1;
            }
            let end = (j + 1).min(s.len());
            toks.push(project(Tok::new("STR", &value, &slice(i, end)), i, end));
            i = j + 1;
        } else if ch.is_ascii_digit() {
            let mut j = i;
            while j < s.len() && s[j].is_ascii_digit() {
                j += 1;
            }
            let digit = |k: usize| k < s.len() && s[k].is_ascii_digit();
            if j - i <= 2 && j < s.len() && s[j] == ':' && digit(j + 1) && digit(j + 2) && !digit(j + 3) {
                // 9:30 or 09:30:15, a time of day: text, like a date ("09:30")
                let mut end = j + 3;
                let mut parts: Vec<u32> = vec![slice(i, j).parse().unwrap(), slice(j + 1, j + 3).parse().unwrap()];
                if end < s.len() && s[end] == ':' && digit(end + 1) && digit(end + 2) {
                    parts.push(slice(end + 1, end + 3).parse().unwrap());
                    end += 3;
                }
                let raw = slice(i, end);
                if parts[0] > 23 || parts[1..].iter().any(|&p| p > 59) {
                    return Err(EngError::new(
                        &format!("There is no time {}: hours go from 0 to 23, minutes and seconds from 0 to 59.", raw),
                        line,
                        file,
                    ));
                }
                let value: Vec<String> = parts.iter().map(|p| format!("{:02}", p)).collect();
                toks.push(project(Tok::new("STR", &value.join(":"), &raw), i, end));
                i = end;
                continue;
            }
            if j + 1 < s.len() && s[j] == '.' && s[j + 1].is_ascii_digit() {
                j += 1;
                while j < s.len() && s[j].is_ascii_digit() {
                    j += 1;
                }
                let t = slice(i, j);
                let x: f64 = t.parse().unwrap();
                toks.push(project(Tok { kind: "DEC".into(), value: float_repr(x), num: 0, dec: x, text: t, sym: false, pos: 0 }, i, j));
            } else {
                let t = slice(i, j);
                let n: i64 = t.parse().unwrap_or(i64::MAX);
                toks.push(project(Tok::int(n, &t), i, j));
            }
            i = j;
        } else if ch.is_alphabetic() || ch == '_' {
            let mut j = i;
            while j < s.len()
                && (s[j].is_alphanumeric() || s[j] == '_' || ((s[j] == '\'' || s[j] == '-') && j + 1 < s.len() && s[j + 1].is_alphabetic()))
            {
                j += 1;
            }
            let t = slice(i, j);
            toks.push(project(Tok::word(&t.to_lowercase(), &t), i, j));
            i = j;
        } else if i + 1 < s.len() && [">=", "<=", "!="].contains(&slice(i, i + 2).as_str()) {
            let t = slice(i, i + 2);
            toks.push(project(Tok::new("SYM", &t, &t), i, i + 2));
            i += 2;
        } else if "+-*×/<>=%^".contains(ch) {
            toks.push(project(Tok::new("SYM", &ch.to_string(), &ch.to_string()), i, i + 1));
            i += 1;
        } else if ch == ',' {
            toks.push(project(Tok::new("COMMA", ",", ","), i, i + 1));
            i += 1;
        } else if ch == '(' || ch == ')' {
            toks.push(project(Tok::new(if ch == '(' { "LP" } else { "RP" }, &ch.to_string(), &ch.to_string()), i, i + 1));
            i += 1;
        } else {
            return Err(EngError::new(
                format!("I don't understand the symbol \"{}\". Put it inside quotes if it is part of a text.", ch),
                line,
                file,
            ));
        }
    }
    Ok(toks)
}

type AuthoredToken = (Tok, std::ops::Range<usize>);

// Plain Tok is the zero-overhead specialization. The authored form carries
// a range through the same transforms without altering canonical token indices.
trait TokenForm: Clone {
    fn token(&self) -> &Tok;
    fn token_mut(&mut self) -> &mut Tok;
    fn cover(token: Tok, first: &Self, last: &Self) -> Self;
}

impl TokenForm for Tok {
    fn token(&self) -> &Tok { self }
    fn token_mut(&mut self) -> &mut Tok { self }
    fn cover(token: Tok, _: &Self, _: &Self) -> Self { token }
}

impl TokenForm for AuthoredToken {
    fn token(&self) -> &Tok { &self.0 }
    fn token_mut(&mut self) -> &mut Tok { &mut self.0 }
    fn cover(token: Tok, first: &Self, last: &Self) -> Self {
        (token, first.1.start..last.1.end)
    }
}

/// Contractions, number words, possessives, articles and filler. Pure and deterministic.
pub fn normalize(toks: &[Tok], lx: &Lexicon) -> Vec<Tok> {
    normalize_impl(toks, lx)
}

fn normalize_impl<T: TokenForm>(toks: &[T], lx: &Lexicon) -> Vec<T> {
    let mut out: Vec<T> = Vec::new();
    for t in toks {
        if t.token().kind == "WORD" {
            if let Some(c) = lx.contractions.get(&t.token().value) {
                for w in c.split_whitespace() {
                    out.push(T::cover(Tok::word(w, w), t, t));
                }
                continue;
            }
        }
        out.push(t.clone());
    }
    let toks = out;

    // number words: "twenty-one" -> 21, "twice" -> 2 times
    let mut out: Vec<T> = Vec::new();
    let mut i = 0;
    while i < toks.len() {
        let t = &toks[i];
        if t.token().kind == "WORD" {
            if let Some(&n) = lx.repeat_words.get(&t.token().value) {
                out.push(T::cover(Tok::int(n, &t.token().text), t, t));
                out.push(T::cover(Tok::word("times", "times"), t, t));
                i += 1;
                continue;
            }
        }
        let mut parts: Vec<String> = Vec::new();
        let mut j = i;
        while j < toks.len() && toks[j].token().kind == "WORD" {
            let pieces: Vec<&str> = toks[j].token().value.split('-').collect();
            if pieces == ["one"]
                && ((j + 1 < toks.len() && toks[j + 1].token().value == "of")
                    || (j > 0 && ["next", "this", "that", "each", "any"].contains(&toks[j - 1].token().value.as_str())))
            {
                break;
            }
            if pieces.iter().all(|p| lx.numbers.contains_key(*p)) {
                parts.extend(pieces.iter().map(|p| p.to_string()));
                j += 1;
            } else if toks[j].token().value == "and"
                && !parts.is_empty()
                && j + 1 < toks.len()
                && lx.numbers.contains_key(&toks[j + 1].token().value)
                && (parts.last().unwrap() == "hundred" || parts.last().unwrap() == "thousand")
            {
                j += 1;
            } else {
                break;
            }
        }
        if !parts.is_empty() {
            let (mut total, mut cur) = (0i64, 0i64);
            for p in &parts {
                let n = lx.numbers[p];
                if n == 100 {
                    cur = (if cur != 0 { cur } else { 1 }) * 100;
                } else if n == 1000 {
                    total += (if cur != 0 { cur } else { 1 }) * 1000;
                    cur = 0;
                } else {
                    cur += n;
                }
            }
            let text: Vec<&str> = toks[i..j].iter().map(|x| x.token().text.as_str()).collect();
            out.push(T::cover(Tok::int(total + cur, &text.join(" ")), t, &toks[j - 1]));
            i = j;
        } else {
            out.push(t.clone());
            i += 1;
        }
    }
    let toks = out;

    // possessives: "the user's score" -> one name, user.score
    let mut out: Vec<T> = Vec::new();
    let mut i = 0;
    while i < toks.len() {
        let t = &toks[i];
        if t.token().kind == "WORD" && t.token().value.ends_with("'s") && i + 1 < toks.len() && toks[i + 1].token().kind == "WORD" {
            let base = &t.token().value[..t.token().value.len() - 2];
            let fld = &toks[i + 1];
            out.push(T::cover(Tok::word(&format!("{}.{}", base, fld.token().value), &format!("{} {}", t.token().text, fld.token().text)), t, fld));
            i += 2;
        } else {
            out.push(t.clone());
            i += 1;
        }
    }
    let toks: Vec<T> = out
        .into_iter()
        .filter(|t| !(t.token().kind == "WORD" && (lx.articles.contains(&t.token().value) || lx.filler.contains(&t.token().value))))
        .collect();

    // label words: "print the word 'Hello'", "say the number 5"
    let mut out = Vec::new();
    for (i, t) in toks.iter().enumerate() {
        let nxt = toks.get(i + 1);
        let prev = if i > 0 { toks.get(i - 1) } else { None };
        if t.token().kind == "WORD" && lx.label_words.contains(&t.token().value) && !lx.protected.contains(&t.token().value) {
            if let Some(nxt) = nxt {
                let literal = ["STR", "NUM", "DEC"].contains(&nxt.token().kind.as_str());
                let after_print = prev.is_some_and(|p| p.token().kind == "WORD" && lx.print_forms.contains(&p.token().value))
                    && nxt.token().kind == "WORD"
                    && !lx.phrase_starts.contains(&(t.token().value.clone(), nxt.token().value.clone()));
                if literal || after_print {
                    continue;
                }
            }
        }
        out.push(t.clone());
    }
    out
}

pub const USER: &str = "their."; // prefix of per-user variables: "their score" -> their.score

/// Map surface words and symbols to canonical keywords, longest phrase first.
pub fn apply_lexicon(toks: &[Tok], lx: &Lexicon) -> Vec<Tok> {
    apply_lexicon_impl(toks, lx)
}

fn apply_lexicon_impl<T: TokenForm>(toks: &[T], lx: &Lexicon) -> Vec<T> {
    let mut out: Vec<T> = Vec::new();
    let mut i = 0;
    while i < toks.len() {
        let t = &toks[i];
        if t.token().kind == "SYM" {
            let mut k = Tok::new(&lx.symbols[&t.token().value], &t.token().value, &t.token().text);
            k.sym = true;
            out.push(T::cover(k, t, t));
            i += 1;
            continue;
        }
        if t.token().kind == "WORD" {
            let mut matched = false;
            let mut n = lx.max_phrase.min(toks.len() - i);
            while n > 0 {
                let window = &toks[i..i + n];
                if window.iter().all(|w| w.token().kind == "WORD") {
                    let key: Vec<String> = window.iter().map(|w| w.token().value.clone()).collect();
                    if let Some(kw) = lx.phrases.get(&key) {
                        // "x is the number of items in y": "is number" is the test only when no "of" follows
                        let of_next = i + n < toks.len() && toks[i + n].token().kind == "WORD" && toks[i + n].token().value == "of";
                        if !(n == 2 && lx.protected.contains(&key[0]) && key[1] == "of") && !((kw == "ISNUMBER" || kw == "ISNOTNUMBER") && of_next) {
                            let text: Vec<&str> = window.iter().map(|w| w.token().text.as_str()).collect();
                            out.push(T::cover(Tok::new(kw, &key.join(" "), &text.join(" ")), &window[0], &window[n - 1]));
                            i += n;
                            matched = true;
                            break;
                        }
                    }
                }
                n -= 1;
            }
            if matched {
                continue;
            }
        }
        out.push(t.clone());
        i += 1;
    }
    // "their score": a variable that each Telegram user has separately
    let mut merged = Vec::new();
    let mut i = 0;
    while i < out.len() {
        let t = &out[i];
        if t.token().kind == "WORD" && t.token().value == "their" && i + 1 < out.len() && out[i + 1].token().kind == "WORD" {
            let other = &out[i + 1];
            merged.push(T::cover(Tok::word(&format!("{}{}", USER, other.token().value), &format!("{} {}", t.token().text, other.token().text)), t, other));
            i += 2;
        } else {
            merged.push(t.clone());
            i += 1;
        }
    }
    for (k, t) in merged.iter_mut().enumerate() {
        t.token_mut().pos = k;
    }
    merged
}

pub fn canonical(text: &str, line: u32, file: &str, lx: &Lexicon) -> Res<Vec<Tok>> {
    Ok(apply_lexicon(&normalize(&tokenize(text, line, file)?, lx), lx))
}

/// Canonical tokens paired with zero-based source scalar ranges [start, end).
#[allow(dead_code)] // Parser provenance is not wired yet.
pub fn canonical_with_offsets(text: &str, line: u32, file: &str, lx: &Lexicon) -> Res<Vec<AuthoredToken>> {
    Ok(apply_lexicon_impl(&normalize_impl(&tokenize_with_offsets(text, line, file)?, lx), lx))
}

/// Canonicalize the raw comma suffix while retaining whole-sentence offsets.
pub(crate) fn canonical_inline_body_with_offsets(
    text: &str, line: u32, file: &str, lx: &Lexicon,
) -> Res<Vec<AuthoredToken>> {
    let raw = tokenize_with_offsets(text, line, file)?;
    let suffix = raw.iter().position(|(tok, _)| tok.kind == "COMMA")
        .map_or(&raw[raw.len()..], |cut| &raw[cut + 1..]);
    Ok(apply_lexicon_impl(&normalize_impl(suffix, lx), lx))
}

pub fn show(toks: &[Tok]) -> String {
    toks.iter().map(|t| if t.text.is_empty() { t.value.clone() } else { t.text.clone() }).collect::<Vec<_>>().join(" ")
}

#[cfg(test)]
mod source_origin_tests {
    use super::*;

    #[test]
    fn physical_origins_after_normalization_and_join() {
        let src = "  say “Қ.:!” and   \n # omitted\n\t  then “ә”. say 2.\n";
        let mapped = split_sentences_with_origins(src, "demo.eng").unwrap();
        let original = split_sentences(src, "demo.eng").unwrap();
        for ((sentence, _), plain) in mapped.iter().zip(&original) {
            assert_eq!((&sentence.text, sentence.line, &sentence.file, sentence.header_colon),
                       (&plain.text, plain.line, &plain.file, plain.header_colon));
        }
        assert_eq!(mapped.len(), 2);
        assert_eq!(mapped[0].0.text, r#"say "Қ.:!" and then "ә""#);
        let first: Vec<_> = (3..17).map(|col| Some((1, col))).chain([None])
            .chain((4..12).map(|col| Some((3, col)))).collect();
        assert_eq!(mapped[0].1, first);
        assert_eq!(mapped[1].0.text, "say 2");
        assert_eq!(mapped[1].1, (14..19).map(|col| Some((3, col))).collect::<Vec<_>>());
    }

    #[test]
    fn two_same_line_statements_and_escaped_quote() {
        let src = r#"say "a\".b". say "ж"."#;
        let mapped = split_sentences_with_origins(src, "").unwrap();
        assert_eq!(mapped.len(), 2);
        assert_eq!(mapped[0].1, (1..12).map(|col| Some((1, col))).collect::<Vec<_>>());
        assert_eq!(mapped[1].1, (14..21).map(|col| Some((1, col))).collect::<Vec<_>>());
    }
}

#[cfg(test)]
mod raw_token_offset_tests {
    use super::*;

    #[test]
    fn unicode_escapes_and_multiple_clauses() {
        let text = r#"say "Қ\n😀", then say 09:30:15 >= 2.5"#;
        let plain = tokenize(text, 1, "").unwrap();
        let mapped = tokenize_with_offsets(text, 1, "").unwrap();
        let expected = [0..3, 4..10, 10..11, 12..16, 17..20, 21..29, 30..32, 33..36];
        assert_eq!(mapped.len(), expected.len());
        assert_eq!(mapped.len(), plain.len());
        let chars = text.chars().collect::<Vec<_>>();
        for (((token, range), expected), original) in mapped.iter().zip(expected).zip(plain) {
            assert_eq!(*range, expected);
            assert_eq!(token.text, chars[range.clone()].iter().collect::<String>());
            assert_eq!((&token.kind, &token.value, token.num, token.dec, token.sym, token.pos),
                       (&original.kind, &original.value, original.num, original.dec, original.sym, original.pos));
            assert_eq!(token.pos, 0);
        }
        assert_eq!(mapped[1].0.value, "Қ\n😀");
        assert_eq!(mapped[1].0.text, r#""Қ\n😀""#);
    }
}

#[cfg(test)]
mod canonical_offset_tests {
    use super::*;

    fn check(text: &str, expected: &[(&str, &str, std::ops::Range<usize>)]) {
        let lx = Lexicon::load();
        let legacy = canonical(text, 1, "sample.eng", &lx).unwrap();
        let mapped = canonical_with_offsets(text, 1, "sample.eng", &lx).unwrap();
        assert_eq!(mapped.len(), expected.len());
        assert_eq!(mapped.len(), legacy.len());
        for (((token, span), (kind, value, range)), reference) in mapped.iter().zip(expected).zip(legacy) {
            assert_eq!((token.kind.as_str(), token.value.as_str(), span), (*kind, *value, range));
            assert_eq!((&token.kind, &token.value, token.num, token.dec, &token.text, token.sym, token.pos),
                       (&reference.kind, &reference.value, reference.num, reference.dec, &reference.text,
                        reference.sym, reference.pos));
        }
    }

    #[test]
    fn joined_synonyms_possessives_numbers_and_gaps() {
        let mapped = split_sentences_with_origins("  tell the user’s score and  \n    then twenty one.", "sample.eng").unwrap();
        let (sentence, origins) = &mapped[0];
        check(&sentence.text, &[
            ("PRINT", "tell", 0..4), ("WORD", "user.score", 9..21),
            ("CONCAT", "and then", 22..30), ("NUM", "21", 31..41),
        ]);
        assert_eq!(origins[22..30], [Some((1, 25)), Some((1, 26)), Some((1, 27)), None,
                                     Some((2, 5)), Some((2, 6)), Some((2, 7)), Some((2, 8))]);
        check("print the number 5", &[("PRINT", "print", 0..5), ("NUM", "5", 17..18)]);
    }

    #[test]
    fn expansions_merges_and_symbols() {
        check("do this twice", &[("REPEAT", "do this", 0..7), ("NUM", "2", 8..13), ("TIMES", "times", 8..13)]);
        check("if their score isn't greater than one hundred and five", &[
            ("IF", "if", 0..2), ("WORD", "their.score", 3..14), ("NE", "is not", 15..20),
            ("WORD", "greater", 21..28), ("WORD", "than", 29..33), ("NUM", "105", 34..54),
        ]);
        check("if 3 >= 2", &[("IF", "if", 0..2), ("NUM", "3", 3..4), ("GE", ">=", 5..7), ("NUM", "2", 8..9)]);
    }
}
