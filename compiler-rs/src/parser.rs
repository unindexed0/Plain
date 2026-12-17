//! Sentences -> Core IR. Mirrors plainc/parser.py.
//!
//! Every parse function returns all successful parses (list-of-successes, memoized per sentence),
//! the same answer an Earley parser gives over the ambiguous grammar: if a sentence has two different
//! readings, both come back, and the compiler refuses to guess.

use std::cell::{Cell, RefCell};
use std::collections::{HashMap, HashSet};
use std::rc::Rc;

use indexmap::IndexMap;

use crate::core::*;
use crate::modules::{directive, Directive, Modules};
use crate::pattern::pattern_problem;
use crate::pyfmt::{close_match, float_repr};
use crate::syntax::*;

fn binop(kind: &str) -> Option<(&'static str, u8)> {
    Some(match kind {
        "PLUS" => ("+", 1),
        "MINUS" => ("-", 1),
        "MUL" | "TIMES" => ("*", 2),
        "DIV" => ("/", 2),
        "MOD" => ("%", 2),
        "POW" => ("^", 3),
        _ => return None,
    })
}

fn cmpop(kind: &str) -> Option<&'static str> {
    Some(match kind {
        "GT" => ">",
        "LT" => "<",
        "GE" => ">=",
        "LE" => "<=",
        "NE" => "!=",
        "IS" => "==",
        "CONTAINS" => "contains",
        "STARTS" => "starts",
        "PWMATCH" => "password",
        "PATMATCH" => "pattern",
        "PATFIND" => "pattern_in",
        _ => return None,
    })
}
const CMPOPS: [&str; 11] = ["GT", "LT", "GE", "LE", "NE", "IS", "CONTAINS", "STARTS", "PWMATCH", "PATMATCH", "PATFIND"];

fn prefix_builtin(kind: &str) -> Option<Option<&'static str>> {
    Some(Some(match kind {
        "LENGTH" => "length",
        "SUM" => "sum",
        "AVERAGE" => "average",
        "LARGEST" => "largest",
        "SMALLEST" => "smallest",
        "SQRT" => "sqrt",
        "ABS" => "abs",
        "WORDSOF" => "words",
        "LINESOF" => "lines",
        "LETTERSOF" => "letters",
        "CONTENTS" => return Some(None),
        "SIN" => "sin",
        "COS" => "cos",
        "TAN" => "tan",
        "LOG" => "log",
        "CODE_OF" => "code",
        "CHAR_OF_CODE" => "char",
        "ENV" => "env",
        "FORM_VALUE" => "form_value",
        _ => return None,
    }))
}

fn nullary_builtin(kind: &str) -> Option<&'static str> {
    Some(match kind {
        "CURRENT_MOMENT" => "moment_now",
        "CURRENT_TIME" => "now",
        "TIMESTAMP" => "timestamp",
        "MILLIS" => "millis",
        "EXIT_CODE" => "exit_code",
        "REQUEST_PATH" => "request_path",
        "REQUEST_BODY" => "request_body",
        _ => return None,
    })
}

fn postfix_builtin(kind: &str) -> Option<&'static str> {
    Some(match kind {
        "SQUARED" => "squared",
        "ROUNDED" => "round",
        "ROUNDUP" => "round_up",
        "ROUNDDOWN" => "round_down",
        "UPPER" => "upper",
        "LOWER" => "lower",
        "TRIMMED" => "trim",
        "ASNUMBER" => "to_int",
        "ASDECIMAL" => "to_float",
        "ASTEXT" => "to_text",
        "EXACTLY" => "to_exact",
        "HASHED_PW" => "password_hash",
        "THOUSANDS" => "thousands",
        "ASBYTES" => "bytes",
        "ASPERCENT" => "percent",
        "COMPACT" => "compact",
        _ => return None,
    })
}

fn spec_word(w: &str) -> Option<Spec> {
    Some(match w {
        "number" | "numbers" => Spec::Int,
        "decimal" | "decimals" => Spec::Float,
        "text" | "texts" | "word" | "words" => Spec::Text,
        _ => return None,
    })
}

pub const MOMENT_FIELDS: [&str; 7] = ["year", "month", "day", "hour", "minute", "second", "weekday"];
const INDEX_WORDS: [&str; 3] = ["item", "letter", "character"];
const SLICE_WORDS: [&str; 3] = ["items", "letters", "characters"];
const VALUE_MARKERS: [&str; 4] = ["find", "calculate", "compute", "get"];
const PARAM_INTRO: [&str; 3] = ["a", "an", "some"];
const PARAM_SELF: [&str; 2] = ["someone", "somebody"];
const PLACEHOLDER: &str = "zzparam";
/// Words of the language that may also be names: commands that start a sentence. Once "set output to 5"
/// makes "output" a name, "output" is read both ways, and a sentence that fits both is an error.
const NAMEABLE: [&str; 23] = [
    "PRINT", "REPEAT", "ADD", "INC", "SUB", "DEC", "DOUBLE", "HALVE", "KEEP", "REPLY", "EXIT", "RETURN", "REMOVE", "SORT",
    "REVERSE", "ASK", "READ", "FETCH", "SEND", "WAIT", "RUN", "ANYTHING", "USE",
];

fn nameable(tok: Option<&Tok>) -> bool {
    tok.is_some_and(|t| {
        NAMEABLE.contains(&t.kind.as_str()) && t.value.chars().next().is_some_and(|c| c.is_alphabetic()) && !t.value.contains(' ')
    })
}

fn sl(toks: &[Tok], a: usize, b: usize) -> &[Tok] {
    let b = b.min(toks.len());
    if a >= b {
        &toks[0..0]
    } else {
        &toks[a..b]
    }
}

fn from(toks: &[Tok], a: usize) -> &[Tok] {
    sl(toks, a, toks.len())
}

fn unique<T>(items: Vec<T>, key: impl Fn(&T) -> String) -> Vec<T> {
    let mut seen = HashSet::new();
    items.into_iter().filter(|it| seen.insert(key(it))).collect()
}

fn ustr(items: Vec<E>) -> Vec<E> {
    unique(items, |e| e.to_string())
}

/// Indexes of tokens of the given kinds that are not inside brackets.
pub fn top_positions(toks: &[Tok], kinds: &[&str]) -> Vec<usize> {
    let mut out = Vec::new();
    let mut depth = 0i32;
    for (i, t) in toks.iter().enumerate() {
        if t.kind == "LP" {
            depth += 1;
        } else if t.kind == "RP" {
            depth -= 1;
        } else if depth == 0 && kinds.contains(&t.kind.as_str()) {
            out.push(i);
        }
    }
    out
}

/// Parts between the given separators outside brackets. Splitting at commas and "and", a comma right before "and"
/// is one separator with it: "A, B, and C" is three parts, as "A, B and C" is.
pub fn split_top<'t>(toks: &'t [Tok], kinds: &[&str]) -> Vec<&'t [Tok]> {
    let mut parts = Vec::new();
    let mut start = 0;
    let both = kinds.contains(&"COMMA") && kinds.contains(&"AND");
    for k in top_positions(toks, kinds) {
        if k < start {
            continue; // the "and" of ", and"
        }
        parts.push(&toks[start..k]);
        start = if both && toks[k].kind == "COMMA" && toks.get(k + 1).is_some_and(|t| t.kind == "AND") { k + 2 } else { k + 1 };
    }
    parts.push(&toks[start..]);
    parts
}

/// 09:30 or 09:30:15 (the lexer writes a time of day this way)
fn is_time_of_day(s: &str) -> bool {
    let b = s.as_bytes();
    let d = |i: usize| b[i].is_ascii_digit();
    (b.len() == 5 || b.len() == 8) && d(0) && d(1) && b[2] == b':' && d(3) && d(4) && (b.len() == 5 || (b[5] == b':' && d(6) && d(7)))
}

fn strip_commas(mut toks: &[Tok]) -> &[Tok] {
    while !toks.is_empty() && toks[0].kind == "COMMA" {
        toks = &toks[1..];
    }
    while !toks.is_empty() && toks[toks.len() - 1].kind == "COMMA" {
        toks = &toks[..toks.len() - 1];
    }
    toks
}

fn is_word(tok: Option<&Tok>, values: &[&str]) -> bool {
    tok.is_some_and(|t| t.is_word(values))
}

fn stmt_key(s: &S) -> String {
    s.dump("").join("\n")
}

fn english_stmt(s: &S) -> String {
    match &s.k {
        St::Assign { target, expr } => format!("set {} to {}", en(target), en(expr)),
        St::AddTo { target, expr, .. } => format!("add {} to {}", en(expr), en(target)),
        St::Print(parts) => format!("say {}", parts.iter().map(|p| en(p)).collect::<Vec<_>>().join(" and then ")),
        St::Repeat { count, body } if body.borrow().len() == 1 => {
            format!("{}, {} times", english_stmt(&body.borrow()[0]), english(count, false))
        }
        St::CallStmt(c) => en(c),
        _ => stmt_key(s),
    }
}

fn ambiguity_text(readings: &[String]) -> String {
    let mut lines = vec![format!("This sentence can mean {} different things:", readings.len())];
    for (i, r) in readings.iter().enumerate() {
        lines.push(format!("  {}) {}", i + 1, r));
    }
    lines.push("Please add brackets or rewrite it so that only one reading is possible.".into());
    lines.join("\n")
}

#[derive(Clone)]
enum Target {
    Var(Tok),
    Key(Tok, E),
    Index(E),
    Field(E),
}

fn describe(t: &Target) -> String {
    match t {
        Target::Var(tok) => tok.text.clone(),
        Target::Index(e) | Target::Field(e) => en(e),
        Target::Key(tok, key) => format!("{} of {}", tok.text, en(key)),
    }
}

fn lit_match(el: &Pat, tok: &Tok) -> bool {
    match el {
        Pat::Lit { kind, value } => {
            if &tok.kind != kind {
                return false;
            }
            if kind == "WORD" || kind == "NUM" {
                &tok.value == value
            } else {
                true
            }
        }
        Pat::Param(_) => false,
    }
}

// ───────────── kinds of things ─────────────

const KIND_INTRO: [&str; 4] = ["a", "an", "every", "each"];

/// a dog is a kind of animal
fn is_kind_of(w: &[String]) -> bool {
    w.len() >= 6 && w[2] == "is" && (w[3] == "a" || w[3] == "an") && w[4] == "kind" && w[5] == "of"
}

pub fn is_kind_decl(text: &str) -> bool {
    let mut words: Vec<String> = text.split_whitespace().map(|w| w.to_lowercase()).collect();
    if !words.is_empty() && (words[0] == "every" || words[0] == "each") {
        words[0] = "a".into();
    }
    words.len() >= 4 && KIND_INTRO.contains(&words[0].as_str()) && (words[2] == "has" || words[2] == "have" || is_kind_of(&words) || is_one_of(&words))
}

/// a shape is either a circle or a square / a shape is one of a circle, a square and a triangle
fn is_one_of(w: &[String]) -> bool {
    w.len() >= 5 && w[2] == "is" && (w[3] == "either" || (w[3] == "one" && w[4] == "of"))
}

pub fn english_choices(names: &[String]) -> String {
    let (last, rest) = names.split_last().unwrap();
    let head: Vec<String> = rest.iter().map(|n| format!("a {}", n)).collect();
    format!("{} or a {}", head.join(", "), last)
}

#[derive(Default)]
pub struct Kinds {
    pub by_name: IndexMap<String, Kind>,
    pub fields: IndexMap<String, Vec<String>>,
    pub fields_first: HashMap<String, Vec<String>>, // first word -> field keys, in the order of fields
    pub by_header: HashMap<(String, u32), Kind>,
}

impl Kinds {
    pub fn add(&mut self, kind: KindInfo) {
        kind.id.set(self.by_name.len());
        let kind = Rc::new(kind);
        self.by_name.insert(kind.name.clone(), kind.clone());
        self.by_header.insert((kind.file.clone(), kind.line), kind.clone());
        for key in &kind.fields {
            if !self.fields.contains_key(key) {
                self.fields_first.entry(key.split('_').next().unwrap().to_string()).or_default().push(key.clone());
            }
            self.fields.insert(key.clone(), key.split('_').map(String::from).collect());
        }
    }

    /// A field's name as the program writes it.
    pub fn display_of(&self, key: &str) -> String {
        for kind in self.by_name.values() {
            if let Some(d) = kind.field_display.get(key) {
                return d.clone();
            }
        }
        key.to_string()
    }

    pub fn depth(&self, kind: &KindInfo) -> usize {
        let mut n = 0;
        let mut k = kind.parent.clone();
        while !k.is_empty() {
            n += 1;
            k = self.by_name[&k].parent.clone();
        }
        n
    }

    /// kind is the kind "of", or a kind of it (a dog is an animal).
    pub fn is_sub(&self, kind: &str, of: &str) -> bool {
        let mut k = kind.to_string();
        while !k.is_empty() {
            if k == of {
                return true;
            }
            k = self.by_name.get(&k).map(|x| x.parent.clone()).unwrap_or_default();
        }
        false
    }

    /// The closest kind that all of these are kinds of.
    pub fn common(&self, kinds: &[Kind]) -> Option<Kind> {
        let mut first = Some(kinds[0].clone());
        while let Some(f) = first {
            if kinds.iter().all(|k| self.is_sub(&k.name, &f.name)) {
                return Some(f);
            }
            first = if f.parent.is_empty() { None } else { self.by_name.get(&f.parent).cloned() };
        }
        None
    }

    /// Field names (longest first) whose words start at toks[i].
    pub fn match_field(&self, toks: &[Tok], i: usize) -> Vec<(String, usize)> {
        let mut out = Vec::new();
        let Some(first) = toks.get(i).filter(|t| t.kind == "WORD") else { return out };
        for key in self.fields_first.get(&first.value).map(|v| v.as_slice()).unwrap_or(&[]) {
            let words = &self.fields[key];
            let n = words.len();
            if (0..n).all(|k| i + k < toks.len() && toks[i + k].is_word(&[words[k].as_str()])) {
                out.push((key.clone(), i + n));
            }
        }
        out.sort_by_key(|c| std::cmp::Reverse(c.1));
        out
    }
}

type FieldList = (Vec<String>, IndexMap<String, String>, Vec<(String, Vec<Tok>)>);

/// title, author and year / a temperature (decimal) / some tags (a list of texts)
fn field_list(rest: &[Tok], name: &str, fail: &dyn Fn(String) -> EngError) -> Res<FieldList> {
    let mut fields: Vec<String> = Vec::new();
    let mut display = IndexMap::new();
    let mut specs = Vec::new();
    let all = split_top(rest, &["COMMA", "AND"]);
    let n = all.len();
    let parts: Vec<&[Tok]> =
        all.into_iter().enumerate().filter(|(k, p)| !p.is_empty() || !(*k > 0 && !rest.is_empty() && *k < n - 1)).map(|(_, p)| p).collect();
    for part in parts {
        let mut part = part;
        let mut spec = None;
        if !part.is_empty() && part[part.len() - 1].kind == "RP" && part.iter().any(|t| t.kind == "LP") {
            let lp = part.iter().rposition(|t| t.kind == "LP").unwrap();
            spec = Some(part[lp + 1..part.len() - 1].to_vec());
            part = &part[..lp];
        }
        if part.len() > 1 && part[0].is_word(&["some"]) {
            part = &part[1..];
        }
        if part.is_empty() || part.iter().any(|t| t.kind != "WORD") {
            return Err(fail(format!(
                "\"{}\" can't be the name of a field: use plain words that are not part of the language.",
                show(part)
            )));
        }
        let key = part.iter().map(|t| t.value.clone()).collect::<Vec<_>>().join("_");
        if fields.contains(&key) {
            return Err(fail(format!("A {} already has a {}.", name, part.iter().map(|t| t.text.clone()).collect::<Vec<_>>().join(" "))));
        }
        fields.push(key.clone());
        display.insert(key.clone(), part.iter().map(|t| t.text.clone()).collect::<Vec<_>>().join(" "));
        if let Some(s) = spec {
            specs.push((key, s));
        }
    }
    Ok((fields, display, specs))
}

/// a book has a title... / a dog is a kind of animal [that has a breed]. Returns a new kind, or None when the
/// sentence gives the fields of a kind already named with "is a kind of".
fn parse_kind_decl(sentence: &Sentence, lx: &Lexicon, kinds: &mut [KindInfo]) -> Res<Option<KindInfo>> {
    let fail = |msg: String| EngError::new(msg, sentence.line, &sentence.file);
    let mut toks = canonical(&sentence.text, sentence.line, &sentence.file, lx)?;
    if !toks.is_empty() && toks[0].is_word(&["every", "each"]) {
        toks.remove(0);
    }
    if toks.len() >= 3 && toks[0].kind == "WORD" && toks[1].kind == "IS" && (toks[2].is_word(&["either"]) || toks[2].kind == "ONEOF") {
        let shape = || fail("Write it like: a shape is either a circle or a square.".into());
        let (mut members, mut expect_name) = (Vec::<String>::new(), true);
        for t in &toks[3..] {
            if expect_name && t.kind == "WORD" {
                members.push(t.value.clone());
                expect_name = false;
            } else if !expect_name && (t.kind == "COMMA" || t.kind == "AND" || t.kind == "OR") {
                expect_name = true;
            } else {
                return Err(shape());
            }
        }
        if expect_name || members.len() < 2 {
            return Err(shape());
        }
        let name = toks[0].value.clone();
        if members.contains(&name) {
            return Err(fail(format!("A {} can't be one of its own choices.", name)));
        }
        if members.iter().collect::<HashSet<_>>().len() < members.len() {
            return Err(fail(format!("A {} names the same kind twice.", name)));
        }
        if kinds.iter().any(|k| k.name == name) {
            return Err(fail(format!("\"{}\" is already described above.", name)));
        }
        return Ok(Some(KindInfo {
            name,
            display: toks[0].text.clone(),
            own: vec![],
            fields: vec![],
            field_display: IndexMap::new(),
            id: Cell::new(0),
            line: sentence.line,
            file: sentence.file.clone(),
            required_fields: RefCell::new(vec![]), raw_specs: vec![],
            field_specs: RefCell::new(IndexMap::new()),
            parent: String::new(),
            members,
        }));
    }
    let mut parent = String::new();
    let field_toks: Vec<Tok>;
    if toks.len() >= 4 && toks[0].kind == "WORD" && toks[1].kind == "IS" && toks[2].is_word(&["kind"]) && toks[3].is_word(&["of"]) {
        if toks.len() < 5 || toks[4].kind != "WORD" {
            return Err(fail("Write it like: a dog is a kind of animal.".into()));
        }
        parent = toks[4].value.clone();
        let mut rest = &toks[5..];
        if parent == toks[0].value {
            return Err(fail(format!("A {} can't be a kind of itself.", parent)));
        }
        if !rest.is_empty() && rest[0].is_word(&["that", "which"]) && rest.len() > 1 && rest[1].is_word(&["has", "have"]) {
            rest = &rest[2..];
        } else if !rest.is_empty() && rest[0].kind == "AND" && rest.len() > 1 && rest[1].is_word(&["has", "have"]) {
            rest = &rest[2..];
        } else if !rest.is_empty() && rest[0].is_word(&["with"]) {
            rest = &rest[1..];
        } else if !rest.is_empty() {
            return Err(fail("Write it like: a dog is a kind of animal that has a breed and an owner.".into()));
        }
        field_toks = rest.to_vec();
    } else if toks.len() >= 3 && toks[0].kind == "WORD" && toks[1].is_word(&["has", "have"]) {
        field_toks = toks[2..].to_vec();
    } else {
        return Err(fail("Write it like: a book has a title, an author and a year.".into()));
    }
    let name = toks[0].value.clone();
    let (fields, display, specs) = if field_toks.is_empty() { (vec![], IndexMap::new(), vec![]) } else { field_list(&field_toks, &name, &fail)? };
    if let Some(old) = kinds.iter_mut().find(|k| k.name == name) {
        if parent.is_empty() && !old.parent.is_empty() && old.own.is_empty() {
            // "a dog has a breed" after "a dog is a kind of animal"
            old.own = fields.clone();
            old.fields = fields;
            old.field_display = display;
            old.raw_specs = specs;
            return Ok(None);
        }
        return Err(fail(format!("\"{}\" is already described above.", name)));
    }
    Ok(Some(KindInfo {
        name,
        display: toks[0].text.clone(),
        own: fields.clone(),
        fields,
        field_display: display,
        id: Cell::new(0),
        line: sentence.line,
        file: sentence.file.clone(),
        required_fields: RefCell::new(vec![]), raw_specs: specs,
        field_specs: RefCell::new(IndexMap::new()),
        parent,
        members: vec![],
    }))
}

/// A kind of another kind starts with all of its fields. "a kind of thing" has no parent.
fn resolve_inheritance(kinds: &mut [KindInfo]) -> Res<()> {
    // "a shape is either a circle or a square"
    for u in 0..kinds.len() {
        for m in kinds[u].members.clone() {
            let (uname, line, file) = (kinds[u].name.clone(), kinds[u].line, kinds[u].file.clone());
            let Some(k) = kinds.iter().position(|k| k.name == m) else {
                return Err(EngError::new(format!("I don't know the kind \"{}\". Describe it first, for example: a {} has a name.", m, m), line, &file));
            };
            if !kinds[k].parent.is_empty() && kinds[k].parent != uname {
                return Err(EngError::new(
                    format!("A {} is already a kind of {}, so it can't also be one of the choices of a {}.", m, kinds[k].parent, uname),
                    line,
                    &file,
                ));
            }
            kinds[k].parent = uname;
        }
    }
    for k in kinds.iter() {
        if let Some(u) = kinds.iter().find(|u| u.name == k.parent) {
            if !u.members.is_empty() && !u.members.contains(&k.name) {
                return Err(EngError::new(
                    format!("A {} is either {}, so a {} can't be a kind of it. Add it to the choices instead.", u.name, english_choices(&u.members), k.name),
                    k.line,
                    &k.file,
                ));
            }
        }
    }
    let mut done: HashSet<String> = HashSet::new();
    fn full(i: usize, kinds: &mut [KindInfo], chain: &HashSet<String>, done: &mut HashSet<String>) -> Res<()> {
        if done.contains(&kinds[i].name) {
            return Ok(());
        }
        if kinds[i].parent == "thing" && !kinds.iter().any(|k| k.name == "thing") {
            kinds[i].parent.clear();
        }
        if !kinds[i].parent.is_empty() {
            let (name, parent, line, file) = (kinds[i].name.clone(), kinds[i].parent.clone(), kinds[i].line, kinds[i].file.clone());
            let p = match kinds.iter().position(|k| k.name == parent) {
                Some(p) => p,
                None => {
                    return Err(EngError::new(
                        format!(
                            "I don't know the kind \"{}\". Describe it first, for example: a {} has a name. Or write \"a {} is a kind of thing\".",
                            parent, parent, name
                        ),
                        line,
                        &file,
                    ))
                }
            };
            if chain.contains(&parent) {
                return Err(EngError::new(
                    format!("A {} can't be a kind of {}: {} is already a kind of {}.", name, parent, parent, name),
                    line,
                    &file,
                ));
            }
            let mut next = chain.clone();
            next.insert(name.clone());
            full(p, kinds, &next, done)?;
            let (pf, pd, ps) = (kinds[p].fields.clone(), kinds[p].field_display.clone(), kinds[p].raw_specs.clone());
            for key in &kinds[i].fields {
                if pf.contains(key) {
                    return Err(EngError::new(
                        format!("A {} already has a {}, because every {} has one.", name, kinds[i].field_display[key], parent),
                        line,
                        &file,
                    ));
                }
            }
            let k = &mut kinds[i];
            let mut fields = pf;
            fields.extend(k.fields.drain(..));
            k.fields = fields;
            let mut display = pd;
            for (a, b) in k.field_display.drain(..) {
                display.insert(a, b);
            }
            k.field_display = display;
            let mut specs = ps;
            specs.extend(k.raw_specs.drain(..));
            k.raw_specs = specs;
        }
        done.insert(kinds[i].name.clone());
        Ok(())
    }
    for i in 0..kinds.len() {
        full(i, kinds, &HashSet::new(), &mut done)?;
    }
    Ok(())
}

/// A written type: number, decimal, text, yes/no, a book, a list of books, a table of numbers.
fn spec_of(toks: &[Tok], kinds: &Kinds) -> Option<Spec> {
    let toks: Vec<Tok> = toks.iter().filter(|t| !t.is_word(&["a", "an"])).cloned().collect();
    if toks.is_empty() {
        return None;
    }
    let t = &toks[0];
    if toks.len() == 1 {
        if let Some(code) = t.kind.strip_prefix("CUR_") {
            return Some(Spec::Money(code.to_string())); // a price (dollars)
        }
    }
    if toks.len() >= 3 && toks[toks.len() - 2].kind == "OR" && toks[toks.len() - 1].kind == "NOTHING" {
        // text or nothing
        return spec_of(&toks[..toks.len() - 2], kinds).map(|s| if matches!(s, Spec::Kind(_)) { s } else { Spec::Maybe(Box::new(s)) });
    }
    if t.kind == "LISTOF" {
        return spec_of(&toks[1..], kinds).map(|s| Spec::List(Box::new(s)));
    }
    if t.is_word(&["list"]) && toks.len() > 1 && toks[1].is_word(&["of"]) {
        return spec_of(&toks[2..], kinds).map(|s| Spec::List(Box::new(s)));
    }
    if t.is_word(&["table"]) && toks.len() > 1 && toks[1].is_word(&["of"]) {
        return spec_of(&toks[2..], kinds).map(|s| Spec::Table(Box::new(s)));
    }
    if toks.len() == 2 && t.is_word(&["exact"]) && toks[1].is_word(&["number", "numbers"]) {
        return Some(Spec::Ratio);
    }
    if toks.len() != 1 && !(toks.len() == 3 && toks[1].text == "/") {
        return None;
    }
    let words: String = toks.iter().map(|x| x.text.to_lowercase()).collect();
    if ["yes/no", "boolean", "truth"].contains(&words.as_str()) {
        return Some(Spec::Bool);
    }
    if toks.len() != 1 {
        return None;
    }
    let w = t.text.to_lowercase();
    if let Some(s) = spec_word(&w) {
        return Some(s);
    }
    let name = if w.ends_with('s') && kinds.by_name.contains_key(&w[..w.len() - 1]) { w[..w.len() - 1].to_string() } else { w };
    kinds.by_name.get(&name).map(|k| Spec::Kind(k.clone()))
}

/// Turn the written field types into specs; a field named like a kind holds that kind.
fn resolve_field_specs(kinds: &Kinds) -> Res<()> {
    for k in kinds.by_name.values() {
        for (key, raw) in &k.raw_specs {
            let spec = spec_of(raw, kinds).or_else(|| {
                if raw.len() > 1 && raw[0].is_word(&["required"]) {
                    let inner = spec_of(&raw[1..], kinds)?;
                    k.required_fields.borrow_mut().push(key.clone());
                    Some(inner)
                } else {
                    None
                }
            });
            match spec {
                Some(spec) => {
                    k.field_specs.borrow_mut().insert(key.clone(), spec);
                }
                None => {
                    return Err(EngError::new(
                        format!(
                            "I don't know the type \"{}\". Use number, decimal, text, yes/no, the name of a kind, or \"a list of ...\" and \"a table of ...\".",
                            show(raw)
                        ),
                        k.line,
                        &k.file,
                    ))
                }
            }
        }
        if k.name == "moment" && k.line == 0 {
            continue; // the time's own fields are numbers, even with a kind "day"
        }
        for key in &k.fields {
            if !k.field_specs.borrow().contains_key(key) {
                if let Some(other) = kinds.by_name.get(key) {
                    k.field_specs.borrow_mut().insert(key.clone(), Spec::Kind(other.clone()));
                }
            }
        }
    }
    Ok(())
}

// ───────────── function headers ─────────────

/// Raw tokens of a "to ..." sentence: header words and the inline body (after the first comma).
fn header_split(text: &str, line: u32, file: &str) -> Res<(Vec<Tok>, Option<Vec<Tok>>)> {
    let raw = tokenize(text, line, file)?;
    let cut = raw.iter().position(|t| t.kind == "COMMA");
    Ok(match cut {
        Some(c) => (sl(&raw, 1, c).to_vec(), Some(raw[c + 1..].to_vec())),
        None => (from(&raw, 1).to_vec(), None),
    })
}

const PART_JOINS: [&str; 9] = ["for", "of", "with", "about", "from", "in", "on", "to", "by"];

// Keep the qualifier in the pattern for family grouping and diagnostics.
fn scoped_command(pattern: &[Pat]) -> bool {
    matches!(pattern, [Pat::Lit { kind: a, .. }, Pat::Lit { kind: b, .. },
                       Pat::Lit { kind: c, .. }, Pat::Lit { kind: d, .. }, ..]
             if a == "LP" && b == "WORD" && c == "RP" && d == "WORD")
}

fn parse_header(sentence: &Sentence, lx: &Lexicon, number: usize, kinds: &Kinds, app: bool) -> Res<FuncSig> {
    let (words, _) = header_split(&sentence.text, sentence.line, &sentence.file)?;
    let fail = |msg: String| Err(EngError::new(msg, sentence.line, &sentence.file));
    let mut params: Vec<String> = Vec::new();
    let mut parts: Vec<Tok> = Vec::new();
    let mut k = 0usize;
    let part = app && !words.is_empty() && words[0].kind == "WORD" && words[0].value == "show";
    if part {
        // to show a shard tile for a shard: the words after "show" name the part, its values come after
        k = if words.len() > 1 && words[1].kind == "WORD" && ["a", "an", "the"].contains(&words[1].value.as_str()) { 2 } else { 1 };
        let mut name: Vec<Tok> = Vec::new();
        while k < words.len()
            && words[k].kind == "WORD"
            && !PARAM_INTRO.contains(&words[k].value.as_str())
            && !PARAM_SELF.contains(&words[k].value.as_str())
            && !PART_JOINS.contains(&words[k].value.as_str())
        {
            name.push(words[k].clone());
            k += 1;
        }
        if name.is_empty() {
            return fail("A part of your own has a name after show, for example: to show a shard tile for a shard.".into());
        }
        let two = name.iter().take(2).map(|w| w.value.clone()).collect::<Vec<_>>().join(" ");
        let own = ["progress ring", "decimal box", "password box", "bar chart", "line chart", "pie chart"].contains(&two.as_str());
        if PIECES.contains(&name[0].value.as_str()) || own {
            let what = if own { two } else { name[0].value.clone() };
            return fail(format!(
                "A {} is a part the language has. Give yours a name of its own, for example: to show a shard {} for a shard.",
                what, what
            ));
        }
        parts.push(words[0].clone());
        parts.extend(name);
    }
    while k < words.len() {
        let w = &words[k];
        let (name, step) = if w.kind == "WORD" && PARAM_INTRO.contains(&w.value.as_str()) && k + 1 < words.len() && words[k + 1].kind == "WORD" {
            (words[k + 1].clone(), 2)
        } else if w.kind == "WORD" && PARAM_SELF.contains(&w.value.as_str()) {
            (w.clone(), 1)
        } else {
            parts.push(w.clone());
            k += 1;
            continue;
        };
        if apply_lexicon(&[Tok::word(&name.value, &name.text)], lx)[0].kind != "WORD" {
            return fail(format!("\"{}\" is a word the language already uses. Pick another name for this value.", name.text));
        }
        if params.contains(&name.value) {
            return fail(format!("\"{}\" is used twice in this definition. Give each value its own name.", name.text));
        }
        parts.push(Tok::word(&format!("{}{}", PLACEHOLDER, params.len()), &name.text));
        params.push(name.value.clone());
        k += step;
    }
    let mut toks = apply_lexicon(&normalize(&parts, lx), lx);
    let mut returns = false;
    if !toks.is_empty() && toks[0].is_word(&VALUE_MARKERS) {
        toks.remove(0);
        returns = true;
    } else if toks.len() > 1 && toks[0].is_word(&["work"]) && toks[1].is_word(&["out"]) {
        toks.drain(0..2);
        returns = true;
    }
    let mut pattern = Vec::new();
    for t in &toks {
        if t.kind == "WORD" && t.value.starts_with(PLACEHOLDER) {
            let n: usize = t.value[PLACEHOLDER.len()..].parse().unwrap();
            pattern.push(Pat::Param(params[n].clone()));
        } else {
            let value = if t.kind == "WORD" || t.kind == "NUM" { t.value.clone() } else { t.text.clone() };
            pattern.push(Pat::Lit { kind: t.kind.clone(), value });
        }
    }
    let lits: Vec<&Pat> = pattern.iter().filter(|p| matches!(p, Pat::Lit { .. })).collect();
    if lits.is_empty() {
        return fail("A definition needs at least one word besides its values, for example: to greet someone.".into());
    }
    let lead = if matches!(pattern[0], Pat::Lit { .. }) { Some(&pattern[0]) } else { pattern.get(1) };
    let ok = matches!(lead, Some(Pat::Lit { kind, .. }) if kind == "WORD") || part || (!returns && scoped_command(&pattern));
    if !ok {
        let what = match lead {
            Some(Pat::Lit { value, .. }) => value.clone(),
            _ => "?".into(),
        };
        return fail(format!(
            "This definition starts with \"{}\", which is already part of the language. Start it with a word of your own, for example: to find the area of a width and a height.",
            what
        ));
    }
    if matches!(pattern[0], Pat::Param(_)) && !returns {
        return fail("A command has to start with a word, for example: to greet someone.".into());
    }
    let joined = lits
        .iter()
        .map(|p| match p {
            Pat::Lit { value, .. } => value.clone(),
            _ => unreachable!(),
        })
        .collect::<Vec<_>>()
        .join("_");
    let name: String = joined.chars().map(|c| if c.is_alphanumeric() { c } else { '_' }).collect::<String>() + &format!("_{}", number);
    let display = words.iter().map(|w| w.text.clone()).collect::<Vec<_>>().join(" ");
    let param_kinds = params.iter().filter_map(|p| kinds.by_name.get(p).map(|k| (p.clone(), k.clone()))).collect();
    Ok(FuncSig {
        name,
        display,
        pattern,
        params,
        returns,
        line: sentence.line,
        file: sentence.file.clone(),
        body: body(vec![]),
        uses_bot: Cell::new(false),
        param_kinds,
        origin: None,
        member_of: RefCell::new(String::new()),
        dispatch: None,
        adjective: false,
        part,
    })
}

/// a number is even if it mod 2 is 0
/// a number is even if it mod 2 is 0 / a text is an email if it matches the pattern ...
pub fn is_adjective_decl(text: &str) -> bool {
    let w: Vec<String> = text.trim().to_lowercase().split_whitespace().map(String::from).collect();
    if w.len() >= 7 && KIND_INTRO.contains(&w[0].as_str()) && w[2] == "is" && (w[3] == "a" || w[3] == "an") && w[4] != "kind" && (w[5] == "if" || w[5] == "when") {
        return true;
    }
    w.len() >= 6
        && KIND_INTRO.contains(&w[0].as_str())
        && w[2] == "is"
        && !["a", "an", "not", "the"].contains(&w[3].as_str())
        && (w[4] == "if" || w[4] == "when")
}

fn adjective_header(sentence: &Sentence, lx: &Lexicon, number: usize, kinds: &Kinds) -> Res<FuncSig> {
    let mut toks = canonical(&sentence.text, sentence.line, &sentence.file, lx)?;
    if !toks.is_empty() && toks[0].is_word(&["every", "each"]) {
        toks.remove(0);
    }
    if toks.len() < 5 || toks[0].kind != "WORD" || toks[1].kind != "IS" || toks[2].kind != "WORD" || toks[3].kind != "IF" {
        return Err(EngError::new("Write it like: a number is even if it mod 2 is 0.", sentence.line, &sentence.file));
    }
    let (what, adj) = (toks[0].value.clone(), toks[2].value.clone());
    let mut param_kinds = IndexMap::new();
    if let Some(k) = kinds.by_name.get(&what) {
        param_kinds.insert(what.clone(), k.clone());
    }
    Ok(FuncSig {
        name: format!("{}_{}", adj, number),
        display: sentence.text.trim().trim_end_matches('.').to_string(),
        pattern: vec![
            Pat::Param(what.clone()),
            Pat::Lit { kind: "IS".into(), value: "is".into() },
            Pat::Lit { kind: "WORD".into(), value: adj },
        ],
        params: vec![what],
        returns: true,
        line: sentence.line,
        file: sentence.file.clone(),
        body: body(vec![]),
        uses_bot: Cell::new(false),
        param_kinds,
        origin: None,
        member_of: RefCell::new(String::new()),
        dispatch: None,
        adjective: true,
        part: false,
    })
}

type SigIndex = HashMap<(&'static str, String, Option<String>), Vec<Sig>>;

#[derive(Default)]
pub struct Funcs {
    pub(crate) modules: Modules,
    pub constants: RefCell<IndexMap<String, S>>,
    pub constraints: HashMap<String, (String, String, bool)>, // function -> (contract kind, operation, list items)
    pub contracts: HashMap<String, (String, String)>, // implementation -> (declaration, result type)
    index: RefCell<Option<(usize, Rc<SigIndex>)>>, // callable functions by where they are and their first word
    pub sigs: Vec<Sig>,
    pub by_header: HashMap<(String, u32), Sig>,
    pub kinds: Kinds,
    pub currencies: IndexMap<String, (String, u32)>,
}

impl Funcs {
    fn add(&mut self, sig: FuncSig) {
        let sig = Rc::new(sig);
        self.by_header.insert((sig.file.clone(), sig.line), sig.clone());
        self.sigs.push(sig);
    }

    /// Versions of a family are called through the family's function; adjectives only after "is".
    fn callable(&self) -> impl Iterator<Item = &Sig> {
        self.sigs.iter().filter(|s| s.member_of.borrow().is_empty() && !s.adjective)
    }

    /// Callable functions by the word they start with (or the first word after a value), in their order.
    fn index(&self) -> Rc<SigIndex> {
        if let Some((n, idx)) = &*self.index.borrow() {
            if *n == self.sigs.len() {
                return idx.clone();
            }
        }
        let mut idx: SigIndex = HashMap::new();
        for s in self.callable() {
            if self.modules.declarations.contains_key(&s.file) { continue; }
            let at = if !s.returns {
                "command"
            } else if matches!(s.pattern[0], Pat::Lit { .. }) {
                "prefix"
            } else {
                "postfix"
            };
            if at == "command" && scoped_command(&s.pattern) {
                if let Pat::Lit { kind, value } = &s.pattern[3] {
                    idx.entry((at, kind.clone(), Some(value.clone()))).or_default().push(s.clone());
                }
            }
            let el = if at == "postfix" { s.pattern.get(1) } else { s.pattern.first() };
            if let Some(Pat::Lit { kind, value }) = el {
                let v = if kind == "WORD" || kind == "NUM" { Some(value.clone()) } else { None };
                idx.entry((at, kind.clone(), v)).or_default().push(s.clone());
            }
        }
        let idx = Rc::new(idx);
        *self.index.borrow_mut() = Some((self.sigs.len(), idx.clone()));
        idx
    }

    fn lookup(&self, at: &'static str, tok: &Tok) -> Vec<Sig> {
        let v = if tok.kind == "WORD" || tok.kind == "NUM" { Some(tok.value.clone()) } else { None };
        self.index().get(&(at, tok.kind.clone(), v)).cloned().unwrap_or_default()
    }

    fn prefix(&self, tok: &Tok, file: &str) -> Vec<Sig> {
        let mut found = self.lookup("prefix", tok);
        if let Some(sig) = self.modules.bindings.get(file).and_then(|m| m.get(&tok.value)) {
            if sig.returns { found.push(sig.clone()); }
        }
        found
    }

    fn postfix(&self, tok: &Tok) -> Vec<Sig> {
        self.lookup("postfix", tok)
    }

    fn commands(&self, tok: &Tok, file: &str) -> Vec<Sig> {
        let mut found = self.lookup("command", tok);
        if tok.kind == "WORD" {
            if let Some(sig) = self.modules.bindings.get(file).and_then(|m| m.get(&tok.value)) {
                if !sig.returns { found.push(sig.clone()); }
            }
        }
        found
    }

    fn first_words(&self, file: &str) -> HashSet<String> {
        self.sigs
            .iter()
            .filter(|s| !self.modules.declarations.contains_key(&s.file))
            .filter_map(|s| match &s.pattern[0] {
                Pat::Lit { value, .. } => Some(value.clone()),
                _ => None,
            })
            .chain(self.modules.bindings.get(file).into_iter().flat_map(|m| m.keys().cloned()))
            .collect()
    }
}

/// Compile alternate headers only. Calls keep the original signature and type checks.
fn bind_templates(funcs: &mut Funcs, lx: &Lexicon, kinds: &Kinds) -> Res<()> {
    for (url, s, alternate, target) in std::mem::take(&mut funcs.modules.template_headers) {
        let header = |phrase: &str| -> Res<FuncSig> {
            if phrase.trim().is_empty() || !phrase.chars().all(|c| c.is_alphabetic() || c == ' ') {
                return Err(EngError::new("Use only words and spaces in a command template.", s.line, &s.file));
            }
            let sentence = Sentence { text: format!("to {}", phrase), origins: None, ..s.clone() };
            parse_header(&sentence, lx, 0, kinds, false)
        };
        let alias = header(&alternate)?;
        let original = header(&target)?;
        if alias.returns || original.returns || alias.params != original.params {
            return Err(EngError::new("A template must keep the command's parameters in order.", s.line, &s.file));
        }
        let candidates: Vec<_> = funcs.callable().filter(|sig| sig.file == s.file && sig.pattern == original.pattern
            && !sig.returns && !sig.part && sig.dispatch.is_none()
            && funcs.modules.declarations.get(&sig.file).map_or(true, |entries|
                matches!(&sig.pattern[0], Pat::Lit { value, .. } if entries.get(value).is_some_and(|e| e.0))))
            .cloned().collect();
        if candidates.len() != 1 {
            return Err(EngError::new(format!(r#"Expected one command "{}" in this package file."#, target), s.line, &s.file));
        }
        let Pat::Lit { value, .. } = &alias.pattern[0] else { unreachable!() };
        for caller in &funcs.modules.package_users[&url] {
            let bucket = funcs.modules.templates.entry(caller.clone()).or_default().entry(value.clone()).or_default();
            for other in bucket.iter() {
                if alias.pattern.len() == other.pattern.len() && alias.pattern.iter().zip(&other.pattern)
                    .all(|(a, b)| a == b || matches!((a, b), (Pat::Param(_), Pat::Param(_)))) {
                    let msg = format!(r#"Conflicting template "{}": {}:{} and {}:{}."#, alternate, other.address, other.line, url, s.line);
                    return Err(EngError::new(msg, s.line, &s.file));
                }
            }
            bucket.push(crate::modules::Template {
                pattern: alias.pattern.clone(), target: candidates[0].clone(), address: url.clone(), line: s.line,
            });
        }
    }
    Ok(())
}

pub fn is_web_rule(s: &Stmt) -> bool {
    matches!(&s.k, St::Handler { cond, .. } if matches!(&cond.k, Ex::Builtin(n, _) if n == "web_is"))
}

/// Definitions with the same words for different kinds ("to describe an animal", "to describe a dog") form a
/// family. A call goes to one function that picks the version for the kind the value really has.
/// The kinds a value of a one-of kind can really be: its choices, and their choices in turn.
fn leaf_choices(kinds: &Kinds, union: &KindInfo) -> Vec<Kind> {
    let mut out = Vec::new();
    for m in &union.members {
        let k = kinds.by_name[m].clone();
        if k.members.is_empty() {
            out.push(k);
        } else {
            out.extend(leaf_choices(kinds, &k));
        }
    }
    out
}

// Check unary signatures against real versions before dispatch adds wrappers.
fn check_contracts(sentences: Vec<Sentence>, funcs: &mut Funcs, kinds: &Kinds) -> Res<Vec<Sentence>> {
    let mut body = Vec::new();
    let mut seen = HashSet::new();
    for s in sentences {
        let lower = s.text.to_lowercase();
        let parts: Vec<_> = lower.split_whitespace().collect();
        if parts.first() != Some(&"contract") || parts.get(2) != Some(&"requires") {
            body.push(s);
            continue;
        }
        let fail = |message: String| EngError::new(message, s.line, &s.file);
        let result = match parts.as_slice() {
            [_, _, _, _] if !s.header_colon => "",
            [_, _, _, _, "returning", ty @ ("number" | "decimal" | "text")] if !s.header_colon => *ty,
            _ => return Err(fail("Write: contract shape requires area returning number. Or: contract shape requires describe.".into())),
        };
        let (root, verb) = (parts[1], parts[3]);
        if !kinds.by_name.contains_key(root) {
            return Err(fail(format!("There is no kind \"{root}\" for this contract.")));
        }
        if !seen.insert((root.to_owned(), verb.to_owned(), result.is_empty())) {
            return Err(fail(format!("Duplicate contract for \"{verb}\" on \"{root}\".")));
        }
        let mut versions = HashSet::new();
        for sig in &funcs.sigs {
            if sig.returns == result.is_empty() || sig.params.len() != 1 {
                continue;
            }
            let Some(receiver) = sig.param_kinds.get(&sig.params[0]) else { continue };
            if !kinds.is_sub(&receiver.name, root) {
                continue;
            }
            let matches = match sig.pattern.as_slice() {
                [Pat::Lit { value, .. }, Pat::Param(_)] => !sig.returns && value == verb,
                [Pat::Lit { value, .. }, Pat::Lit { value: of, .. }, Pat::Param(_)] => sig.returns && value == verb && of == "of",
                _ => false,
            };
            if !matches {
                continue;
            }
            versions.insert(receiver.name.clone());
            if sig.returns {
                if funcs.contracts.get(&sig.name).is_some_and(|(_, ty)| ty != result) {
                    return Err(fail(format!("Conflicting contracts for \"{}\".", sig.display)));
                }
                funcs.contracts.insert(sig.name.clone(), (s.text.clone(), result.to_string()));
            }
        }
        let mut children: Vec<_> = kinds.by_name.keys().filter(|k| *k != root && kinds.is_sub(k, root)).collect();
        if children.is_empty() {
            children.push(&kinds.by_name[root].name);
        }
        for k in children {
            if !versions.iter().any(|name| kinds.is_sub(k, name)) {
                return Err(fail(format!("Contract \"{}\" needs a version for \"{k}\".", s.text)));
            }
        }
    }
    check_constraints(body, funcs, &seen)
}

// Bind to a single untyped parameter, not to a similarly named overload.
fn check_constraints(sentences: Vec<Sentence>, funcs: &mut Funcs, contracts: &HashSet<(String, String, bool)>) -> Res<Vec<Sentence>> {
    let mut body = Vec::new();
    for s in sentences {
        let lower = s.text.to_lowercase();
        let parts: Vec<_> = lower.split_whitespace().collect();
        if parts.first() != Some(&"constraint") || parts.get(2) != Some(&"requires") {
            body.push(s);
            continue;
        }
        let fail = |message: String| EngError::new(message, s.line, &s.file);
        let items = parts.len() == 9 && parts[6..8] == ["items", "of"];
        if s.header_colon || (parts.len() != 7 && !items) || parts[5] != "for" {
            return Err(fail("Write: constraint combined requires shape area for items of figures.".into()));
        }
        let (name, root, verb, param) = (parts[1], parts[3], parts[4], parts[parts.len()-1]);
        // The contract registry stores true for commands, false for functions.
        if !contracts.contains(&(root.to_owned(), verb.to_owned(), false)) {
            return Err(fail(format!("There is no function contract for \"{verb}\" on \"{root}\".")));
        }
        let found: Vec<_> = funcs.sigs.iter().filter(|sig| {
            sig.returns && sig.params == [param] && sig.param_kinds.is_empty()
                && matches!(sig.pattern.first(), Some(Pat::Lit { kind, value }) if kind == "WORD" && value == name)
        }).collect();
        if found.len() != 1 {
            return Err(fail(format!("Expected one function \"{name}\" with an untyped parameter \"{param}\".")));
        }
        let key = found[0].name.clone();
        if funcs.constraints.insert(key, (root.into(), verb.into(), items)).is_some() {
            return Err(fail(format!("Duplicate constraint for \"{name}\".")));
        }
    }
    Ok(body)
}

fn make_families(funcs: &mut Funcs, kinds: &Kinds) -> Res<()> {
    let mut groups: IndexMap<String, Vec<Sig>> = IndexMap::new();
    for sig in &funcs.sigs {
        if funcs.modules.declarations.contains_key(&sig.file) { continue; }
        let shape: Vec<String> = sig
            .pattern
            .iter()
            .map(|el| match el {
                Pat::Param(_) => "(param,)".to_string(),
                Pat::Lit { kind, value } => format!("{}:{}", kind, value),
            })
            .collect();
        groups.entry(format!("{}|{}", sig.returns, shape.join(" "))).or_default().push(sig.clone());
    }
    for members in groups.values() {
        if members.len() < 2 {
            continue;
        }
        let mut pos = None;
        for k in 0..members[0].params.len() {
            let ks: Vec<Option<Kind>> = members.iter().map(|m| m.param_kinds.get(&m.params[k]).cloned()).collect();
            if ks.iter().all(|x| x.is_some()) {
                let names: HashSet<String> = ks.iter().map(|x| x.as_ref().unwrap().name.clone()).collect();
                if names.len() == ks.len() {
                    pos = Some(k);
                    break;
                }
            }
        }
        let Some(pos) = pos else { continue };
        let at: Vec<Kind> = members.iter().map(|m| m.param_kinds[&m.params[pos]].clone()).collect();
        let Some(root) = kinds.common(&at) else { continue };
        let base = members.iter().zip(at.iter()).find(|(_, k)| k.name == root.name).map(|(m, _)| m.clone()).unwrap_or(members[0].clone());
        let lits: Vec<String> = base
            .pattern
            .iter()
            .filter_map(|el| match el {
                Pat::Lit { value, .. } => Some(value.clone()),
                _ => None,
            })
            .collect();
        let name: String =
            lits.join("_").chars().map(|c| if c.is_alphanumeric() { c } else { '_' }).collect::<String>() + &format!("_{}", funcs.sigs.len());
        let mut param_kinds: IndexMap<String, Kind> = IndexMap::new();
        param_kinds.insert(base.params[pos].clone(), root.clone());
        for (k, p) in base.params.iter().enumerate() {
            if k != pos
                && base.param_kinds.contains_key(p)
                && members.iter().all(|m| match (m.param_kinds.get(&m.params[k]), base.param_kinds.get(p)) {
                    (Some(a), Some(b)) => Rc::ptr_eq(a, b),
                    (None, None) => true,
                    _ => false,
                })
            {
                param_kinds.insert(p.clone(), base.param_kinds[p].clone());
            }
        }
        let mut order: Vec<(Sig, Kind)> = members.iter().cloned().zip(at.iter().cloned()).collect();
        order.sort_by_key(|(_, k)| std::cmp::Reverse(kinds.depth(k)));
        for m in members {
            *m.member_of.borrow_mut() = name.clone();
        }
        let missing = if !root.members.is_empty() && !at.iter().any(|k| k.name == root.name) {
            leaf_choices(kinds, &root).into_iter().find(|c| !at.iter().any(|k| kinds.is_sub(&c.name, &k.name)))
        } else {
            None
        };
        let family = Rc::new(FuncSig {
            name,
            display: base.display.clone(),
            pattern: base.pattern.clone(),
            params: base.params.clone(),
            returns: base.returns,
            line: base.line,
            file: base.file.clone(),
            body: body(vec![]),
            uses_bot: Cell::new(false),
            param_kinds,
            origin: None,
            member_of: RefCell::new(String::new()),
            dispatch: Some((pos, order, root.clone())),
            adjective: base.adjective,
            part: base.part,
        });
        if let Some(choice) = missing {
            // every choice must have a version
            let phrase = family_phrase(&family, pos, &choice);
            return Err(EngError::new(
                format!(
                    "There is no \"{}\", and a {} can be a {}. Write \"to {}, ...\" or one for every {}.",
                    phrase, root.name, choice.name, phrase, root.name
                ),
                base.line,
                &base.file,
            ));
        }
        funcs.sigs.push(family);
    }
    Ok(())
}

/// The family's first line with the deciding value named by the common kind: find the area of a shape.
fn family_phrase(fam: &FuncSig, pos: usize, root: &KindInfo) -> String {
    let mut words: Vec<String> = fam.display.split_whitespace().map(String::from).collect();
    for k in 0..words.len() {
        if words[k].to_lowercase() == fam.params[pos] {
            words[k] = root.name.clone();
            if k > 0 && (words[k - 1].to_lowercase() == "a" || words[k - 1].to_lowercase() == "an") {
                words[k - 1] = if root.name.starts_with(['a', 'e', 'i', 'o', 'u']) { "an".into() } else { "a".into() };
            }
            break;
        }
    }
    words.join(" ")
}

/// The body of a family's function: try the most specific kinds first.
fn fill_families(funcs: &Funcs) -> Vec<S> {
    let mut out = Vec::new();
    for fam in funcs.sigs.iter().filter(|s| s.dispatch.is_some()) {
        let (pos, order, root) = fam.dispatch.as_ref().unwrap();
        let at = |k: St| Rc::new(Stmt { line: fam.line, file: fam.file.clone(), authored_if: None, k });
        let var = |p: &str| ex(Ex::Var(VarRef { name: p.into(), display: p.into(), scope: "local".into(), func: fam.name.clone() }));
        let what = var(&fam.params[*pos]);
        let mut tail = vec![at(St::Fail(vec![
            text(&format!("\"{}\" has no version for the kind", family_phrase(fam, *pos, root))),
            builtin("kind_name", vec![what]),
            text("."),
        ], String::new()))];
        for (member, kind) in order.iter().rev() {
            let args: Vec<E> = fam
                .params
                .iter()
                .enumerate()
                .map(|(k, p)| if k == *pos { ex(Ex::FromJson(var(p), Spec::Kind(kind.clone()), Cell::new(false))) } else { var(p) })
                .collect();
            let c = call(member.clone(), args);
            let step = if fam.returns { at(St::Return(Some(c))) } else { at(St::CallStmt(c)) };
            tail = vec![at(St::If {
                cond: ex(Ex::IsKind(var(&fam.params[*pos]), kind.clone())),
                then: body(vec![step]),
                else_: RefCell::new(Some(tail)),
            })];
        }
        *fam.body.borrow_mut() = tail;
        out.push(Rc::new(Stmt { line: 0, file: String::new(), authored_if: None, k: St::FuncDef(fam.clone()) }));
    }
    out
}

// ───────────── the parser ─────────────

pub enum Node {
    Stmt(S),
    End,
    Else(Option<S>),
    OnError(Option<S>),
    Empty,
}

type Cands = Vec<(E, usize)>;

struct Parser<'a> {
    strict: bool,
    lx: &'a Lexicon,
    funcs: &'a Funcs,
    kinds: &'a Kinds,
    tables: HashSet<String>,
    globals: IndexMap<String, String>,
    user_vars: IndexMap<String, String>,
    func: Option<Sig>,
    locals: IndexMap<String, String>,
    visible: usize, // a function body sees the globals made before it: the first this many
    last_var: Option<String>,
    saved_last: Option<String>,
    line: u32,
    file: String,
    memo: HashMap<(u8, usize, usize, usize), Cands>,
    frames: RefCell<Vec<FnFrame>>,       // function values being read, innermost last
    file_ids: IndexMap<String, usize>,   // file -> number, for the names of function values
    arity: HashMap<(String, String, String), usize>, // name -> how many values its function value takes
    sentence_toks: Vec<Tok>,             // the whole sentence being read
    keep: Vec<Rc<Vec<Tok>>>,             // token lists of function bodies (memo keys point into them)
    multi: Vec<String>,                  // names of several words, in the order they appeared
    multi_first: HashMap<String, Vec<String>>, // first word -> those names, in the same order
    app: Option<AppInfo>, // an app (it has screens): its name, theme and navigation bar
    navigation: Option<Vec<Option<AuthoredSpan>>>,
    raw_text: String,     // the sentence as written (an app tells a text box from a number box by it)
    adjectives: IndexMap<String, Vec<Sig>>, // "even" -> the functions that decide it
}

#[derive(Clone, Copy)]
struct SentenceOrigins<'a> {
    offsets: &'a [std::ops::Range<usize>],
    physical: &'a [SourceOrigin],
    legacy: bool,
}

impl SentenceOrigins<'_> {
    fn authored_span(&self, first: &Tok, last: &Tok) -> Option<AuthoredSpan> {
        let start = self.offsets.get(first.pos)?.start;
        let end = self.offsets.get(last.pos)?.end;
        let coords = self.physical.get(start..end)?;
        let first = coords.iter().flatten().next().copied()?;
        let (line, column) = coords.iter().rev().flatten().next().copied()?;
        Some(AuthoredSpan { start: first, end: (line, column + 1) })
    }
}

/// A function value being read: its own names, and the outside names it copies.
struct FnFrame {
    name: String,
    names: IndexMap<String, String>,
    caps: IndexMap<String, (E, E)>,
}

const BEST: [(&str, bool); 7] =
    [("largest", true), ("highest", true), ("biggest", true), ("most", true), ("smallest", false), ("lowest", false), ("least", false)];

impl<'a> Parser<'a> {
    fn new(lx: &'a Lexicon, funcs: &'a Funcs, kinds: &'a Kinds, strict: bool, app: bool) -> Self {
        Self {
            strict,
            lx,
            funcs,
            kinds,
            tables: HashSet::new(),
            globals: IndexMap::new(),
            user_vars: IndexMap::new(),
            func: None,
            locals: IndexMap::new(),
            visible: 0,
            last_var: None,
            saved_last: None,
            line: 0,
            file: String::new(),
            memo: HashMap::new(),
            frames: RefCell::new(Vec::new()),
            file_ids: IndexMap::new(),
            arity: HashMap::new(),
            sentence_toks: Vec::new(),
            keep: Vec::new(),
            multi: Vec::new(),
            multi_first: HashMap::new(),
            app: app.then(new_app),
            raw_text: String::new(),
            navigation: None,
            adjectives: IndexMap::new(),
        }
    }

    fn err<T>(&self, msg: impl Into<String>) -> Res<T> {
        Err(EngError::new(msg, self.line, &self.file))
    }

    fn at(&self, k: St) -> S {
        Rc::new(Stmt { line: self.line, file: self.file.clone(), authored_if: None, k })
    }

    fn set_navigation(&mut self, toks: &[Tok], origins: Option<&SentenceOrigins<'_>>) {
        self.navigation = origins.map(|o| toks.iter().map(|t| o.authored_span(t, t)).collect());
    }

    fn nav(&self, mut e: E, toks: &[Tok]) -> E {
        if let Some(points) = &self.navigation {
            if let Some((first, last)) = toks.first().zip(toks.last()) {
                if let Some((a, b)) = points.get(first.pos).and_then(|v| v.as_ref())
                    .zip(points.get(last.pos).and_then(|v| v.as_ref()))
                {
                    if let Some(node) = Rc::get_mut(&mut e) {
                        node.navigation = Some(Box::new(Navigation::Reference(AuthoredSpan { start: a.start, end: b.end })));
                    }
                }
            }
        }
        e
    }

    fn nav_call(&self, sig: Sig, args: Vec<E>, pattern: &[Pat], toks: &[Tok]) -> E {
        if self.navigation.is_none() {
            return call(sig, args);
        }
        let n = pattern.iter().take_while(|p| matches!(p, Pat::Lit { .. })).count();
        self.nav(call(sig, args), &toks[..n.min(toks.len())])
    }

    // ── names ──

    fn scope_of(&self, name: &str) -> Option<&'static str> {
        let depth = self.frames.borrow().len();
        self.scope_at(name, depth)
    }

    fn scope_at(&self, name: &str, depth: usize) -> Option<&'static str> {
        if depth > 0 {
            if self.frames.borrow()[depth - 1].names.contains_key(name) {
                return Some("local");
            }
            return if self.scope_at(name, depth - 1).is_some() { Some("local") } else { None };
        }
        if name.starts_with(USER) {
            return if self.user_vars.contains_key(name) { Some("user") } else { None };
        }
        if self.func.is_some() {
            if self.locals.contains_key(name) {
                return Some("local");
            }
            return if self.globals.get_index_of(name).is_some_and(|k| k < self.visible) { Some("global") } else { None };
        }
        if self.globals.contains_key(name) {
            Some("global")
        } else {
            None
        }
    }

    fn make_var(&self, name: &str) -> E {
        let depth = self.frames.borrow().len();
        self.make_var_at(name, depth)
    }

    fn make_var_at(&self, name: &str, depth: usize) -> E {
        if depth > 0 {
            // inside a function value: its own names, or a name from outside that it copies
            let (fname, own) = {
                let frames = self.frames.borrow();
                let fr = &frames[depth - 1];
                (fr.name.clone(), fr.names.get(name).cloned())
            };
            let var = |display: String| ex(Ex::Var(VarRef { name: name.into(), display, scope: "local".into(), func: fname.clone() }));
            if let Some(display) = own {
                return var(display);
            }
            let known = self.frames.borrow()[depth - 1].caps.get(name).map(|c| c.0.var().unwrap().display.clone());
            let display = match known {
                Some(d) => d,
                None => {
                    let outer = self.make_var_at(name, depth - 1);
                    let d = outer.var().unwrap().display.clone();
                    self.frames.borrow_mut()[depth - 1].caps.insert(name.to_string(), (var(d.clone()), outer));
                    d
                }
            };
            return var(display);
        }
        let scope = self.scope_at(name, 0).expect("known name");
        let display = match scope {
            "user" => &self.user_vars[name],
            "local" => &self.locals[name],
            _ => &self.globals[name],
        };
        let func = if scope == "local" { self.func.as_ref().unwrap().name.clone() } else { String::new() };
        ex(Ex::Var(VarRef { name: name.into(), display: display.clone(), scope: scope.into(), func }))
    }

    fn define(&mut self, tok: &Tok) -> E {
        let name = tok.value.clone();
        if name.contains(' ') && !self.multi.contains(&name) {
            self.multi.push(name.clone());
            self.multi_first.entry(name.split(' ').next().unwrap().to_string()).or_default().push(name.clone());
        }
        let new = self.scope_of(&name).is_none();
        if new {
            // A new name changes how words read. plainc never reuses what it read in another slice of the
            // sentence; here slices can share memo keys, so forget what was read before the name existed.
            self.memo.clear();
            if !self.frames.borrow().is_empty() {
                self.frames.borrow_mut().last_mut().unwrap().names.insert(name.clone(), tok.text.clone());
            } else if name.starts_with(USER) {
                self.user_vars.insert(name.clone(), tok.text.clone());
            } else if self.func.is_some() {
                self.locals.insert(name.clone(), tok.text.clone());
            } else {
                self.globals.insert(name.clone(), tok.text.clone());
            }
        }
        self.last_var = Some(name.clone());
        let mut var = self.make_var(&name);
        if self.navigation.is_some() && new {
            Rc::get_mut(&mut var).unwrap().navigation = Some(Box::new(Navigation::Binding));
        }
        var
    }

    fn enter_function(&mut self, sig: &Sig) {
        self.func = Some(sig.clone());
        self.locals = sig.params.iter().map(|p| (p.clone(), p.clone())).collect();
        self.visible = self.globals.len();
        self.saved_last = self.last_var.take();
    }

    fn exit_function(&mut self) {
        if self.func.is_some() {
            self.func = None;
            self.locals.clear();
            self.last_var = self.saved_last.clone();
        }
    }

    // ── expressions ──

    /// Values separated by commas, "and" or "or": one of "a", "b" and "c".
    fn item_list(&mut self, toks: &[Tok], mut i: usize) -> Res<(Vec<E>, usize)> {
        let mut items = Vec::new();
        loop {
            let got = self.primaries(toks, i)?;
            if got.is_empty() {
                break;
            }
            let mut best = got[0].clone();
            for c in &got {
                if c.1 > best.1 {
                    best = c.clone();
                }
            }
            items.push(best.0);
            i = best.1;
            if i < toks.len() && ["COMMA", "AND", "OR"].contains(&toks[i].kind.as_str()) {
                i += 1;
            } else {
                break;
            }
        }
        Ok((items, i))
    }

    fn atoms(&mut self, toks: &[Tok], i: usize) -> Res<Cands> {
        if i >= toks.len() {
            return Ok(vec![]);
        }
        if nameable(toks.get(i)) && self.scope_of(&toks[i].value).is_some() {
            let mut res = vec![(self.nav(self.make_var(&toks[i].value), &toks[i..i + 1]), i + 1)];
            res.extend(self.word_atoms(toks, i)?);
            return Ok(res);
        }
        self.word_atoms(toks, i)
    }

    fn word_atoms(&mut self, toks: &[Tok], i: usize) -> Res<Cands> {
        let t = &toks[i];
        let k = t.kind.as_str();
        let one = |e: E| Ok(vec![(e, i + 1)]);
        if matches!(k, "TRUE" | "FALSE") {
            return one(ex(Ex::BoolLit(k == "TRUE")));
        }
        if t.is_word(&["their.time"]) && is_word(toks.get(i + 1), &["zone"]) {
            return Ok(vec![(builtin("visitor_zone", vec![]), i + 2)]);
        }
        if t.is_word(&["form"]) && is_word(toks.get(i + 1), &["token"]) && self.scope_of("form token").is_none() {
            return Ok(vec![(builtin("form_token", vec![]), i + 2)]);
        }
        if t.is_word(&["header"]) {
            if let Some(name) = toks.get(i + 1).filter(|t| t.kind == "STR") {
                return Ok(vec![(builtin("request_header", vec![text(&name.value)]), i + 2)]);
            }
        }
        if t.is_word(&["setting"]) {
            if let Some(name) = toks.get(i + 1).filter(|t| t.kind == "STR") {
                let mut chars = name.value.bytes();
                if !chars.next().is_some_and(|c| c.is_ascii_alphabetic() || c == b'_')
                    || !chars.all(|c| c.is_ascii_alphanumeric() || c == b'_')
                {
                    return self.err("A setting needs an environment variable name, like the setting \"API_KEY\".");
                }
                return Ok(vec![(builtin("setting", vec![text(&name.value)]), i + 2)]);
            }
        }
        match k {
            "NUM" => return one(num(t.num)),
            "DEC" => return one(ex(Ex::Dec(t.dec))),
            "MINUS" if t.sym && i + 1 < toks.len() && ["NUM", "DEC"].contains(&toks[i + 1].kind.as_str()) => {
                let n = &toks[i + 1];
                let e = if n.kind == "NUM" { num(n.num.wrapping_neg()) } else { ex(Ex::Dec(-n.dec)) };
                return Ok(vec![(e, i + 2)]);
            }
            "STR" => return one(text(&t.value)),
            "NEWLINE" => return one(text("\n")),
            "MSG" => return one(ex(Ex::Msg)),
            "NAME" => return one(ex(Ex::Name)),
            "MSGNUM" => return one(ex(Ex::MsgNum)),
            "ARGS" => return one(builtin("arguments", vec![])),
            "EMPTYLIST" => return one(ex(Ex::ListLit(vec![]))),
            "EMPTYMAP" => return one(ex(Ex::EmptyMap)),
            "NOTHING" => return one(ex(Ex::Nothing)),
            "ERROR" => return one(ex(Ex::ErrorText)),
            "ERROR_KIND" => return one(builtin("error_kind", vec![])),
            _ => {}
        }
        if let Some(n) = nullary_builtin(k) {
            return one(builtin(n, vec![]));
        }
        if k == "PI" {
            return one(ex(Ex::Dec(std::f64::consts::PI)));
        }
        if k == "RANDOM_DEC" {
            let mut res = Vec::new();
            if i + 1 < toks.len() && toks[i + 1].kind == "FROM" {
                for (lo, j) in self.exprs(toks, i + 2)? {
                    if j < toks.len() && (toks[j].kind == "TO" || toks[j].kind == "AND") {
                        for (hi, m) in self.tight(toks, j + 1)? {
                            res.push((builtin("random_float", vec![lo.clone(), hi]), m));
                        }
                    }
                }
            }
            if res.is_empty() {
                return self.err("Write it like: a random decimal from 0 to 1.");
            }
            return Ok(res);
        }
        if let Some(want) = k.strip_prefix("JSON_").map(|w| w.to_lowercase()).filter(|w| crate::dates::JSON_WANTS.contains(&w.as_str())) {
            // the text at the path "user.name" in data
            let name = format!("json_{}", want);
            let mut res = Vec::new();
            for (x, j) in self.exprs(toks, i + 1)? {
                if is_word(toks.get(j), &["in"]) {
                    for (d, m) in self.tight(toks, j + 1)? {
                        res.push((builtin(&name, vec![x.clone(), d]), m));
                    }
                }
            }
            return Ok(res);
        }
        if k == "TIME_BETWEEN" {
            // the days between "2026-01-01" and "2026-12-01"
            let name = format!("{}_between", toks[i].value.split(' ').next().unwrap());
            let mut res = Vec::new();
            for (x, j) in self.exprs(toks, i + 1)? {
                if j < toks.len() && toks[j].kind == "AND" {
                    for (y, m) in self.tight(toks, j + 1)? {
                        res.push((builtin(&name, vec![x.clone(), y]), m));
                    }
                }
            }
            return Ok(res);
        }
        if k == "PATALL" {
            // every match of the pattern "[0-9]+" in line
            let mut res = Vec::new();
            for (x, j) in self.exprs(toks, i + 1)? {
                if is_word(toks.get(j), &["in"]) {
                    for (t2, m) in self.tight(toks, j + 1)? {
                        res.push((builtin("pattern_all", vec![x.clone(), t2]), m));
                    }
                }
            }
            return Ok(res);
        }
        if k == "POSITION" {
            let mut res = Vec::new();
            for (x, j) in self.exprs(toks, i + 1)? {
                if is_word(toks.get(j), &["in"]) {
                    for (t2, m) in self.tight(toks, j + 1)? {
                        res.push((builtin("position", vec![x.clone(), t2]), m));
                    }
                }
            }
            return Ok(res);
        }
        if k == "FUNC_TURNS" || k == "FUNC_TAKES" {
            return self.function_value(toks, i);
        }
        if k == "CFUNC" || k == "PYFUNC" {
            return self.foreign(toks, i);
        }
        let ui_one = match k {
            "UI_HEADING" => Some("ui_heading"),
            "UI_PARAGRAPH" => Some("ui_paragraph"),
            "UI_BUTTON" => Some("ui_button"),
            "UI_FIELD" => Some("ui_field"),
            "UI_PASSWORD" => Some("ui_password"),
            "UI_LIST" => Some("ui_list"),
            _ => None,
        };
        if let Some(name) = ui_one {
            // a heading saying "Notes"
            return Ok(self.tight(toks, i + 1)?.into_iter().map(|(x, j)| (builtin(name, vec![x]), j)).collect());
        }
        if k == "UI_LINK" {
            // a link saying "Home" to "/"
            let mut res = Vec::new();
            for (x, j) in self.tight(toks, i + 1)? {
                if j < toks.len() && toks[j].kind == "TO" {
                    for (u, m) in self.tight(toks, j + 1)? {
                        res.push((builtin("ui_link", vec![x.clone(), u]), m));
                    }
                }
            }
            return Ok(res);
        }
        if k == "UI_PAGE" || k == "UI_FORM" {
            // a page titled "Notes" with ...: the rest of the sentence or brackets
            let name = if k == "UI_PAGE" { "ui_page" } else { "ui_form" };
            let mut res = Vec::new();
            for (x, j) in self.tight(toks, i + 1)? {
                if is_word(toks.get(j), &["with"]) && j + 1 < toks.len() {
                    for b in ustr(self.glued_full(&toks[j + 1..])?) {
                        res.push((builtin(name, vec![x.clone(), b]), toks.len()));
                    }
                }
            }
            return Ok(res);
        }
        if k == "LISTOF" {
            let (items, j) = self.item_list(toks, i + 1)?;
            return Ok(if items.is_empty() { vec![] } else { vec![(ex(Ex::ListLit(items)), j)] });
        }
        if k == "ONEOF" {
            let (items, j) = self.item_list(toks, i + 1)?;
            if items.is_empty() {
                return self.err("Write it like: one of \"yes\", \"no\" and \"maybe\", or: one of the guests.");
            }
            let e = if items.len() == 1 { ex(Ex::RandomItem(items[0].clone())) } else { ex(Ex::OneOf(items)) };
            return Ok(vec![(e, j)]);
        }
        if k == "RANDOM" {
            let ok = i + 1 < toks.len() && toks[i + 1].kind == "FROM";
            let lo = if ok { self.atoms(toks, i + 2)? } else { vec![] };
            if !lo.is_empty() && lo[0].1 < toks.len() && (toks[lo[0].1].kind == "TO" || toks[lo[0].1].kind == "AND") {
                let hi = self.atoms(toks, lo[0].1 + 1)?;
                if !hi.is_empty() {
                    return Ok(vec![(ex(Ex::Random(lo[0].0.clone(), hi[0].0.clone())), hi[0].1)]);
                }
            }
            return self.err("Write it like: a random number from 1 to 6.");
        }
        if k == "REM" {
            let mut res = Vec::new();
            for (a, j) in self.exprs(toks, i + 1)? {
                if j < toks.len() && toks[j].kind == "DIV" {
                    for (b, m) in self.tight(toks, j + 1)? {
                        res.push((bin("%", a.clone(), b), m));
                    }
                }
            }
            if res.is_empty() {
                return self.err("Write it like: the remainder of n divided by 3.");
            }
            return Ok(res);
        }
        if let Some(name) = prefix_builtin(k) {
            return Ok(self
                .tight(toks, i + 1)?
                .into_iter()
                .map(|(x, j)| (match name {
                    None => x,
                    Some(n) => builtin(n, vec![x]),
                }, j))
                .collect());
        }
        if k == "IT" {
            match self.last_var.clone() {
                None => return self.err("I don't know what \"it\" means here. Nothing has been set yet."),
                Some(v) => return one(self.make_var(&v)),
            }
        }
        if k == "LP" {
            let mut depth = 0i32;
            for j in i..toks.len() {
                depth += match toks[j].kind.as_str() {
                    "LP" => 1,
                    "RP" => -1,
                    _ => 0,
                };
                if depth == 0 {
                    let inner = &toks[i + 1..j];
                    let mut res: Cands = self.expr_full(inner)?.into_iter().map(|e| (e, j + 1)).collect();
                    let items = split_top(inner, &["COMMA", "AND"]);
                    if items.len() > 1 && items.iter().all(|it| !it.is_empty()) {
                        let mut parsed = Vec::new();
                        for it in &items {
                            parsed.push(ustr(self.expr_full(it)?));
                        }
                        if parsed.iter().all(|p| p.len() == 1) {
                            res.push((ex(Ex::ListLit(parsed.into_iter().map(|p| p[0].clone()).collect())), j + 1));
                        }
                    }
                    for e in self.whole_values(inner)? {
                        res.push((e, j + 1));
                    }
                    if inner.iter().any(|t| t.kind == "CONCAT") {
                        for (parts, m) in self.print_args(inner, 0)? {
                            if m == inner.len() && parts.len() > 1 {
                                res.push((ex(Ex::Concat(parts)), j + 1));
                            }
                        }
                    }
                    return Ok(res);
                }
            }
            return self.err("A bracket is opened but never closed.");
        }
        if k != "WORD" {
            return Ok(vec![]);
        }

        let mut res: Cands = Vec::new();
        for sig in self.funcs.prefix(t, &self.file) {
            for (a, j) in self.matches(&sig.pattern[1..], toks, i + 1, vec![], true)? {
                res.push((self.nav_call(sig.clone(), a, &sig.pattern, &toks[i..j]), j));
            }
        }
        for name in self.multi_first.get(&t.value).cloned().unwrap_or_default() {
            // names of several words: unit price
            let words: Vec<&str> = name.split(' ').collect();
            if words.iter().enumerate().all(|(k, w)| i + k < toks.len() && toks[i + k].kind == "WORD" && toks[i + k].value == *w)
                && self.scope_of(&name).is_some()
            {
                res.push((self.nav(self.make_var(&name), &toks[i..i + words.len()]), i + words.len()));
            }
        }
        if t.value.starts_with(USER) && !self.user_vars.contains_key(&t.value) {
            self.user_vars.insert(t.value.clone(), t.text.clone()); // every user starts with zero / empty
        }
        let known = self.scope_of(&t.value).is_some();
        if known {
            res.push((self.nav(self.make_var(&t.value), &toks[i..i + 1]), i + 1));
        }
        let nxt = toks.get(i + 1);
        // Existing definitions and names take precedence over these opt-in phrases.
        if t.value == "unicode" && res.is_empty() {
            for (tail, op) in [
                (&["nfc", "of"][..], "unicode_nfc"),
                (&["lowercase", "of"][..], "unicode_lower"),
                (&["uppercase", "of"][..], "unicode_upper"),
                (&["grapheme", "count", "of"][..], "unicode_grapheme_count"),
            ] {
                let end = i + 1 + tail.len();
                if end <= toks.len() && toks[i + 1..end].iter().zip(tail).all(|(t, w)| t.is_word(&[*w])) {
                    for (x, j) in self.tight(toks, end)? {
                        res.push((builtin(op, vec![x]), j));
                    }
                    break;
                }
            }
        }
        if &*self.file == "accounts.eng" && res.is_empty() {
            match t.value.as_str() {
                "linknonce" => return Ok(vec![(builtin("link_nonce", vec![]), i + 1)]),
                "accountlinkorigin" => return Ok(vec![(builtin("account_link_origin", vec![]), i + 1)]),
                "linkdigest" | "linkstage" => return Ok(self.tight(toks, i + 1)?.into_iter()
                    .map(|(x,j)| (builtin(if t.value == "linkdigest" { "link_digest" } else { "link_stage" }, vec![x]), j)).collect()),
                _ => {}
            }
        }
        if t.value == "new" {
            if let Some(n) = nxt {
                if n.kind == "WORD" {
                    if let Some(kind) = self.kinds.by_name.get(&n.value) {
                        res.extend(self.new_object(kind.clone(), toks, i + 2)?);
                    } else if n.value == "id" {
                        // a new id / a new id like "ZK-": never the same twice, sorted by when it was made
                        if is_word(toks.get(i + 2), &["like"]) {
                            for (x, j) in self.tight(toks, i + 3)? {
                                res.push((builtin("new_id_like", vec![x]), j));
                            }
                        } else {
                            res.push((builtin("new_id", vec![]), i + 2));
                        }
                    }
                }
            }
        }
        if !self.tables.contains(&t.value) {
            for (key, j) in self.kinds.match_field(toks, i) {
                if is_word(toks.get(j), &["of"]) {
                    let display = toks[i..j].iter().map(|x| x.text.clone()).collect::<Vec<_>>().join(" ");
                    for (o, m) in self.tight(toks, j + 1)? {
                        res.push((self.nav(field(o, &key, &display), &toks[i..j]), m));
                    }
                }
            }
        }
        if t.value.contains('.') && !t.value.starts_with(USER) {
            let (base, fld) = t.value.split_once('.').unwrap();
            if self.scope_of(base).is_some() && self.kinds.fields.contains_key(fld) {
                res.push((field(self.make_var(base), fld, &fld.replace('_', " ")), i + 1));
            }
        }
        if INDEX_WORDS.contains(&t.value.as_str()) {
            for (n, j) in self.exprs(toks, i + 1)? {
                if is_word(toks.get(j), &["of"]) {
                    for (c, m) in self.tight(toks, j + 1)? {
                        res.push((index(c, Some(n.clone())), m));
                    }
                }
            }
        } else if SLICE_WORDS.contains(&t.value.as_str()) {
            for (a, j) in self.exprs(toks, i + 1)? {
                if j < toks.len() && toks[j].kind == "TO" {
                    for (b, m) in self.exprs(toks, j + 1)? {
                        if is_word(toks.get(m), &["of"]) {
                            for (c, p) in self.tight(toks, m + 1)? {
                                res.push((ex(Ex::Slice(c, a.clone(), b.clone())), p));
                            }
                        }
                    }
                }
            }
        } else if (t.value == "first" || t.value == "last")
            && nxt.is_some_and(|n| n.is_word(&["item", "letter", "character", "one"]))
            && is_word(toks.get(i + 2), &["of"])
        {
            for (c, m) in self.tight(toks, i + 3)? {
                let idx = if t.value == "first" { Some(num(1)) } else { None };
                res.push((index(c, idx), m));
            }
        } else if t.value == "file" && nxt.is_some() {
            for (p, j) in self.tight(toks, i + 1)? {
                res.push((builtin("file_text", vec![p]), j));
            }
        } else if t.value == "result" && !known && !self.tables.contains(&t.value) && is_word(nxt, &["of"]) && self.funcs.prefix(t, &self.file).is_empty() {
            for (x, j) in self.tight(toks, i + 2)? {
                res.push((ex(Ex::Await(x)), j));
            }
        }
        if known {
            return Ok(res);
        }
        if t.value.contains('.') {
            if res.is_empty() {
                return self.err(format!("I don't know \"{}\" yet. Set it first, for example: set {} to 0.", t.text, t.text));
            }
            return Ok(res);
        }
        if res.iter().any(|(e, _)| matches!(e.k, Ex::Call { .. })) {
            return Ok(res);
        }
        // A longer reading may win. Diagnose only if this fallback survives.
        let mut literal = text(&t.text);
        if self.strict {
            let names = self.locals.keys().chain(self.globals.keys()).filter(|n| self.scope_of(n).is_some());
            let hint = did_you_mean(&t.value, names);
            let message = format!("Unknown name \"{}\".{} For text, write \"{}\".", t.text, hint, t.text);
            Rc::get_mut(&mut literal).unwrap().strict_error = Some(message.into_boxed_str());
        }
        res.push((literal, i + 1));
        Ok(res)
    }

    /// a function that turns x into x times 2 / a function that takes a and b and gives back a plus b
    fn function_value(&mut self, toks: &[Tok], i: usize) -> Res<Cands> {
        let turns = toks[i].kind == "FUNC_TURNS";
        let mut params: Vec<Tok> = Vec::new();
        let mut j = i + 1;
        while j < toks.len() && toks[j].kind == "WORD" && !(turns && toks[j].is_word(&["into"])) {
            params.push(toks[j].clone());
            j += 1;
            if j < toks.len() && (toks[j].kind == "COMMA" || toks[j].kind == "AND") {
                j += if toks[j].kind == "COMMA" && j + 1 < toks.len() && toks[j + 1].kind == "AND" { 2 } else { 1 };
            } else {
                break;
            }
        }
        let ends = j < toks.len() && if turns { toks[j].is_word(&["into"]) } else { toks[j].kind == "GIVES_BACK" };
        if params.is_empty() || !ends {
            return Ok(vec![]); // a piece of a longer sentence, or not a function value at all
        }
        let mut names: IndexMap<String, String> = IndexMap::new();
        for t in &params {
            if names.contains_key(&t.value) {
                return self.err(format!("\"{}\" is used twice in this function. Give each value its own name.", t.text));
            }
            if t.value.contains('.') {
                return self.err(format!("\"{}\" can't be the name of a value the function takes. Use one plain word.", t.text));
            }
            names.insert(t.value.clone(), t.text.clone());
        }
        let n = self.file_ids.len();
        let fid = *self.file_ids.entry(self.file.clone()).or_insert(n);
        let name = format!("fn.{}.{}.{}", fid, self.line, toks[i].pos);
        // The body is the rest of the sentence, or of the brackets the function value stands in.
        // It gets a list of its own: what is read there belongs to this function.
        if j + 1 >= toks.len() {
            return Ok(vec![]);
        }
        let body: Rc<Vec<Tok>> = Rc::new(toks[j + 1..].to_vec());
        let after = body.last().unwrap().pos + 1;
        if after < self.sentence_toks.len() && self.sentence_toks[after].kind != "RP" {
            return Ok(vec![]);
        }
        self.keep.push(body.clone());
        self.frames.borrow_mut().push(FnFrame { name: name.clone(), names: names.clone(), caps: IndexMap::new() });
        let saved = self.last_var.clone();
        let got = self.value_cands(&body);
        let frame = self.frames.borrow_mut().pop().unwrap();
        self.last_var = saved;
        let cands = ustr(got?);
        let params: Vec<String> = names.keys().cloned().collect();
        Ok(cands.into_iter().map(|e| (Self::lambda_of(&frame, params.clone(), e), toks.len())).collect())
    }

    /// the C function "cbrt" from "m" taking a decimal and giving back a decimal
    /// the Python function "statistics.median" taking a list of decimals and giving back a decimal
    fn foreign(&mut self, toks: &[Tok], i: usize) -> Res<Cands> {
        let lang = if toks[i].kind == "CFUNC" { "C" } else { "Python" };
        let mut j = i + 1;
        if j >= toks.len() || toks[j].kind != "STR" {
            return Ok(vec![]); // a piece of a longer sentence
        }
        let symbol = toks[j].value.clone();
        let mut library = String::new();
        j += 1;
        if lang == "C" && j + 1 < toks.len() && toks[j].kind == "FROM" && toks[j + 1].kind == "STR" {
            library = toks[j + 1].value.clone();
            j += 2;
        }
        if j >= toks.len() || !toks[j].is_word(&["taking"]) {
            return Ok(vec![]);
        }
        let back = match (j + 1..toks.len()).find(|&k| toks[k].kind == "GIVES_BACK") {
            Some(b) if b + 1 < toks.len() => b,
            _ => return Ok(vec![]),
        };
        let unknown = |part: &[Tok]| {
            format!(
                "I don't know the type \"{}\". Use number, decimal, text, yes/no, the name of a kind, or \"a list of ...\".",
                show(part)
            )
        };
        let mut params = Vec::new();
        for part in split_top(&toks[j + 1..back], &["COMMA", "AND"]) {
            if part.is_empty() {
                continue;
            }
            match spec_of(part, self.kinds) {
                Some(s) => params.push(s),
                None => return self.err(unknown(part)),
            }
        }
        let ret = match spec_of(&toks[back + 1..], self.kinds) {
            Some(s) => s,
            None => return self.err(unknown(&toks[back + 1..])),
        };
        let scalar = |s: &Spec| matches!(s, Spec::Int | Spec::Float | Spec::Text | Spec::Bool);
        if lang == "C" && !(params.iter().all(scalar) && scalar(&ret)) {
            return self.err("A C function can only take and give back numbers, decimals, text and yes/no values.");
        }
        if params.is_empty() {
            return Ok(vec![]);
        }
        if symbol.is_empty()
            || !symbol.chars().all(|c| c.is_alphanumeric() || c == '.' || c == '_')
            || !library.chars().all(|c| c.is_alphanumeric() || "._-+".contains(c))
        {
            return self.err(format!("\"{}\" is not the name of a function: use letters, digits, \"_\" and \".\".", symbol));
        }
        let n = self.file_ids.len();
        let fid = *self.file_ids.entry(self.file.clone()).or_insert(n);
        let name = format!("ffi.{}.{}.{}", fid, self.line, toks[i].pos);
        let lang = lang.to_string();
        Ok(vec![(ex(Ex::Foreign { name, lang, symbol, library, params, ret }), toks.len())])
    }

    /// A function value from what was read in frame: it copies the outside names its body uses.
    fn lambda_of(frame: &FnFrame, params: Vec<String>, e: E) -> E {
        let mut all = Vec::new();
        walk_expr(&e, &mut all);
        let mut used: Vec<String> = Vec::new();
        for x in &all {
            if let Ex::Var(v) = &x.k {
                if v.func == frame.name && frame.caps.contains_key(&v.name) && !used.contains(&v.name) {
                    used.push(v.name.clone());
                }
            }
        }
        let captures = used.iter().map(|u| frame.caps[u].clone()).collect();
        ex(Ex::Lambda { name: frame.name.clone(), params, body: e, captures })
    }

    /// Read toks as the body of a function value of one value, tok: what is worked out for each item.
    /// read: 0 a value (glued with "and then"), 1 a condition.
    fn in_frame(&mut self, name: &str, tok: &Tok, toks: &[Tok], read: u8) -> Res<Vec<E>> {
        let mut names = IndexMap::new();
        names.insert(tok.value.clone(), tok.text.clone());
        let copy: Rc<Vec<Tok>> = Rc::new(toks.to_vec());
        self.keep.push(copy.clone());
        self.frames.borrow_mut().push(FnFrame { name: name.to_string(), names, caps: IndexMap::new() });
        let saved = self.last_var.clone();
        let got = if read == 0 { self.glued_full(&copy) } else { self.conds(&copy) };
        let frame = self.frames.borrow_mut().pop().unwrap();
        self.last_var = saved;
        let cands = ustr(got?);
        Ok(cands.into_iter().map(|e| Self::lambda_of(&frame, vec![tok.value.clone()], e)).collect())
    }

    /// E, in the background: a function value of no values that a thread works out.
    fn background_values(&mut self, toks: &[Tok]) -> Res<Vec<E>> {
        let n0 = self.file_ids.len();
        let fid = *self.file_ids.entry(self.file.clone()).or_insert(n0);
        let name = format!("fn.{}.{}.{}", fid, self.line, toks[toks.len() - 1].pos);
        let body = strip_commas(&toks[..toks.len() - 1]);
        if body.is_empty() {
            return Ok(vec![]);
        }
        let copy: Rc<Vec<Tok>> = Rc::new(body.to_vec());
        self.keep.push(copy.clone());
        self.frames.borrow_mut().push(FnFrame { name, names: IndexMap::new(), caps: IndexMap::new() });
        let saved = self.last_var.clone();
        let got = self.value_cands(&copy);
        let frame = self.frames.borrow_mut().pop().unwrap();
        self.last_var = saved;
        let cands = ustr(got?);
        Ok(cands.into_iter().map(|e| ex(Ex::Background(Self::lambda_of(&frame, vec![], e)))).collect())
    }

    /// A value, or several glued with "and then".
    fn glued_full(&mut self, toks: &[Tok]) -> Res<Vec<E>> {
        Ok(self
            .print_args(toks, 0)?
            .into_iter()
            .filter(|(_, j)| *j == toks.len())
            .map(|(parts, _)| if parts.len() == 1 { parts[0].clone() } else { ex(Ex::Concat(parts)) })
            .collect())
    }

    /// E for every x in L [where C], at the same time / every x in L where C, at the same time
    fn parallel_values(&mut self, toks: &[Tok]) -> Res<Vec<E>> {
        let n0 = self.file_ids.len();
        let fid = *self.file_ids.entry(self.file.clone()).or_insert(n0);
        let name = format!("fn.{}.{}.{}", fid, self.line, toks[toks.len() - 1].pos);
        let body = strip_commas(&toks[..toks.len() - 1]);
        let n = body.len();
        let wheres = top_positions(body, &["WHERE"]);
        let mut res = Vec::new();
        if n > 5 && body[0].is_word(&["every", "each"]) && body[1].kind == "WORD" && body[2].is_word(&["in"]) && !wheres.is_empty() {
            let items = self.expr_full(&body[3..wheres[0]])?;
            if !items.is_empty() {
                let keeps = self.in_frame(&format!("{}.k", name), &body[1], &body[wheres[0] + 1..], 1)?;
                for it in &items {
                    for k in &keeps {
                        res.push(ex(Ex::Parallel { items: it.clone(), value: None, keep: Some(k.clone()) }));
                    }
                }
            }
        }
        let fe = top_positions(body, &["FOREACH"]);
        if !fe.is_empty() && fe[0] > 0 && fe[0] + 3 < n && body[fe[0] + 1].kind == "WORD" && body[fe[0] + 2].is_word(&["in"]) {
            let p = fe[0];
            let end = wheres.iter().copied().find(|&w| w > p).unwrap_or(n);
            let items = self.expr_full(&body[p + 3..end])?;
            if !items.is_empty() {
                let values = self.in_frame(&name, &body[p + 1], &body[..p], 0)?;
                let keeps: Vec<Option<E>> = if end < n {
                    self.in_frame(&format!("{}.k", name), &body[p + 1], &body[end + 1..], 1)?.into_iter().map(Some).collect()
                } else {
                    vec![None]
                };
                for it in &items {
                    for v in &values {
                        for k in &keeps {
                            res.push(ex(Ex::Parallel { items: it.clone(), value: Some(v.clone()), keep: k.clone() }));
                        }
                    }
                }
            }
        }
        Ok(res)
    }

    /// The values after "applied to": a, a and b, a, b and c ... The last one is read tightly.
    fn apply_args(&mut self, toks: &[Tok], i: usize, count: Option<usize>) -> Res<Vec<(Vec<E>, usize)>> {
        let mut res = Vec::new();
        if count.is_none() || count == Some(1) {
            for (a, j) in self.tight(toks, i)? {
                res.push((vec![a], j));
            }
        }
        if count.is_none() || count.unwrap() > 1 {
            for (a, j) in self.exprs(toks, i)? {
                if j < toks.len() && (toks[j].kind == "COMMA" || toks[j].kind == "AND") {
                    let nxt = if toks[j].kind == "COMMA" && j + 1 < toks.len() && toks[j + 1].kind == "AND" { j + 2 } else { j + 1 };
                    for (more, m) in self.apply_args(toks, nxt, count.map(|c| c - 1))? {
                        let mut v = vec![a.clone()];
                        v.extend(more);
                        res.push((v, m));
                    }
                }
            }
        }
        Ok(res)
    }

    /// "X of Y" is an entry of table X if X was made a table, or if no field or function uses that word.
    fn may_be_table(&self, name: &str) -> bool {
        if self.tables.contains(name) {
            return true;
        }
        !self.kinds.fields.contains_key(name) && !self.funcs.first_words(&self.file).contains(name)
    }

    /// What JSON text turns into: a book, a list of books, a table of numbers, a list of texts...
    fn type_spec(&self, toks: &[Tok], i: usize) -> Vec<(Spec, usize)> {
        if i >= toks.len() {
            return vec![];
        }
        let t = &toks[i];
        if t.kind == "LISTOF" {
            return self.type_spec(toks, i + 1).into_iter().map(|(s, j)| (Spec::List(Box::new(s)), j)).collect();
        }
        if t.is_word(&["table"]) && is_word(toks.get(i + 1), &["of"]) {
            return self.type_spec(toks, i + 2).into_iter().map(|(s, j)| (Spec::Table(Box::new(s)), j)).collect();
        }
        if t.kind == "WORD" {
            if let Some(s) = spec_word(&t.value) {
                return vec![(s, i + 1)];
            }
            let v = &t.value;
            let name = if v.ends_with('s') && self.kinds.by_name.contains_key(&v[..v.len() - 1]) { &v[..v.len() - 1] } else { v.as_str() };
            if let Some(k) = self.kinds.by_name.get(name) {
                return vec![(Spec::Kind(k.clone()), i + 1)];
            }
        }
        vec![]
    }

    /// a new book [with title "Dune", author "Frank Herbert" and year 1965]
    fn new_object(&mut self, kind: Kind, toks: &[Tok], i: usize) -> Res<Cands> {
        let mut res = vec![(ex(Ex::New(kind.clone(), vec![])), i)];
        if !is_word(toks.get(i), &["with"]) {
            return Ok(res);
        }
        res.extend(self.inits(&kind, toks, i + 1, vec![])?);
        Ok(res)
    }

    fn inits(&mut self, kind: &Kind, toks: &[Tok], j: usize, done: Vec<(String, E)>) -> Res<Cands> {
        let mut out = Vec::new();
        for (key, k) in self.kinds.match_field(toks, j) {
            if !kind.fields.contains(&key) || done.iter().any(|(d, _)| d == &key) {
                continue;
            }
            for (e, m) in self.exprs(toks, k)? {
                let mut now = done.clone();
                now.push((key.clone(), e));
                out.push((ex(Ex::New(kind.clone(), now.clone())), m));
                if m < toks.len() && (toks[m].kind == "COMMA" || toks[m].kind == "AND") {
                    let nxt = if toks[m].kind == "COMMA" && m + 1 < toks.len() && toks[m + 1].kind == "AND" { m + 2 } else { m + 1 };
                    out.extend(self.inits(kind, toks, nxt, now)?);
                }
            }
        }
        Ok(out)
    }

    fn postfixes(&mut self, a: &E, toks: &[Tok], j: usize) -> Res<Cands> {
        if j >= toks.len() {
            return Ok(vec![]);
        }
        let t = &toks[j];
        let k = t.kind.as_str();
        if matches!(a.k, Ex::Lambda { .. }) && k != "APPLY" {
            return Ok(vec![]); // endings after a function value belong to its body
        }
        if let Some(code) = k.strip_prefix("CUR_") {
            // 5 dollars, 19.99 euros
            let (name, digits) = self.lx.currencies[code].clone();
            return Ok(vec![(
                ex(Ex::ToMoney {
                    expr: a.clone(),
                    currency: code.to_string(),
                    name,
                    digits,
                    source: RefCell::new(String::new()),
                    cents: Cell::new(0),
                }),
                j + 1,
            )]);
        }
        if let Some(n) = postfix_builtin(k) {
            return Ok(vec![(builtin(n, vec![a.clone()]), j + 1)]);
        }
        if k == "ASHTML" {
            return Ok(vec![(builtin("html", vec![a.clone()]), j + 1)]);
        }
        if k == "FILLED" {
            return Ok(self.tight(toks, j + 1)?.into_iter().map(|(m, p)| (builtin("fill", vec![a.clone(), m]), p)).collect());
        }
        if k == "JOINED_TOGETHER" {
            return Ok(vec![(builtin("join", vec![a.clone(), text("")]), j + 1)]);
        }
        if k == "ASJSON" {
            return Ok(vec![(builtin("to_json", vec![a.clone()]), j + 1)]);
        }
        if k == "PADDED" || k == "PADDED_LEFT" {
            let name = if k == "PADDED" { "pad" } else { "pad_left" };
            return Ok(self.tight(toks, j + 1)?.into_iter().map(|(w, m)| (builtin(name, vec![a.clone(), w]), m)).collect());
        }
        if t.is_word(&["as"]) {
            return Ok(self.type_spec(toks, j + 1).into_iter().map(|(spec, m)| (ex(Ex::FromJson(a.clone(), spec, Cell::new(false))), m)).collect());
        }
        if t.is_word(&["repeated"]) {
            return Ok(self
                .exprs(toks, j + 1)?
                .into_iter()
                .filter(|(_, m)| *m < toks.len() && toks[*m].kind == "TIMES")
                .map(|(n, m)| (builtin("repeat_text", vec![a.clone(), n]), m + 1))
                .collect());
        }
        if k == "JOINED" {
            return Ok(self.primaries(toks, j + 1)?.into_iter().map(|(s, m)| (builtin("join", vec![a.clone(), s]), m)).collect());
        }
        if k == "DEFAULTING" {
            // the phone of ana defaulting to "none"
            return Ok(self.primaries(toks, j + 1)?.into_iter().map(|(s, m)| (builtin("or_else", vec![a.clone(), s]), m)).collect());
        }
        if k == "TIME_AFTER" || k == "TIME_BEFORE" {
            // 3 days after "2026-12-01"
            let w: Vec<&str> = t.value.split(' ').collect();
            let name = format!("{}s_{}", w[0].trim_end_matches('s'), w[1]);
            return Ok(self.tight(toks, j + 1)?.into_iter().map(|(d, m)| (builtin(&name, vec![d, a.clone()]), m)).collect());
        }
        let date_postfix = match k {
            "IN_ZONE" => Some("in_zone"),
            "DATE_FORMAT" => Some("date_format"),
            "DATE_READ" => Some("date_read"),
            _ => None,
        };
        if let Some(name) = date_postfix {
            return Ok(self.primaries(toks, j + 1)?.into_iter().map(|(s, m)| (builtin(name, vec![a.clone(), s]), m)).collect());
        }
        if t.is_word(&["in"]) && is_word(toks.get(j + 1), &["their.time"]) && is_word(toks.get(j + 2), &["zone"]) {
            return Ok(vec![(builtin("in_zone", vec![a.clone(), builtin("visitor_zone", vec![])]), j + 3)]);
        }
        if k == "SPLIT" {
            return Ok(self.primaries(toks, j + 1)?.into_iter().map(|(s, m)| (builtin("split", vec![a.clone(), s]), m)).collect());
        }
        if k == "APPLY" {
            let count = a.var().and_then(|v| self.arity.get(&(v.scope.clone(), v.func.clone(), v.name.clone())).copied());
            return Ok(self
                .apply_args(toks, j + 1, count)?
                .into_iter()
                .map(|(args, m)| (ex(Ex::Apply { func: a.clone(), args }), m))
                .collect());
        }
        let mut res = Vec::new();
        if t.is_word(&["with"]) && j + 1 < toks.len() && toks[j + 1].kind == "PATALL" {
            // line with every match of the pattern "x" replaced by "y"
            for (x, m) in self.exprs(toks, j + 2)? {
                if m < toks.len() && toks[m].kind == "REPLACED" {
                    for (y, p) in self.primaries(toks, m + 1)? {
                        res.push((builtin("pattern_replace", vec![a.clone(), x.clone(), y]), p));
                    }
                }
            }
        } else if t.is_word(&["with"]) {
            for (x, m) in self.exprs(toks, j + 1)? {
                if m < toks.len() && toks[m].kind == "REPLACED" {
                    for (y, p) in self.primaries(toks, m + 1)? {
                        res.push((builtin("replace", vec![a.clone(), x.clone(), y]), p));
                    }
                }
                if is_word(toks.get(m), &["decimals", "decimal"]) {
                    res.push((builtin("decimals", vec![a.clone(), x.clone()]), m + 1));
                }
            }
        }
        for sig in self.funcs.postfix(t) {
            for (args, m) in self.matches(&sig.pattern[1..], toks, j, vec![a.clone()], true)? {
                res.push((self.nav_call(sig.clone(), args, &sig.pattern[1..], &toks[j..m]), m));
            }
        }
        Ok(res)
    }

    fn key(tag: u8, toks: &[Tok], i: usize) -> (u8, usize, usize, usize) {
        (tag, toks.as_ptr() as usize, toks.len(), i)
    }

    /// The value right after "of": an atom, plus table lookups. Endings like "rounded" or
    /// "joined with" belong to the whole phrase, not to this value.
    fn tight(&mut self, toks: &[Tok], i: usize) -> Res<Cands> {
        let key = Self::key(b't', toks, i);
        if let Some(hit) = self.memo.get(&key) {
            return Ok(hit.clone());
        }
        let mut res = Vec::new();
        let mut todo: std::collections::VecDeque<(E, usize)> = self.atoms(toks, i)?.into();
        while let Some((a, j)) = todo.pop_front() {
            res.push((a.clone(), j));
            if let Ex::Var(v) = &a.k {
                if j < toks.len() && toks[j].is_word(&["of"]) && self.may_be_table(&v.name) {
                    for (k, m) in self.tight(toks, j + 1)? {
                        todo.push_back((lookup(a.clone(), k, false), m));
                    }
                }
            }
        }
        self.memo.insert(key, res.clone());
        Ok(res)
    }

    fn primaries(&mut self, toks: &[Tok], i: usize) -> Res<Cands> {
        let key = Self::key(b'p', toks, i);
        if let Some(hit) = self.memo.get(&key) {
            return Ok(hit.clone());
        }
        let mut res = Vec::new();
        let mut todo: std::collections::VecDeque<(E, usize)> = self.tight(toks, i)?.into();
        while let Some((a, j)) = todo.pop_front() {
            res.push((a.clone(), j));
            todo.extend(self.postfixes(&a, toks, j)?);
        }
        self.memo.insert(key, res.clone());
        Ok(res)
    }

    fn matches(&mut self, pattern: &[Pat], toks: &[Tok], i: usize, args: Vec<E>, tight_last: bool) -> Res<Vec<(Vec<E>, usize)>> {
        if pattern.is_empty() {
            return Ok(vec![(args, i)]);
        }
        match &pattern[0] {
            Pat::Lit { .. } => {
                if i < toks.len() && lit_match(&pattern[0], &toks[i]) {
                    return self.matches(&pattern[1..], toks, i + 1, args, tight_last);
                }
                Ok(vec![])
            }
            Pat::Param(_) => {
                let cands = if pattern.len() == 1 && tight_last { self.tight(toks, i)? } else { self.exprs(toks, i)? };
                let mut res = Vec::new();
                for (e, j) in cands {
                    let mut a = args.clone();
                    a.push(e);
                    res.extend(self.matches(&pattern[1..], toks, j, a, tight_last)?);
                }
                Ok(res)
            }
        }
    }

    /// All operand/operator chains starting at i: (operands, operators, end).
    #[allow(clippy::type_complexity)]
    fn seqs(&mut self, toks: &[Tok], i: usize) -> Res<Vec<(Vec<E>, Vec<(&'static str, u8, bool)>, usize)>> {
        let mut res = Vec::new();
        for (a, j) in self.primaries(toks, i)? {
            res.push((vec![a.clone()], vec![], j));
            if j < toks.len() {
                if let Some((op, prec)) = binop(&toks[j].kind) {
                    let sym = toks[j].sym;
                    for (more, ops, k) in self.seqs(toks, j + 1)? {
                        let mut o = vec![a.clone()];
                        o.extend(more);
                        let mut p = vec![(op, prec, sym)];
                        p.extend(ops);
                        res.push((o, p, k));
                    }
                }
            }
        }
        Ok(res)
    }

    /// All bracketings allowed by the precedence rules. Symbols (+ * /) follow school maths. Word
    /// operators of the same strength read left to right ("to the power of" reads right to left).
    /// Spoken English has no precedence between "plus" and "times", so "1 plus 2 times 3" keeps both
    /// bracketings and becomes an ambiguity error.
    fn trees(operands: &[E], ops: &[(&'static str, u8, bool)]) -> Vec<E> {
        type Tree = (E, Option<(u8, bool)>);
        fn build(i: usize, j: usize, operands: &[E], ops: &[(&'static str, u8, bool)], memo: &mut HashMap<(usize, usize), Vec<Tree>>) -> Vec<Tree> {
            if let Some(hit) = memo.get(&(i, j)) {
                return hit.clone();
            }
            if i == j {
                return vec![(operands[i].clone(), None)];
            }
            let constrained = |a: (u8, bool), b: (&str, u8, bool)| a.1 || b.2 || a.0 == b.1;
            let mut res = Vec::new();
            for k in i..j {
                let op = ops[k];
                let right_assoc = op.1 == 3;
                for (l, lt) in build(i, k, operands, ops, memo) {
                    if matches!(l.k, Ex::New(..) | Ex::Lambda { .. }) {
                        continue; // a new thing or a function is never a number
                    }
                    if let Some(lt) = lt {
                        if constrained(lt, op) && (if right_assoc { lt.0 <= op.1 } else { lt.0 < op.1 }) {
                            continue;
                        }
                    }
                    for (r, rt) in build(k + 1, j, operands, ops, memo) {
                        if matches!(r.k, Ex::New(..) | Ex::Lambda { .. }) {
                            continue;
                        }
                        if let Some(rt) = rt {
                            if constrained(rt, op) && (if right_assoc { rt.0 < op.1 } else { rt.0 <= op.1 }) {
                                continue;
                            }
                        }
                        res.push((bin(op.0, l.clone(), r), Some((op.1, op.2))));
                    }
                }
            }
            memo.insert((i, j), res.clone());
            res
        }
        let mut memo = HashMap::new();
        build(0, operands.len() - 1, operands, ops, &mut memo).into_iter().map(|(t, _)| t).collect()
    }

    fn exprs(&mut self, toks: &[Tok], i: usize) -> Res<Cands> {
        let key = Self::key(b'e', toks, i);
        if let Some(hit) = self.memo.get(&key) {
            return Ok(hit.clone());
        }
        let mut res = Vec::new();
        for (operands, ops, j) in self.seqs(toks, i)? {
            for t in Self::trees(&operands, &ops) {
                res.push((t, j));
            }
        }
        self.memo.insert(key, res.clone());
        Ok(res)
    }

    fn expr_full(&mut self, toks: &[Tok]) -> Res<Vec<E>> {
        Ok(self.exprs(toks, 0)?.into_iter().filter(|(_, j)| *j == toks.len()).map(|(e, _)| e).collect())
    }

    /// A way to write it, for words people use that the language reads otherwise: "the count of x" is a table named
    /// count ("add 1 to the count of word"), and without one it means something else.
    fn hint(&self, toks: &[Tok]) -> String {
        let joined = self.joined_in_fields(toks);
        if !joined.is_empty() {
            return joined;
        }
        let typo = self.misspelled(toks);
        if !typo.is_empty() {
            return typo;
        }
        for i in 0..toks.len().saturating_sub(2) {
            let t = &toks[i];
            let how = match t.value.as_str() {
                "count" => "To count the items of a list, write: the number of items in {0}.",
                "total" => "To add up a list, write: the sum of {0}.",
                _ => continue,
            };
            if t.kind == "WORD"
                && is_word(toks.get(i + 1), &["of"])
                && toks[i + 2].kind == "WORD"
                && !self.tables.contains(&t.value)
                && !self.lx.protected.contains(&t.value)
                && self.scope_of(&t.value).is_none()
            {
                return format!(" {}", how.replace("{0}", &toks[i + 2].text));
            }
        }
        String::new()
    }

    /// A kind or a field written almost like one the program has: "a new shrd", "with zon", "the zon of".
    fn misspelled(&self, toks: &[Tok]) -> String {
        let close = |word: &str, pool: Vec<String>| {
            let mut pool = pool;
            pool.sort();
            close_match(word, &pool, 0.7)
        };
        let one_word = || self.kinds.fields.keys().filter(|f| !f.contains('_')).cloned().collect::<Vec<_>>();
        for i in 0..toks.len().saturating_sub(1) {
            let (t, nxt) = (&toks[i], &toks[i + 1]);
            if is_word(Some(t), &["new"]) && nxt.kind == "WORD" && !self.kinds.by_name.contains_key(&nxt.value) && nxt.value != "id" {
                if let Some(c) = close(&nxt.value, self.kinds.by_name.keys().cloned().collect()) {
                    return format!(" There is no kind \"{}\". Did you mean \"{}\"?", nxt.text, c);
                }
            }
            if is_word(Some(t), &["new"]) && nxt.kind == "WORD" && is_word(toks.get(i + 2), &["with"]) {
                if let Some(kind) = self.kinds.by_name.get(&nxt.value) {
                    let mut start = i + 3;
                    let mut ends: Vec<usize> =
                        top_positions(toks, &["COMMA", "AND", "TO"]).into_iter().filter(|&p| p >= start).collect();
                    ends.push(toks.len());
                    for k in ends {
                        if start < toks.len() && toks[start].kind == "WORD" && self.kinds.match_field(toks, start).is_empty() {
                            let pool = kind.fields.iter().filter(|f| !f.contains('_')).cloned().collect();
                            if let Some(c) = close(&toks[start].value, pool) {
                                let shown = kind.field_display.get(&c).cloned().unwrap_or(c);
                                return format!(
                                    " A {} has no \"{}\". Did you mean \"{}\"?",
                                    kind.display, toks[start].text, shown
                                );
                            }
                        }
                        if k == toks.len() || toks[k].kind == "TO" {
                            break;
                        }
                        start = k + 1;
                    }
                }
            }
            if t.kind == "WORD"
                && is_word(Some(nxt), &["of"])
                && self.kinds.fields_first.get(&t.value).is_none_or(|v| v.is_empty())
                && !self.tables.contains(&t.value)
                && self.scope_of(&t.value).is_none()
            {
                if let Some(c) = close(&t.value, one_word()) {
                    return format!(" There is no field \"{}\". Did you mean \"{}\"?", t.text, self.kinds.display_of(&c));
                }
            }
        }
        String::new()
    }

    /// 'a new envelope with traceId "ZK-" and then n, tenant t': "and then" there joins everything before it, the
    /// new envelope included, so text for one field needs brackets.
    fn joined_in_fields(&self, toks: &[Tok]) -> String {
        let tops = top_positions(toks, &["COMMA", "AND", "CONCAT"]);
        let words = top_positions(toks, &["WORD"]);
        for i in 0..toks.len().saturating_sub(2) {
            if !(is_word(toks.get(i), &["new"])
                && toks[i + 1].kind == "WORD"
                && self.kinds.by_name.contains_key(&toks[i + 1].value)
                && is_word(toks.get(i + 2), &["with"])
                && words.contains(&i))
            {
                continue;
            }
            let Some(&c) = tops.iter().find(|&&c| c > i + 2 && toks[c].kind == "CONCAT") else { continue };
            let start = tops
                .iter()
                .copied()
                .filter(|&k| k > i + 2 && k < c && (toks[k].kind == "COMMA" || toks[k].kind == "AND"))
                .max()
                .unwrap_or(i + 2)
                + 1;
            let names = self.kinds.match_field(toks, start);
            let Some(&(_, j)) = names.first() else { continue };
            if j >= c {
                continue;
            }
            let field = toks[start..j].iter().map(|x| x.text.clone()).collect::<Vec<_>>().join(" ");
            return format!(
                " \"and then\" joins everything before it, the new {} too. To join text for the {}, put brackets around it: {} ({} and then ...).",
                toks[i + 1].text,
                field,
                field,
                show(&toks[j..c])
            );
        }
        String::new()
    }

    fn choose<T>(&self, cands: Vec<T>, what: &str, toks: &[Tok], render: impl Fn(&T) -> String, key: impl Fn(&T) -> String) -> Res<T> {
        let mut cands = unique(cands, key);
        if cands.is_empty() {
            return self.err(format!("I couldn't understand {}: \"{}\".{}", what, show(toks), self.hint(toks)));
        }
        if cands.len() > 1 {
            let readings: Vec<String> = cands.iter().map(render).collect();
            let mut e = EngError::new(ambiguity_text(&readings), self.line, &self.file);
            e.ambiguity = true;
            return Err(e);
        }
        Ok(cands.remove(0))
    }

    fn choose_e(&self, cands: Vec<E>, what: &str, toks: &[Tok]) -> Res<E> {
        self.choose(cands, what, toks, |e| en(e), |e| e.to_string())
    }

    fn one_expr(&mut self, toks: &[Tok], what: &str) -> Res<E> {
        let c = self.expr_full(toks)?;
        self.choose_e(c, what, toks)
    }

    // ── conditions ──

    fn conds(&mut self, toks: &[Tok]) -> Res<Vec<E>> {
        Ok(ustr(self.cond_or(toks)?))
    }

    fn flatten(op: &str, l: E, r: E) -> E {
        let mut args = vec![l];
        match &r.k {
            Ex::Logic(o, xs) if o == op => args.extend(xs.iter().cloned()),
            _ => args.push(r.clone()),
        }
        logic(op, args)
    }

    fn cond_or(&mut self, toks: &[Tok]) -> Res<Vec<E>> {
        let mut res = self.cond_and(toks)?;
        for k in top_positions(toks, &["OR"]) {
            for l in self.cond_and(&toks[..k])? {
                for r in self.cond_or(&toks[k + 1..])? {
                    res.push(Self::flatten("or", l.clone(), r));
                }
            }
        }
        Ok(res)
    }

    fn cond_and(&mut self, toks: &[Tok]) -> Res<Vec<E>> {
        let mut res = self.cond_atom(toks)?;
        for k in top_positions(toks, &["AND"]) {
            for l in self.cond_atom(&toks[..k])? {
                for r in self.cond_and(&toks[k + 1..])? {
                    res.push(Self::flatten("and", l.clone(), r));
                }
            }
        }
        Ok(res)
    }

    fn cond_atom(&mut self, toks: &[Tok]) -> Res<Vec<E>> {
        if toks.is_empty() {
            return Ok(vec![]);
        }
        if toks[0].kind == "NOT" {
            return Ok(self.cond_atom(&toks[1..])?.into_iter().map(|c| logic("not", vec![c])).collect());
        }
        let mut res = Vec::new();
        let last = toks[toks.len() - 1].kind.clone();
        let head = &toks[..toks.len() - 1];
        if last == "KNOWN" || last == "UNKNOWN" {
            for e in self.expr_full(head)? {
                if let Ex::Lookup { table, key, .. } = &e.k {
                    let known = builtin("known", vec![table.clone(), key.clone()]);
                    res.push(if last == "KNOWN" { known } else { logic("not", vec![known]) });
                }
            }
        }
        if last == "ISNUMBER" || last == "ISNOTNUMBER" {
            for e in self.expr_full(head)? {
                let test = builtin("is_number", vec![e]);
                res.push(if last == "ISNUMBER" { test } else { logic("not", vec![test]) });
            }
        }
        if last == "ISNOTHING" || last == "ISSOMETHING" {
            for e in self.expr_full(head)? {
                res.push(cmp(if last == "ISNOTHING" { "==" } else { "!=" }, e, ex(Ex::Nothing)));
            }
        }
        if last == "EXISTS" && toks[0].is_word(&["file"]) {
            for p in self.expr_full(sl(toks, 1, toks.len() - 1))? {
                res.push(builtin("file_exists", vec![p]));
            }
        }
        let cmps = top_positions(toks, &CMPOPS);
        for &k in &cmps {
            let op = cmpop(&toks[k].kind).unwrap();
            // "pet is a dog": the articles are gone, so a kind's name after "is" checks the kind
            let last_word = k + 2 == toks.len() && (toks[k].kind == "IS" || toks[k].kind == "NE") && toks[k + 1].kind == "WORD";
            let kind = if last_word { self.kinds.by_name.get(&toks[k + 1].value).cloned() } else { None };
            let adjs: Vec<Sig> = if last_word { self.adjectives.get(&toks[k + 1].value).cloned().unwrap_or_default() } else { vec![] }; // "n is even"
            let ls = self.expr_full(&toks[..k])?;
            for l in ls {
                let mut tests: Vec<E> = Vec::new();
                if let Some(kd) = &kind {
                    tests.push(ex(Ex::IsKind(l.clone(), kd.clone())));
                }
                for sig in &adjs {
                    tests.push(call(sig.clone(), vec![l.clone()]));
                }
                // "their shards are empty": a text, list or table of length 0, unless the program says what empty is
                if last_word && toks[k + 1].value == "empty" && kind.is_none() && adjs.is_empty() {
                    tests.push(cmp("==", builtin("length", vec![l.clone()]), num(0)));
                }
                let any = !tests.is_empty();
                for test in tests {
                    res.push(if toks[k].kind == "IS" { test } else { logic("not", vec![test]) });
                }
                for r in self.expr_full(&toks[k + 1..])? {
                    if any && matches!(r.k, Ex::Text(_)) {
                        continue;
                    }
                    res.push(cmp(op, l.clone(), r));
                }
            }
        }
        if cmps.is_empty() && !["KNOWN", "UNKNOWN", "ISNUMBER", "ISNOTNUMBER", "EXISTS", "ISNOTHING", "ISSOMETHING"].contains(&last.as_str()) {
            res.extend(self.expr_full(toks)?); // a yes/no value on its own: "if ready"
        }
        Ok(res)
    }

    fn one_cond(&mut self, toks: &[Tok]) -> Res<E> {
        let cands = self.conds(toks)?;
        if cands.is_empty() {
            let hint = self.hint(toks);
            if !hint.is_empty() {
                return self.err(format!("I couldn't understand the condition \"{}\".{}", show(toks), hint));
            }
            return self.err(format!(
                "I couldn't understand the condition \"{}\". Try something like: if the score is more than 50.",
                show(toks)
            ));
        }
        if cands.len() > 1 {
            let readings: Vec<String> = cands.iter().map(|c| en(c)).collect();
            let mut e = EngError::new(ambiguity_text(&readings), self.line, &self.file);
            e.ambiguity = true;
            return Err(e);
        }
        Ok(cands[0].clone())
    }

    /// What a "when someone sends ..." rule waits for.
    /// every 5 minutes, … / every day at 03:00, … / at 03:00 every day, … / every monday at 09:00, …
    fn schedule(&mut self, toks: &[Tok]) -> Res<Node> {
        let how = "Write it like: every 5 minutes, … or: every day at 03:00, … or: every monday at 09:00, … (times are UTC).";
        let cut = toks.iter().position(|t| t.kind == "COMMA").unwrap_or(toks.len());
        let mut head = &toks[..cut];
        let mut at = String::new();
        if head[0].is_word(&["at"]) {
            at = head[1].value.clone();
            head = &head[2..];
        } else if head.len() > 2 && head[head.len() - 2].is_word(&["at"]) {
            if head[head.len() - 1].kind != "STR" {
                return self.err(how);
            }
            at = head[head.len() - 1].value.clone();
            head = &head[..head.len() - 2];
        }
        if !at.is_empty() && !is_time_of_day(&at) {
            return self.err(format!("\"{}\" is not a time of day. {}", at, how));
        }
        let mut words = &head[1..];
        let mut n = 1;
        if !words.is_empty() && words[0].kind == "NUM" {
            n = words[0].num;
            words = &words[1..];
            if n < 1 {
                return self.err(format!("Every {} … is not a schedule: the number must be at least 1. {}", n, how));
            }
        }
        let mut unit = if words.len() == 1 && words[0].kind == "WORD" { Some(words[0].value.to_lowercase()) } else { None };
        if let Some(u) = &unit {
            if u.ends_with('s') && period_seconds(&u[..u.len() - 1]).is_some() {
                unit = Some(u[..u.len() - 1].to_string());
            }
        }
        let unit = match unit {
            Some(u) if period_seconds(&u).is_some() || (WEEKDAYS.contains(&u.as_str()) && n == 1) => u,
            _ => return self.err(how),
        };
        if !at.is_empty() && !WEEKDAYS.contains(&unit.as_str()) && unit != "day" {
            return self.err(format!("A time of day goes with every day or a day of the week, not every {}. {}", unit, how));
        }
        let cond = builtin("every", vec![num(n), text(&unit), text(&at)]);
        let body = if cut == toks.len() { vec![] } else { vec![self.inline(strip_commas(&toks[cut + 1..]))?] };
        Ok(Node::Stmt(self.at(St::Handler { cond, body: RefCell::new(body) })))
    }

    fn message_cond(&mut self, toks: &[Tok]) -> Res<E> {
        let kinds: Vec<&str> = toks.iter().map(|t| t.kind.as_str()).collect();
        if kinds == ["ANYTHING"] || kinds == ["MSG"] {
            return Ok(ex(Ex::Truth));
        }
        if kinds == ["WORD"] && toks[0].value == "number" {
            return Ok(ex(Ex::IsNum));
        }
        let mut toks = toks;
        if !toks.is_empty() && (toks[0].kind == "ANYTHING" || toks[0].kind == "MSG") {
            toks = &toks[1..];
        }
        let tests = |op: &str, texts: Vec<E>| -> E {
            let t: Vec<E> = texts.into_iter().map(|x| cmp(op, ex(Ex::Msg), x)).collect();
            if t.len() == 1 {
                t[0].clone()
            } else {
                logic("or", t)
            }
        };
        if !toks.is_empty() && (toks[0].kind == "CONTAINS" || toks[0].kind == "STARTS") {
            let op = cmpop(&toks[0].kind).unwrap();
            let (texts, j) = self.item_list(toks, 1)?;
            if j == toks.len() && !texts.is_empty() && texts.iter().all(|x| matches!(x.k, Ex::Text(_))) {
                return Ok(tests(op, texts));
            }
        } else if !toks.is_empty() && toks[0].kind == "STR" {
            let (texts, j) = self.item_list(toks, 0)?;
            if j == toks.len() && texts.iter().all(|x| matches!(x.k, Ex::Text(_))) {
                return Ok(tests("~=", texts));
            }
        }
        self.err("I don't understand which messages this rule is for. For example: when someone sends \"/start\", when someone sends a number, when someone sends a message that contains \"price\", when someone sends anything else.")
    }

    // ── values and targets ──

    fn print_args(&mut self, toks: &[Tok], i: usize) -> Res<Vec<(Vec<E>, usize)>> {
        let mut res = Vec::new();
        for (e, j) in self.exprs(toks, i)? {
            res.push((vec![e.clone()], j));
            if j < toks.len() && toks[j].kind == "CONCAT" {
                for (more, k) in self.print_args(toks, j + 1)? {
                    let mut v = vec![e.clone()];
                    v.extend(more);
                    res.push((v, k));
                }
                // the last part may be a whole phrase: ... and then the title of b for every b in books
                for w in self.whole_values(&toks[j + 1..])? {
                    res.push((vec![e.clone(), w], toks.len()));
                }
            }
        }
        Ok(res)
    }

    /// Expressions that take a whole phrase: every X in L where ..., E for every X in L,
    /// X in L with the largest K.
    fn whole_values(&mut self, toks: &[Tok]) -> Res<Vec<E>> {
        if toks.last().is_some_and(|t| t.kind == "PARALLEL") {
            return self.parallel_values(toks);
        }
        if toks.last().is_some_and(|t| t.kind == "BACKGROUND") {
            return self.background_values(toks);
        }
        let mut res = Vec::new();
        let n = toks.len();
        if n >= 8 && toks[0].is_word(&["binary"]) && toks[1].is_word(&["integer", "decimal"])
            && toks[3].is_word(&["at"]) && toks[6].kind == "WORD" && toks[7].kind == "STR"
            && !toks[7].value.contains('\0')
            && self.scope_of(&toks[6].value).is_some()
        {
            let read = n == 8 && toks[5].kind == "FROM";
            let write = n >= 10 && toks[5].is_word(&["in"]) && toks[8].is_word(&["with"]);
            if read || write {
                let kind = if toks[1].is_word(&["integer"]) { "int" } else { "float" };
                let name = format!("buffer_{}_{}", if read { "read" } else { "write" }, kind);
                for width in self.expr_full(&toks[2..3])? {
                    for i in self.expr_full(&toks[4..5])? {
                        for order in self.expr_full(&toks[7..8])? {
                            let args = vec![self.make_var(&toks[6].value), width.clone(), i.clone(), order];
                            if read {
                                res.push(builtin(&name, args));
                            } else {
                                for v in self.expr_full(&toks[9..])? {
                                    let mut a = args.clone();
                                    a.push(v);
                                    res.push(builtin(&name, a));
                                }
                            }
                        }
                    }
                }
            }
        }

        if n >= 3 && std::env::var("PLAIN_EXPERIMENTAL_SOCKETS").as_deref() == Ok("1")
            && toks[0].is_word(&["socket"]) {
            let op = toks[1].value.as_str();
            let arity = match op {
                "listen" | "udp" | "port" | "peer" | "close" => 1,
                "connect" | "accept" => 2,
                "send" | "receive" => 3,
                "datagram" => 4,
                _ => 0,
            };
            if arity != 0 {
                let chunks = split_top(&toks[2..], &["COMMA"]);
                if chunks.len() != arity {
                    return self.err(format!("Socket {op} needs {arity} arguments."));
                }
                let args = chunks.into_iter().map(|chunk| self.one_expr(chunk, "the socket argument")).collect::<Res<Vec<_>>>()?;
                return Ok(vec![builtin(&format!("sock_{op}"), args)]);
            }
        }

        if n >= 11 && toks[0].is_word(&["c"]) && toks[1].is_word(&["packet"])
            && toks[2].kind == "STR" && toks[3].kind == "FROM" && toks[4].kind == "STR"
            && toks[5].is_word(&["with"])
        {
            let symbol = &toks[2].value;
            let library = &toks[4].value;
            let ident = |s: &str| !s.is_empty() && s.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_');
            if !symbol.strip_prefix("plain_packet_").is_some_and(ident)
                || symbol.ends_with("_release") || !ident(library)
            {
                return self.err("A C packet needs a plain_packet_ function name and a simple library name.");
            }
            for (mut args, end) in self.apply_args(toks, 6, Some(3))? {
                if end == n {
                    args.rotate_right(1);
                    args.extend([ex(Ex::Text(symbol.clone())), ex(Ex::Text(library.clone()))]);
                    res.push(builtin("c_packet", args));
                }
            }
        }
        // Byte operations are whole phrases, not reserved words.
        if n >= 5 && toks.iter().zip(["byte", "buffer", "of", "size"]).all(|(t, w)| t.is_word(&[w])) {
            for size in self.expr_full(&toks[4..])? {
                res.push(builtin("buffer_new", vec![size]));
            }
        }
        if (n == 4 || n == 6) && toks[n - 2].is_word(&["of"]) && toks[n - 1].kind == "WORD"
            && self.scope_of(&toks[n - 1].value).is_some()
        {
            if n == 4 && toks[0].is_word(&["byte"]) {
                for i in self.expr_full(&toks[1..2])? {
                    res.push(builtin("buffer_get", vec![self.make_var(&toks[n - 1].value), i]));
                }
            }
            if n == 6 && toks[0].is_word(&["bytes"]) && toks[2].kind == "TO" {
                for a in self.expr_full(&toks[1..2])? {
                    for b in self.expr_full(&toks[3..4])? {
                        res.push(builtin("buffer_slice", vec![self.make_var(&toks[n - 1].value), a.clone(), b]));
                    }
                }
            }
        }
        let wheres = top_positions(toks, &["WHERE"]);
        // every book in the books where the year of book is more than 1960
        if n > 5 && toks[0].is_word(&["every", "each"]) && toks[1].kind == "WORD" && toks[2].is_word(&["in"]) && !wheres.is_empty() {
            let w = wheres[0];
            let items = self.expr_full(sl(toks, 3, w))?;
            if !items.is_empty() {
                let var = self.define(&toks[1]);
                for it in &items {
                    for c in self.conds(from(toks, w + 1))? {
                        res.push(ex(Ex::Comprehension { var: var.clone(), items: it.clone(), expr: None, cond: Some(c) }));
                    }
                }
            }
        }
        // the title of book for every book in the books [where ...]
        let fe = top_positions(toks, &["FOREACH"]);
        if !fe.is_empty() && fe[0] > 0 && fe[0] + 3 < n && toks[fe[0] + 1].kind == "WORD" && toks[fe[0] + 2].is_word(&["in"]) {
            let p = fe[0];
            let end = wheres.iter().copied().find(|&w| w > p).unwrap_or(n);
            let items = self.expr_full(sl(toks, p + 3, end))?;
            if !items.is_empty() {
                let var = self.define(&toks[p + 1]);
                let conds: Vec<Option<E>> = if end < n { self.conds(from(toks, end + 1))?.into_iter().map(Some).collect() } else { vec![None] };
                for it in &items {
                    for e in self.expr_full(&toks[..p])? {
                        for c in &conds {
                            res.push(ex(Ex::Comprehension { var: var.clone(), items: it.clone(), expr: Some(e.clone()), cond: c.clone() }));
                        }
                    }
                }
            }
        }
        // the book in the books with the largest year
        if n > 5 && toks[0].kind == "WORD" && toks[1].is_word(&["in"]) {
            for p in 3..n - 2 {
                if toks[p].is_word(&["with"]) && toks[p + 1].kind == "WORD" {
                    if let Some(&(_, largest)) = BEST.iter().find(|(w, _)| *w == toks[p + 1].value) {
                        let items = self.expr_full(sl(toks, 2, p))?;
                        if !items.is_empty() {
                            let var = self.define(&toks[0]);
                            for it in &items {
                                for k in self.key_of(&var, &toks[p + 2..])? {
                                    res.push(ex(Ex::BestBy { var: var.clone(), items: it.clone(), key: k, largest }));
                                }
                            }
                        }
                    }
                }
            }
        }
        Ok(res)
    }

    /// A sort key: a field name ("by year") or an expression about the item ("by the length of each").
    fn key_of(&mut self, var: &E, toks: &[Tok]) -> Res<Vec<E>> {
        let fields: Vec<String> = self.kinds.match_field(toks, 0).into_iter().filter(|(_, j)| *j == toks.len()).map(|(k, _)| k).collect();
        if !fields.is_empty() {
            let display = toks.iter().map(|t| t.text.clone()).collect::<Vec<_>>().join(" ");
            return Ok(vec![field(var.clone(), &fields[0], &display)]);
        }
        self.expr_full(toks)
    }

    fn value_cands(&mut self, toks: &[Tok]) -> Res<Vec<E>> {
        let mut cands: Vec<E> = self
            .print_args(toks, 0)?
            .into_iter()
            .filter(|(_, j)| *j == toks.len())
            .map(|(parts, _)| if parts.len() == 1 { parts[0].clone() } else { ex(Ex::Concat(parts)) })
            .collect();
        cands.extend(self.whole_values(toks)?);
        let items = split_top(toks, &["COMMA", "AND"]);
        if items.len() > 1 && items.iter().all(|it| !it.is_empty()) {
            let mut parsed = Vec::new();
            for it in &items {
                parsed.push(ustr(self.expr_full(it)?));
            }
            if parsed.iter().all(|p| p.len() == 1) {
                cands.push(ex(Ex::ListLit(parsed.into_iter().map(|p| p[0].clone()).collect())));
            }
        }
        let last = toks[toks.len() - 1].kind.as_str();
        if !top_positions(toks, &CMPOPS).is_empty()
            || ["KNOWN", "UNKNOWN", "ISNUMBER", "ISNOTNUMBER", "EXISTS", "ISNOTHING", "ISSOMETHING"].contains(&last)
        {
            for c in self.conds(toks)? {
                if !matches!(c.k, Ex::Num(_) | Ex::Dec(_) | Ex::Text(_) | Ex::Var(_)) {
                    cands.push(c);
                }
            }
        }
        Ok(cands)
    }

    fn value(&mut self, toks: &[Tok]) -> Res<E> {
        if toks.is_empty() {
            return self.err("Something is missing after the name: what should it be?");
        }
        let c = self.value_cands(toks)?;
        self.choose_e(c, "the value", toks)
    }

    /// What can be set: a name, item N of a list, or an entry of a table.
    fn targets(&mut self, toks: &[Tok]) -> Res<Vec<Target>> {
        let mut res = Vec::new();
        if toks.len() == 1 && toks[0].kind == "WORD" && toks[0].value.contains('.') && !toks[0].value.starts_with(USER) {
            let (base, fld) = toks[0].value.split_once('.').unwrap();
            if self.scope_of(base).is_some() && self.kinds.fields.contains_key(fld) {
                return Ok(vec![Target::Field(field(self.make_var(base), fld, &fld.replace('_', " ")))]);
            }
        }
        if toks.len() > 1
            && toks.iter().all(|t| t.kind == "WORD" && !t.value.contains('.') && !["of", "in", "with"].contains(&t.value.as_str()))
            && !(INDEX_WORDS.contains(&toks[0].value.as_str())
                || SLICE_WORDS.contains(&toks[0].value.as_str())
                || ["first", "last", "file", "new", "every", "each"].contains(&toks[0].value.as_str()))
        {
            let value = toks.iter().map(|t| t.value.clone()).collect::<Vec<_>>().join(" ");
            let text = toks.iter().map(|t| t.text.clone()).collect::<Vec<_>>().join(" ");
            res.push(Target::Var(Tok::word(&value, &text)));
        }
        if toks.len() == 1 && nameable(toks.first()) {
            res.push(Target::Var(Tok::word(&toks[0].value, &toks[0].text)));
        }
        if toks.len() == 1 && (toks[0].kind == "WORD" || toks[0].kind == "IT") {
            let mut t = toks[0].clone();
            if t.kind == "IT" {
                match self.last_var.clone() {
                    None => return self.err("I don't know what \"it\" means here. Nothing has been set yet."),
                    Some(v) => {
                        let display = self.make_var(&v).var().unwrap().display.clone();
                        t = Tok::word(&v, &display);
                    }
                }
            }
            res.push(Target::Var(t));
        }
        if !toks.is_empty()
            && toks[0].kind == "WORD"
            && toks.len() > 2
            && toks[1].is_word(&["of"])
            && !["item", "letter", "character", "first", "last", "file"].contains(&toks[0].value.as_str())
            && self.may_be_table(&toks[0].value)
        {
            for key in self.expr_full(&toks[2..])? {
                res.push(Target::Key(toks[0].clone(), key));
            }
        }
        if !toks.is_empty() && toks[0].kind == "WORD" && !self.kinds.match_field(toks, 0).is_empty() {
            for e in self.expr_full(toks)? {
                if matches!(e.k, Ex::Field { .. }) {
                    res.push(Target::Field(e));
                }
            }
        }
        if !toks.is_empty() && toks[0].is_word(&["item", "letter", "character", "first", "last"]) {
            for e in self.expr_full(toks)? {
                if matches!(e.k, Ex::Index { .. }) {
                    res.push(Target::Index(e));
                }
            }
        }
        Ok(res)
    }

    /// Turn a chosen target into statements; a new table is created on first use.
    fn make_target(&mut self, target: Target, value_stmt: impl FnOnce(&Self, E) -> S) -> S {
        match target {
            Target::Var(tok) => {
                let v = self.define(&tok);
                value_stmt(self, v)
            }
            Target::Index(e) | Target::Field(e) => value_stmt(self, e),
            Target::Key(tok, key) => {
                self.tables.insert(tok.value.clone());
                let table = if self.scope_of(&tok.value).is_none() {
                    // a new table: every name starts out empty, so the first entry just goes in
                    self.define(&tok)
                } else {
                    self.make_var(&tok.value)
                };
                value_stmt(self, lookup(table, key, false))
            }
        }
    }

    // ── statements ──

    fn inline(&mut self, toks: &[Tok]) -> Res<S> {
        self.inline_with_origins(toks, None)
    }

    fn inline_with_origins(&mut self, toks: &[Tok], origins: Option<&SentenceOrigins<'_>>) -> Res<S> {
        match self.sentence_with_origins(toks, origins)? {
            Node::Stmt(s) => Ok(s),
            _ => self.err(format!("I couldn't understand this sentence: \"{}\".", show(toks))),
        }
    }

    /// Parse one sentence. Returns a statement, a block header, End or a marker.
    fn sentence(&mut self, toks: &[Tok]) -> Res<Node> {
        self.sentence_with_origins(toks, None)
    }

    fn authored_if(&self, cond: E, statements: Vec<S>, window: &[Tok],
                   origins: Option<&SentenceOrigins<'_>>) -> S {
        let authored_if = origins.filter(|source| source.legacy)
            .and_then(|source| source.authored_span(window.first()?, window.last()?));
        Rc::new(Stmt { line: self.line, file: self.file.clone(), authored_if: authored_if.map(Box::new),
                       k: St::If { cond, then: body(statements), else_: RefCell::new(None) } })
    }

    fn sentence_with_origins(&mut self, toks: &[Tok], origins: Option<&SentenceOrigins<'_>>) -> Res<Node> {
        self.memo.clear();
        if toks.is_empty() {
            return Ok(Node::Empty);
        }
        let visitor: Vec<Tok>;
        let toks = if self.app.is_some() && toks.iter().any(|t| t.kind == "NAME" && t.value == "their name") {
            // in an app, "their name" is what a visitor typed, not a bot user's name
            visitor = toks
                .iter()
                .map(|t| {
                    if t.kind == "NAME" && t.value == "their name" {
                        Tok { kind: "WORD".into(), value: format!("{}name", USER), ..t.clone() }
                    } else {
                        t.clone()
                    }
                })
                .collect();
            &visitor[..]
        } else {
            toks
        };
        let k = toks[0].kind.as_str();
        let n = toks.len();
        if k == "END" && n == 1 {
            return Ok(Node::End);
        }
        if n >= 3 && toks[0].is_word(&["app", "site"]) && toks[1].is_word(&["uses"]) && toks[2].is_word(&["https"]) {
            if n != 9 || !toks[3].is_word(&["with"]) || !toks[4].is_word(&["certificate"])
                || toks[5].kind != "STR" || toks[6].kind != "AND" || !toks[7].is_word(&["key"]) || toks[8].kind != "STR"
            {
                return self.err("Write it like: the app uses HTTPS with the certificate \"cert.pem\" and the key \"key.pem\".");
            }
            return Ok(Node::Stmt(self.at(St::Eval(builtin("https", vec![text(&toks[5].value), text(&toks[8].value)])))));
        }
        if self.app.is_some() {
            // an app: screens, taps, parts and the app as a whole
            if let Some(node) = self.app_sentence(toks)? {
                return Ok(node);
            }
            if k == "PRINT" && shows_a_part(&self.raw_text) {
                return match shown_part(&self.raw_text) {
                    Some((a, what)) => self.err(format!(
                        "I don't know how to show {} {}. The parts of a screen are: {}.", a, what, PIECE_LIST)),
                    None => self.err(format!("I don't know how to show that. The parts of a screen are: {}.", PIECE_LIST)),
                };
            }
        }
        if k == "WORD"
            && n > 1
            && (toks[0].value == "every"
                || (toks[0].value == "at" && toks[1].kind == "STR" && is_time_of_day(&toks[1].value) && is_word(toks.get(2), &["every"])))
        {
            return self.schedule(toks);
        }
        if k == "ON_OPEN" || k == "ON_POST" {
            // when someone opens "/notes"
            let commas = top_positions(toks, &["COMMA"]);
            let end = commas.first().copied().unwrap_or(n);
            if end < 2 || toks[1].kind != "STR" || !toks[1].value.starts_with('/')
                || (end > 2 && (k != "ON_POST" || !toks[2].is_word(&["verifying"])))
            {
                return self.err("Write it like: when someone opens \"/notes\", or: when someone posts to \"/notes/add\".");
            }
            let mut args = vec![text(if k == "ON_OPEN" { "GET" } else { "POST" }), text(&toks[1].value)];
            if end > 2 {
                if end < 8 || !toks[3].is_word(&["signature"]) || !toks[4].is_word(&["in"])
                    || toks[5].kind != "STR" || toks[5].value.is_empty()
                    || !toks[5].value.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'-')
                    || !toks[6].is_word(&["with"])
                {
                    return self.err("Write a signed POST like: when someone posts to \"/hooks\" verifying the signature in \"X-Signature\" with key.");
                }
                args.push(text(&toks[5].value));
                args.push(self.one_expr(&toks[7..end], "the signature key")?);
            }
            let cond = builtin("web_is", args);
            let body = if commas.is_empty() { vec![] } else { vec![self.inline(strip_commas(&toks[end + 1..]))?] };
            return Ok(Node::Stmt(self.at(St::Handler { cond, body: RefCell::new(body) })));
        }
        if k == "ON_MESSAGE" {
            let cut = (0..n).find(|&i| toks[i].kind == "COMMA" && !(i + 1 < n && toks[i + 1].kind == "STR"));
            let cond = self.message_cond(sl(toks, 1, cut.unwrap_or(n)))?;
            let body = match cut {
                None => vec![],
                Some(c) => vec![self.inline(strip_commas(&toks[c + 1..]))?],
            };
            return Ok(Node::Stmt(self.at(St::Handler { cond, body: RefCell::new(body) })));
        }
        if k == "OTHERWISE" {
            let rest = strip_commas(&toks[1..]);
            if rest.is_empty() {
                return Ok(Node::Else(None));
            }
            // Preserve the physical child without adding legacy points.
            let statements = origins.map(|source| SentenceOrigins { legacy: false, ..*source });
            return Ok(Node::Else(Some(self.inline_with_origins(rest, statements.as_ref())?)));
        }
        if k == "TRY" && n == 1 {
            let statement = self.at(St::Try { body: body(vec![]), handler: RefCell::new(None) });
            // Only the physical block opener; TRY_TO and AS_ONE share the AST shape.
            if let Some(span) = origins.and_then(|o| o.authored_span(toks.first()?, toks.last()?)) {
                crate::core::return_sites::record(&statement, span);
            }
            return Ok(Node::Stmt(statement));
        }
        if k == "TRY_TO" {
            let pos = toks.iter().position(|t| t.kind == "ON_ERROR");
            let mut b = sl(toks, 1, pos.unwrap_or(n));
            while !b.is_empty() && (b[b.len() - 1].kind == "COMMA" || b[b.len() - 1].kind == "AND") {
                b = &b[..b.len() - 1];
            }
            // Only existing authored statement roles in the physical child
            // slices. Don't mark the wrapper or add legacy IF/RETURN points.
            let statements = origins.map(|source| SentenceOrigins { legacy: false, ..*source });
            let handler = match pos {
                Some(p) => Some(vec![self.inline_with_origins(strip_commas(&toks[p + 1..]), statements.as_ref())?]),
                None => None,
            };
            let first = self.inline_with_origins(strip_commas(b), statements.as_ref())?;
            return Ok(Node::Stmt(self.at(St::Try { body: body(vec![first]), handler: RefCell::new(handler) })));
        }
        if k == "ON_ERROR" {
            let rest = strip_commas(&toks[1..]);
            if rest.len() == 3 && rest[1].is_word(&["as"]) && rest[2].kind == "WORD" && !rest[2].value.contains('.') {
                let Some(kind) = self.kinds.by_name.get(&rest[0].value) else {
                    return self.err("A typed error handler needs a declared kind.");
                };
                let expr = builtin("catch_record", vec![text(&kind.name)]);
                let target = self.define(&rest[2]);
                return Ok(Node::OnError(Some(self.at(St::Assign { target, expr }))));
            }
            if rest.is_empty() {
                return Ok(Node::OnError(None));
            }
            let statements = origins.map(|source| SentenceOrigins { legacy: false, ..*source });
            return Ok(Node::OnError(Some(self.inline_with_origins(rest, statements.as_ref())?)));
        }
        if k == "FAIL" {
            if toks.len() >= 4 && toks[1].kind == "STR" && toks[2].is_word(&["carrying"]) {
                let value = self.one_expr(&toks[3..], "the error payload")?;
                let expr = builtin("raise_record", vec![text(&toks[1].value), value]);
                return Ok(Node::Stmt(self.at(St::Eval(expr))));
            }
            let authored = origins.and_then(|o| o.authored_span(toks.first()?, toks.last()?));
            let mut kind = String::new();
            let mut toks = toks;
            if toks.len() > 3 && toks[toks.len() - 2].is_word(&["as"]) && toks[toks.len() - 1].kind == "STR" {
                // fail with "..." as "payment"
                kind = toks[toks.len() - 1].value.clone();
                toks = &toks[..toks.len() - 2];
            }
            let n = toks.len();
            let c: Vec<Vec<E>> = self.print_args(toks, 1)?.into_iter().filter(|(_, j)| *j == n).map(|(p, _)| p).collect();
            let parts = self.choose(c, "the error message", &toks[1..], |ps| join_str(ps), |ps| join_str(ps))?;
            let statement = self.at(St::Fail(parts, kind));
            if let Some(span) = authored {
                crate::core::return_sites::record(&statement, span);
            }
            return Ok(Node::Stmt(statement));
        }
        if k == "IF" || k == "WHILE" {
            let cut = top_positions(toks, &["COMMA", "THEN"]).first().copied();
            let make = |p: &Self, cond: E, b: Vec<S>, end: usize| -> S {
                if k == "IF" {
                    p.authored_if(cond, b, &toks[..end], origins)
                } else {
                    let statement = p.at(St::While { cond, body: body(b) });
                    if let Some(span) = origins.and_then(|o| o.authored_span(toks.first()?, toks.get(end.checked_sub(1)?)?)) {
                        use crate::core::return_sites::{record_loop, LoopRole};
                        record_loop(&statement, span, LoopRole::While);
                    }
                    statement
                }
            };
            return Ok(Node::Stmt(match cut {
                None => {
                    let cond = self.one_cond(&toks[1..])?;
                    make(self, cond, vec![], toks.len())
                }
                Some(c) => {
                    let cond = self.one_cond(sl(toks, 1, c))?;
                    let b = self.inline_with_origins(strip_commas(&toks[c + 1..]), origins)?;
                    make(self, cond, vec![b], c)
                }
            }));
        }
        if k == "FOREACH" {
            let statement = self.for_each(toks, origins)?;
            // Use the selected authored collection/range header. The same
            // top-level comma as in for_each separates any inline body.
            if matches!(statement.k, St::ForEach { .. } | St::ForRange { .. }) {
                if let Some(span) = origins.and_then(|o| {
                    let cut = top_positions(toks, &["COMMA"]).first().copied().unwrap_or(toks.len());
                    o.authored_span(toks.first()?, toks.get(cut.checked_sub(1)?)?)
                }) {
                    crate::core::return_sites::record(&statement, span);
                }
            }
            return Ok(Node::Stmt(statement));
        }
        if let Some(guard) = (1..n).find(|&i| toks[i].kind == "IF") {
            let b = self.inline_with_origins(strip_commas(&toks[..guard]), origins)?;
            let cond = self.one_cond(&toks[guard + 1..])?;
            return Ok(Node::Stmt(self.authored_if(cond, vec![b], &toks[guard..], origins)));
        }
        if k == "REPEAT" {
            let statement = self.repeat(toks, origins)?;
            // Use the selected explicit loop grammar, and stop at its header.
            // WHILE and KEEP share the lowered While shape but not this role.
            if let Some(span) = origins.and_then(|o| {
                let end = match &statement.k {
                    St::Repeat { .. } => toks.iter().find(|token| token.kind == "TIMES")?,
                    St::While { .. } if toks.get(1).is_some_and(|token| token.kind == "UNTIL") => {
                        let cut = top_positions(toks, &["COMMA"]).first().copied().unwrap_or(toks.len());
                        toks.get(cut.checked_sub(1)?)?
                    }
                    _ => return None,
                };
                o.authored_span(toks.first()?, end)
            }) {
                use crate::core::return_sites::{record, record_loop, LoopRole};
                if matches!(statement.k, St::While { .. }) {
                    record_loop(&statement, span, LoopRole::Until);
                } else {
                    record(&statement, span);
                }
            }
            return Ok(Node::Stmt(statement));
        }
        if k == "KEEP" {
            let stop = toks.iter().position(|t| t.kind == "UNTIL" || t.kind == "WHILE");
            let stop = match stop {
                None => return self.err("Say when to stop, for example: keep doubling x until it is more than 100."),
                Some(s) => s,
            };
            let b = self.simple(strip_commas(sl(toks, 1, stop)), origins)?;
            let mut cond = self.one_cond(&toks[stop + 1..])?;
            if toks[stop].kind == "UNTIL" {
                cond = logic("not", vec![cond]);
            }
            return Ok(Node::Stmt(self.at(St::While { cond, body: body(vec![b]) })));
        }
        if n == 1 && (k == "BREAK" || k == "CONTINUE" || k == "EXIT") {
            let s = match k {
                "BREAK" => St::Break,
                "CONTINUE" => St::Continue,
                _ => St::Exit,
            };
            let statement = self.at(s);
            if matches!(statement.k, St::Break | St::Continue) {
                if let Some(span) = origins.and_then(|o| o.authored_span(toks.first()?, toks.last()?)) {
                    crate::core::return_sites::record(&statement, span);
                }
            }
            return Ok(Node::Stmt(statement));
        }
        if k == "RETURN" {
            let v = if n > 1 { Some(self.value(&toks[1..])?) } else { None };
            let statement = self.at(St::Return(v));
            if let Some(span) = origins.filter(|o| o.legacy).and_then(|o| o.authored_span(toks.first()?, toks.last()?)) {
                crate::core::return_sites::record(&statement, span);
            }
            return Ok(Node::Stmt(statement));
        }
        let statement = self.simple(toks, origins)?;
        // Record direct prints, explicit single-target SET ... TO, and collection REMOVE.
        // Other syntax can lower to Assign without an authored SET.
        let authored_print = k == "PRINT" && matches!(statement.k, St::Print(_));
        // A direct write has the PRINT production but a distinct executable
        // effect. ADD-to-file append and any synthetic writes are not this role.
        let authored_write = k == "PRINT" && matches!(statement.k, St::WriteFile { append: false, .. });
        // ADD also supports in-memory mutations; only the selected file append is this role.
        let authored_append = k == "ADD" && matches!(statement.k, St::WriteFile { append: true, .. });
        // Require the explicit block-copy grammar, not a synthesized file operation.
        let authored_copy = is_word(toks.first(), &["copy"]) && is_word(toks.get(1), &["file"])
            && matches!(statement.k, St::CopyFile(_));
        let authored_set = k == "SET" && n >= 4 && toks[1].kind == "WORD" && toks[2].kind == "TO"
            && matches!(statement.k, St::Assign { .. });
        // The explicit SET ... TO grammar has already chosen the typed lvalue shape.
        // An implicit IS or arithmetic update can also assign a field, but is not SET.
        let authored_field_set = k == "SET" && matches!(&statement.k,
            St::Assign { target, .. } if matches!(&target.k, Ex::Field { .. }));
        // REMOVE (including DELETE aliases) also selects non-file collection operations.
        let authored_delete = k == "REMOVE" && matches!(statement.k, St::DeleteFile(_));
        let authored_remove = k == "REMOVE" && matches!(
            statement.k, St::RemoveValue { .. } | St::RemoveAt { .. } | St::RemoveKey { .. }
        );
        // READ also accepts values other than files; SET may contain a file
        // expression. Require both the explicit READ FILE form and its load.
        let authored_read = k == "READ" && is_word(toks.get(1), &["file"])
            && matches!(&statement.k, St::Assign { expr, .. }
                if matches!(&expr.k, Ex::Builtin(name, _) if name == "file_text"));
        // The selected ADD form is finalized by type checking. Only a list
        // or a scalar numeric variable may use this authored candidate.
        let authored_add = k == "ADD" && matches!(&statement.k, St::AddTo { .. });
        // Require the direct DOUBLE production and the selected scalar update.
        // A SET whose RHS multiplies or a generated assignment is not DOUBLE.
        let authored_double = k == "DOUBLE" && n == 2
            && matches!(&statement.k, St::Assign { target, expr } if target.var().is_some()
                && matches!(&expr.k, Ex::Bin(op, _, amount) if op == "*" && matches!(&amount.k, Ex::Num(2))));
        let authored_halve = k == "HALVE" && n == 2 && toks[1].kind == "WORD"
            && matches!(&statement.k, St::Assign { target, expr } if matches!(&target.k, Ex::Var(_))
                && matches!(&expr.k, Ex::Bin(op, _, amount) if op == "/" && matches!(&amount.k, Ex::Num(2))));
        let authored_sort = k == "SORT" && matches!(statement.k, St::Sort { .. });
        // WAIT also selects Await for jobs, which must not get this role.
        let authored_wait = k == "WAIT" && matches!(&statement.k,
            St::Eval(expr) if matches!(&expr.k, Ex::Builtin(name, _) if name == "wait"));
        // A same-named user command may win selection; that is a CallStmt, not cancellation.
        let authored_cancel_pending = n >= 3 && is_word(toks.first(), &["cancel"])
            && is_word(toks.get(1), &["pending"])
            && matches!(&statement.k, St::Eval(expr)
                if matches!(&expr.k, Ex::Builtin(name, _) if name == "cancel_pending"));
        // A selected statement-command call is distinct from a value call.
        let authored_call = matches!(statement.k, St::CallStmt(_));
        let authored_reverse = k == "REVERSE" && matches!(statement.k, St::Reverse(_));
        if authored_print || authored_write || authored_append || authored_copy || authored_set || authored_delete || authored_remove || authored_read || authored_add || authored_double || authored_halve || authored_sort || authored_reverse || authored_field_set || authored_call || authored_wait || authored_cancel_pending {
            if let Some(span) = origins.and_then(|o| o.authored_span(toks.first()?, toks.last()?)) {
                use crate::core::return_sites::{record, record_add_candidate, record_double, record_field_set, record_halve, record_read_file};
                if authored_read { record_read_file(&statement, span); }
                else if authored_add { record_add_candidate(&statement, span); }
                else if authored_double { record_double(&statement, span); }
                else if authored_halve { record_halve(&statement, span); }
                else if authored_field_set { record_field_set(&statement, span); }
                else { record(&statement, span); }
            }
        }
        Ok(Node::Stmt(statement))
    }

    fn repeat(&mut self, toks: &[Tok], origins: Option<&SentenceOrigins<'_>>) -> Res<S> {
        if toks.len() == 4
            && toks[1].is_word(&["as"])
            && toks[2].kind == "NUM"
            && toks[2].value == "1"
            && toks[3].is_word(&["change", "changes"])
        {
            // do the following as one change: if anything in it fails, every change it made is undone
            let undo = self.at(St::Eval(builtin("as_one_undo", vec![])));
            return Ok(self.at(St::Try { body: body(vec![]), handler: RefCell::new(Some(vec![undo])) }));
        }
        let stop = toks.iter().position(|t| t.kind == "UNTIL" || t.kind == "WHILE");
        if stop == Some(1) {
            let cut = top_positions(toks, &["COMMA"]).first().copied();
            let mut cond = self.one_cond(sl(toks, 2, cut.unwrap_or(toks.len())))?;
            if toks[1].kind == "UNTIL" {
                cond = logic("not", vec![cond]);
            }
            let rest = match cut {
                Some(c) => strip_commas(&toks[c + 1..]),
                None => &toks[0..0],
            };
            // Only explicit UNTIL receives physical statement origins;
            // lowered REPEAT WHILE and legacy IF/RETURN stay unchanged.
            let statements = origins.filter(|_| toks[1].kind == "UNTIL")
                .map(|source| SentenceOrigins { legacy: false, ..*source });
            let b = if rest.is_empty() { vec![] } else { vec![self.inline_with_origins(rest, statements.as_ref())?] };
            return Ok(self.at(St::While { cond, body: body(b) }));
        }
        let t = match toks.iter().position(|t| t.kind == "TIMES") {
            None => return self.err("Say how many times, for example: repeat 3 times, or: do the following until x is 10."),
            Some(t) => t,
        };
        let count = self.one_expr(sl(toks, 1, t), "how many times to repeat")?;
        let rest = strip_commas(&toks[t + 1..]);
        // The suffix retains the original physical token offsets. Do not add
        // new legacy branch or RETURN points while recording authored bodies.
        let statement_origins = origins.map(|source| SentenceOrigins { legacy: false, ..*source });
        let b = if rest.is_empty() { vec![] } else { vec![self.inline_with_origins(rest, statement_origins.as_ref())?] };
        Ok(self.at(St::Repeat { count, body: body(b) }))
    }

    fn for_each(&mut self, toks: &[Tok], origins: Option<&SentenceOrigins<'_>>) -> Res<S> {
        if toks.iter().any(|t| t.kind == "PARALLEL") {
            return self.err(
                "Only a value can be worked out at the same time, not a group of commands. Write it like: set pages to the page at link for every link in links, at the same time.",
            );
        }
        let cut = top_positions(toks, &["COMMA"]).first().copied();
        let mut head = sl(toks, 0, cut.unwrap_or(toks.len()));
        let renamed: Rc<Vec<Tok>>;
        if head.len() > 1 && nameable(head.get(1)) {
            let mut v = head.to_vec();
            v[1] = Tok::word(&head[1].value, &head[1].text);
            renamed = Rc::new(v);
            self.keep.push(renamed.clone()); // memo keys point into it
            head = &renamed[..];
        }
        let usage = "Write it like: for every guest in the guests, or: for every n from 1 to 10.";
        if head.len() < 4 || head[1].kind != "WORD" {
            return self.err(usage);
        }
        enum K {
            Each(E),
            Range(E, E, bool),
        }
        let kind = if head[2].is_word(&["in"]) {
            let mut src = &head[3..];
            let filtered: Rc<Vec<Tok>>;
            if !top_positions(src, &["WHERE"]).is_empty() {
                // for every s in shards where ...: the ones that are
                let mut v = vec![Tok::word("every", "every")];
                v.extend(head[1..].iter().cloned());
                filtered = Rc::new(v);
                self.keep.push(filtered.clone()); // memo keys point into it
                src = &filtered[..];
            }
            let mut c = self.expr_full(src)?;
            c.extend(self.whole_values(src)?);
            K::Each(self.choose_e(c, "what to go through", src)?)
        } else if head[2].kind == "FROM" {
            let to = top_positions(head, &["TO"]);
            if to.is_empty() {
                return self.err("Write it like: for every n from 1 to 10.");
            }
            let said_down = head[to[0] - 1].is_word(&["down"]);
            let start = self.one_expr(sl(head, 3, to[0] - said_down as usize), "where to start")?;
            let end = self.one_expr(&head[to[0] + 1..], "where to stop")?;
            let written = matches!((&start.k, &end.k), (Ex::Num(a), Ex::Num(b)) if a > b);
            K::Range(start, end, said_down || written)
        } else {
            return self.err(usage);
        };
        let var = self.define(&head[1]);
        // Both selected FOR forms retain the physical suffix. Only
        // statement points are added here, not legacy IF or RETURN sites.
        let statements = origins.map(|source| SentenceOrigins { legacy: false, ..*source });
        let b = match cut {
            Some(c) => vec![self.inline_with_origins(strip_commas(&toks[c + 1..]), statements.as_ref())?],
            None => vec![],
        };
        Ok(match kind {
            K::Each(items) => self.at(St::ForEach { var, items, body: body(b), kind: RefCell::new(String::new()) }),
            K::Range(start, end, down) => self.at(St::ForRange { var, start, end, body: body(b), down }),
        })
    }

    fn http_options<'t>(&mut self, toks: &'t [Tok]) -> Res<(&'t [Tok], Vec<E>)> {
        let cut = top_positions(toks, &["COMMA"]).into_iter().find(|&i| {
            is_word(toks.get(i + 1), &["waiting", "trying"]) ||
                (is_word(toks.get(i + 1), &["with"]) && is_word(toks.get(i + 2), &["header"]))
        });
        let Some(cut) = cut else { return Ok((toks, vec![])); };
        let mut timeout = None;
        let mut attempts = None;
        let mut header = Vec::new();
        for clause in split_top(&toks[cut + 1..], &["COMMA"]) {
            if clause.len() == 5 && ["waiting", "at", "most"].iter().enumerate().all(|(i, word)| clause[i].is_word(&[word]))
                && clause[3].kind == "NUM" && clause[4].is_word(&["second", "seconds"])
            {
                if timeout.is_some() || !(1..=60).contains(&clause[3].num) {
                    return self.err("Write one request time limit from 1 to 60 seconds, like waiting at most 5 seconds.");
                }
                timeout = Some(clause[3].num);
            } else if clause.len() == 3 && clause[0].is_word(&["trying"]) && clause[1].kind == "NUM" && clause[2].kind == "TIMES" {
                if attempts.is_some() || !(1..=5).contains(&clause[1].num) {
                    return self.err("Write one number of attempts from 1 to 5, like trying 3 times.");
                }
                attempts = Some(clause[1].num);
            } else if clause.len() >= 6 && clause[0].is_word(&["with"]) && clause[1].is_word(&["header"])
                && clause[2].kind == "STR" && clause[3].kind == "SET" && clause[4].kind == "TO"
            {
                let name = &clause[2].value;
                let reserved = ["host", "content-length", "transfer-encoding", "connection", "proxy-authorization", "content-type"];
                if !header.is_empty() || name.is_empty() || !name.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'-')
                    || reserved.contains(&name.to_ascii_lowercase().as_str())
                {
                    return self.err("Write one custom request header with a name like Authorization or X-Api-Key.");
                }
                header.push(text(name));
                header.push(self.one_expr(&clause[5..], "the header value")?);
            } else {
                return self.err("Write request options like: waiting at most 5 seconds, trying 3 times.");
            }
        }
        let mut args = vec![num(timeout.unwrap_or(60)), num(attempts.unwrap_or(1))];
        args.extend(header);
        Ok((&toks[..cut], args))
    }

    fn simple(&mut self, toks: &[Tok], origins: Option<&SentenceOrigins<'_>>) -> Res<S> {
        let k = toks[0].kind.clone();
        let k = k.as_str();
        let n = toks.len();
        if n >= 4 && toks[2].is_word(&["redis"])
            && ((matches!(k, "READ" | "REMOVE") && toks[1].kind == "FROM")
                || (k == "PRINT" && toks[0].value == "write" && toks[1].kind == "TO"))
        {
            let read = k == "READ";
            let end = if read { n - 2 } else { n };
            let expected = if k == "PRINT" { 5 } else { 3 };
            if end < 5 || toks[3].kind != "LP" || toks[end - 1].kind != "RP"
                || (read && (!toks[n - 2].is_word(&["into"]) || toks[n - 1].kind != "WORD"))
            {
                return self.err("Use a parenthesized Redis argument list; read from Redis also needs into NAME.");
            }
            let parts = split_top(&toks[4..end - 1], &["COMMA"]);
            if (parts.len() != expected && parts.len() != expected + 1) || parts.iter().any(|p| p.is_empty()) {
                return self.err("Redis needs endpoint, key, timeout; writing also needs value and TTL before timeout. Password is optional and last.");
            }
            let mut args = parts.into_iter().map(|p| self.one_expr(p, "the Redis argument")).collect::<Res<Vec<_>>>()?;
            if args.len() == expected { args.push(text("")); }
            let expr = builtin(match k { "READ" => "redis_get", "PRINT" => "redis_set", _ => "redis_delete" }, args);
            return Ok(if read {
                let target = self.define(&toks[n - 1]);
                self.at(St::Assign { target, expr })
            } else {
                self.at(St::Eval(expr))
            });
        }
        match k {
            "PRINT" => return self.print_stmt(toks),
            "REPLY" => {
                if n == 3 && toks[1].is_word(&["status"]) && toks[2].kind == "NUM" {
                    let code = toks[2].num;
                    if !(200..=599).contains(&code) || code == 303 {
                        return self.err("Write it like: reply with status 202. Use a status from 200 to 599, and use go to for 303.");
                    }
                    return Ok(self.at(St::Eval(builtin("web_status", vec![num(code)]))));
                }
                return self.reply_stmt(toks);
            }
            "SET" if n >= 7 && toks[1].kind == "LP" && toks[2].is_word(&["copy", "snapshot"]) && toks[3].kind == "RP"
                && toks[4].kind == "WORD" && toks[5].kind == "TO" => {
                let name = &toks[4].value;
                if name.contains('.') || name.starts_with(USER) || self.scope_of(name).is_some() {
                    return self.err("A copy needs a new name.");
                }
                let snapshot = toks[2].is_word(&["snapshot"]);
                if snapshot && self.func.is_some() {
                    return self.err("Declare a snapshot at the top level.");
                }
                let source = self.value(&toks[6..])?;
                let target = self.define(&toks[4]);
                let op = if snapshot { "graph_snapshot" } else { "graph_copy" };
                return Ok(self.at(St::Assign { target, expr: builtin(op, vec![source]) }));
            }
            "SET" if n >= 7 && toks[1].kind == "LP" && toks[2].is_word(&["constant"]) && toks[3].kind == "RP"
                && toks[4].kind == "WORD" && toks[5].kind == "TO" => {
                let name = &toks[4].value;
                if self.func.is_some() || name.contains('.') || name.starts_with(USER) || self.scope_of(name).is_some() {
                    return self.err("A constant needs a new top-level name.");
                }
                let stmt = self.set_stmt(&toks[4..], "TO")?.unwrap();
                self.funcs.constants.borrow_mut().insert(name.clone(), stmt.clone());
                return Ok(stmt);
            }
            "SET" => return Ok(self.set_stmt(&toks[1..], "TO")?.unwrap()),
            "ADD" => return self.add_stmt(toks),
            _ => {}
        }
        if k == "SUB" && n >= 4 {
            let mut cands = Vec::new();
            for pos in top_positions(toks, &["FROM"]) {
                for target in self.targets(&toks[pos + 1..])? {
                    for e in self.expr_full(sl(toks, 1, pos))? {
                        cands.push((target.clone(), e));
                    }
                }
            }
            let (target, e) = self.choose(
                cands,
                "what to subtract from what",
                toks,
                |c| format!("subtract {} from {}", en(&c.1), describe(&c.0)),
                |c| format!("{}|{}", describe(&c.0), c.1),
            )?;
            return Ok(self.numeric_update(target, "-", e));
        }
        if (k == "INC" || k == "DEC") && n >= 2 {
            let by = top_positions(toks, &["BY"]);
            let target_toks = match by.last() {
                Some(&b) => sl(toks, 1, b),
                None => &toks[1..],
            };
            let e = match by.last() {
                Some(&b) => self.one_expr(&toks[b + 1..], "the amount")?,
                None => num(1),
            };
            let ts = self.targets(target_toks)?;
            let target = self.choose(ts, "what to change", target_toks, describe, describe)?;
            return Ok(self.numeric_update(target, if k == "INC" { "+" } else { "-" }, e));
        }
        if (k == "DOUBLE" || k == "HALVE") && n >= 2 {
            let ts = self.targets(&toks[1..])?;
            let target = self.choose(ts, "what to change", &toks[1..], describe, describe)?;
            return Ok(self.numeric_update(target, if k == "DOUBLE" { "*" } else { "/" }, num(2)));
        }
        if n >= 12 && toks[0].is_word(&["copy"]) && toks[1].is_word(&["file"]) && toks[n-1].is_word(&["bytes"]) {
            let phrase = |i: usize, words: &[&str]| i + words.len() <= n &&
                words.iter().enumerate().all(|(j, w)| toks[i+j].is_word(&[*w]));
            let to: Vec<_> = top_positions(toks, &["TO"]).into_iter().filter(|&i| phrase(i+1, &["new", "file"])).collect();
            let blocks: Vec<_> = (0..n).filter(|&i| phrase(i, &["in", "blocks", "of"])).collect();
            let limits: Vec<_> = (0..n-2).filter(|&i| phrase(i, &["bytes", "up"]) && toks[i+2].kind == "TO").collect();
            if !to.is_empty() && !blocks.is_empty() {
                if to.len() != 1 || blocks.len() != 1 || limits.len() > 1 {
                    return self.err("Use one source, destination, block size and optional limit.");
                }
                let (a, b, end) = (to[0], blocks[0], limits.first().copied().unwrap_or(n-1));
                if a <= 2 || b <= a+3 || end <= b+3 || (!limits.is_empty() && end+3 >= n-1) {
                    return self.err("Missing file name or byte count.");
                }
                let mut xs = vec![self.one_expr(&toks[2..a], "the file name")?,
                                  self.one_expr(&toks[a+3..b], "the file name")?,
                                  self.one_expr(&toks[b+3..end], "the block size")?];
                if !limits.is_empty() {
                    xs.push(self.one_expr(&toks[end+3..n-1], "the byte limit")?);
                }
                return Ok(self.at(St::CopyFile(xs)));
            }
        }
        if k == "REMOVE" {
            return self.remove_stmt(toks);
        }
        if k == "REVERSE" {
            let e = self.one_expr(&toks[1..], "the list")?;
            return Ok(self.at(St::Reverse(e)));
        }
        if k == "SORT" {
            let mut rest = &toks[1..];
            let mut descending = false;
            if !rest.is_empty() && (rest[rest.len() - 1].kind == "DESCENDING" || rest[rest.len() - 1].kind == "ASCENDING") {
                descending = rest[rest.len() - 1].kind == "DESCENDING";
                rest = &rest[..rest.len() - 1];
            }
            let by = top_positions(rest, &["BY"]);
            if by.is_empty() {
                let items = self.one_expr(rest, "the list")?;
                return Ok(self.at(St::Sort { items, var: None, key: None, descending }));
            }
            let items = self.one_expr(&rest[..by[0]], "the list")?;
            let each = self.define(&Tok::word("each", "each"));
            let keys = self.key_of(&each, &rest[by[0] + 1..])?;
            let key = self.choose_e(keys, "what to sort by", &rest[by[0] + 1..])?;
            return Ok(self.at(St::Sort { items, var: Some(each), key: Some(key), descending }));
        }
        if k == "ASK" {
            let pos = top_positions(toks, &["ANSWER_AS"]);
            if pos.is_empty() || *pos.last().unwrap() != n - 2 || toks[n - 1].kind != "WORD" {
                return self.err("Write it like: ask \"How old are you?\" and remember the answer as age.");
            }
            let p = *pos.last().unwrap();
            let c: Vec<E> = self
                .print_args(toks, 1)?
                .into_iter()
                .filter(|(_, j)| *j == p)
                .map(|(ps, _)| if ps.len() == 1 { ps[0].clone() } else { ex(Ex::Concat(ps)) })
                .collect();
            let prompt = self.choose_e(c, "the question", sl(toks, 1, p))?;
            let target = self.define(&toks[n - 1]);
            return Ok(self.at(St::Ask { prompt, target }));
        }
        if k == "FETCH" {
            let (toks, options) = self.http_options(toks)?;
            let n = toks.len();
            if n < 4 || !toks[n - 2].is_word(&["into", "as"]) || toks[n - 1].kind != "WORD" {
                return self.err("Write it like: fetch \"https://example.com/data.json\" into page.");
            }
            let url = self.one_expr(&toks[1..n - 2], "the address")?;
            let target = self.define(&toks[n - 1]);
            let name = match options.len() { 4 => "fetch_header", 2 => "fetch_with", _ => "fetch" };
            let mut args = vec![url];
            args.extend(options);
            return Ok(self.at(St::Assign { target, expr: builtin(name, args) }));
        }
        if k == "SEND" {
            if n >= 3 && toks[1].is_word(&["email"]) && toks[2].kind == "TO"
                && toks[3..].iter().any(|t| t.is_word(&["subject"]) || (t.kind == "PRINT" && t.value == "saying"))
            {
                let say = top_positions(toks, &["PRINT"]).into_iter().rfind(|&i| toks[i].value == "saying");
                let subject = (3..n - 1).find(|&i| toks[i].is_word(&["with"]) && toks[i + 1].is_word(&["subject"]));
                let (Some(cut), Some(end)) = (subject, say) else {
                    return self.err("Write it like: send an email to person with the subject \"Hello\" saying \"Welcome\".");
                };
                if cut <= 3 || cut + 2 >= end {
                    return self.err("Write it like: send an email to person with the subject \"Hello\" saying \"Welcome\".");
                }
                let to = self.one_expr(&toks[3..cut], "the email address")?;
                let subject = self.one_expr(&toks[cut + 2..end], "the email subject")?;
                let message = self.one_expr(&toks[end + 1..], "the email body")?;
                return Ok(self.at(St::Eval(builtin("email", vec![to, subject, message]))));
            }
            let (toks, options) = self.http_options(toks)?;
            let n = toks.len();
            let ask = top_positions(toks, &["ANSWER_AS"]);
            let end = ask.last().copied().unwrap_or(n);
            let to = top_positions(&toks[..end], &["TO"]);
            if to.is_empty() {
                return self.err("Write it like: send the order to \"https://example.com/orders\" and remember the reply as r.");
            }
            let t = *to.last().unwrap();
            let b = self.one_expr(sl(toks, 1, t), "what to send")?;
            let url = self.one_expr(sl(toks, t + 1, end), "the address")?;
            let name = match options.len() { 4 => "post_header", 2 => "post_with", _ => "post" };
            let mut args = vec![b, url];
            args.extend(options);
            let post = builtin(name, args);
            if !ask.is_empty() {
                if *ask.last().unwrap() != n - 2 || toks[n - 1].kind != "WORD" {
                    return self.err("Write it like: send data to \"https://...\" and remember the reply as reply.");
                }
                let target = self.define(&toks[n - 1]);
                return Ok(self.at(St::Assign { target, expr: post }));
            }
            return Ok(self.at(St::Eval(post)));
        }
        if k == "WAIT" {
            if n >= 3 && toks[1].is_word(&["for"]) {
                let job = self.one_expr(&toks[2..], "the background work to wait for")?;
                return Ok(self.at(St::Eval(ex(Ex::Await(job)))));
            }
            if n >= 3 && toks[n - 1].is_word(&["second", "seconds", "millisecond", "milliseconds"]) {
                let ms = if toks[n - 1].value.starts_with("milli") { 1 } else { 1000 };
                let amount = self.one_expr(&toks[1..n - 1], "how long to wait")?;
                return Ok(self.at(St::Eval(builtin("wait", vec![amount, num(ms)]))));
            }
            return self.err("Write it like: wait 2 seconds, or: wait 300 milliseconds.");
        }
        if k == "RUN" && n > 1 && toks[1].is_word(&["page"]) {
            return self.page_stmt(toks);
        }
        if k == "RUN" && n > 1 && toks[1].is_word(&["query"]) {
            return self.query_stmt(toks);
        }
        if n == 3 && toks[0].is_word(&["start"]) && toks[1].is_word(&["new"]) && toks[2].is_word(&["visit"]) {
            // the visitor's values move to a new cookie
            return Ok(self.at(St::Eval(builtin("new_visit", vec![]))));
        }
        if k == "REDIRECT" {
            let e = self.one_expr(&toks[1..], "where to go")?;
            return Ok(self.at(St::Eval(builtin("redirect", vec![e]))));
        }
        if k == "SERVE_FILES" {
            // serve the files in the folder "public"
            let e = self.one_expr(&toks[1..], "the folder")?;
            return Ok(self.at(St::Eval(builtin("serve_files", vec![e]))));
        }
        if k == "RUN" {
            let ask = top_positions(toks, &["ANSWER_AS"]);
            if let Some(&a) = ask.last() {
                if a != n - 2 || toks[n - 1].kind != "WORD" {
                    return self.err("Write it like: run \"ls -l\" and remember the output as listing.");
                }
                let cmd = self.one_expr(sl(toks, 1, a), "the command")?;
                let target = self.define(&toks[n - 1]);
                return Ok(self.at(St::Assign { target, expr: builtin("run_output", vec![cmd]) }));
            }
            let cmd = self.one_expr(&toks[1..], "the command")?;
            return Ok(self.at(St::Eval(builtin("run", vec![cmd]))));
        }
        if k == "READ" {
            if n < 4 || !toks[n - 2].is_word(&["into", "as"]) || toks[n - 1].kind != "WORD" {
                return self.err("Write it like: read the file \"notes.txt\" into notes.");
            }
            let e = self.one_expr(&toks[1..n - 2], "what to read")?;
            let target = self.define(&toks[n - 1]);
            return Ok(self.at(St::Assign { target, expr: e }));
        }
        if k == "PERSIST" {
            let e = self.one_expr(&toks[1..], "the file name")?;
            return Ok(self.at(St::Persist(e)));
        }
        if k == "USE" {
            return self.err("\"use\" only works at the start of a line, outside of any group.");
        }
        if (k == "WORD" || k == "IT") && n > 2 {
            if let Some(s) = self.try_is(toks)? {
                return Ok(s);
            }
        }
        let mut calls = Vec::new();
        let mut definitions = Vec::new();
        if k == "WORD" || k == "LP" {
            for sig in self.funcs.commands(&toks[0], &self.file) {
                let pattern = if k == "WORD" && scoped_command(&sig.pattern) { &sig.pattern[3..] } else { &sig.pattern[..] };
                let before = calls.len();
                for (args, j) in self.matches(pattern, toks, 0, vec![], false)? {
                    if j == n {
                        calls.push(self.at(St::CallStmt(self.nav_call(sig.clone(), args, pattern, toks))));
                    }
                }
                if calls.len() != before {
                    definitions.push(sig);
                }
            }
        }
        if k == "WORD" {
            let templates = self.funcs.modules.templates.get(&self.file).and_then(|m| m.get(&toks[0].value));
            for template in templates.into_iter().flatten() {
                for (args, j) in self.matches(&template.pattern, toks, 0, vec![], false)? {
                    if j == n {
                        calls.push(self.at(St::CallStmt(self.nav_call(template.target.clone(), args, &template.pattern, toks))));
                        definitions.push(template.target.clone());
                    }
                }
            }
        }
        if definitions.len() > 1 {
            let scopes: HashSet<_> = definitions.iter().map(|s| match s.pattern.get(1) {
                Some(Pat::Lit { value, .. }) if scoped_command(&s.pattern) => Some(value),
                _ => None,
            }).collect();
            if scopes.len() > 1 {
                let mut headers: Vec<_> = definitions.iter().map(|s| format!("  to {} (line {})", s.display, s.line)).collect();
                headers.sort();
                let mut e = EngError::new(format!("Specify a namespace. This command matches:\n{}", headers.join("\n")), self.line, &self.file);
                e.ambiguity = true;
                return Err(e);
            }
        }
        if !calls.is_empty() {
            return self.choose(calls, "this command", toks, english_stmt, stmt_key);
        }
        if n >= 3 && toks[0].is_word(&["cancel"]) && toks[1].is_word(&["pending"]) {
            let job = self.one_expr(&toks[2..], "the background work to cancel")?;
            return Ok(self.at(St::Eval(builtin("cancel_pending", vec![job]))));
        }
        if k == "WORD" && !self.funcs.commands(&toks[0], &self.file).is_empty() {
            let forms = self.funcs.commands(&toks[0], &self.file).iter().map(|s| format!("\"{}\"", s.display)).collect::<Vec<_>>().join("; ");
            return self.err(format!(
                "This doesn't match the command {}. Words in a command's first line are typed exactly as written; a value you pass in is introduced there with \"a\" or \"some\".",
                forms
            ));
        }
        if k == "WORD" {
            let mut pool = self.lx.single_forms.clone();
            let mut fw: Vec<String> = self.funcs.first_words(&self.file).into_iter().collect();
            fw.sort();
            pool.extend(fw);
            let hint = match close_match(&toks[0].value, &pool, 0.7) {
                Some(c) => format!(" Did you mean \"{}\"?", c),
                None => String::new(),
            };
            let mut error = EngError::new(format!("I don't know the word \"{}\".{}", toks[0].text, hint), self.line, &self.file);
            if let Some(span) = origins.and_then(|source| source.authored_span(&toks[0], &toks[0])) {
                if span.start.0 == span.end.0 { error.token_span = Some((span.start, span.end)); }
            }
            return Err(error);
        }
        self.err(format!("I couldn't understand this sentence: \"{}\".{}", show(toks), self.hint(toks)))
    }

    fn page_stmt(&mut self,toks:&[Tok]) -> Res<S> {
        let how="Write it like: run the page \"orders\" on \"orders.db\" by \"priority\" ascending with \"status\", wanted[, priority, id] and remember the rows as rows.";
        let n=toks.len();
        if n<14 || [2,4,6,9].iter().any(|i|toks[*i].kind!="STR") ||
            toks[10].kind!="COMMA" || toks[n-2].kind!="ANSWER_AS" || toks[n-1].kind!="WORD" ||
            !toks[3].is_word(&["on"]) || toks[5].kind!="BY" ||
            !toks[7].is_word(&["ascending","descending"]) || !toks[8].is_word(&["with"]) {
            return self.err(how);
        }
        let (table,db,sort,field)=(&toks[2].value,&toks[4].value,&toks[6].value,&toks[9].value);
        let identifier=|s:&str| !s.is_empty() && s.len()<=63 &&
            s.bytes().enumerate().all(|(i,b)| b.is_ascii_alphabetic() || b==b'_' || i>0 && b.is_ascii_digit());
        if [table,sort,field].iter().any(|s|!identifier(s)) || db.is_empty() || db.contains('\0')
            || db==":memory:" || ["file:","postgres://","postgresql://"].iter().any(|prefix| db.to_ascii_lowercase().starts_with(prefix)) {
            return self.err("A page needs simple literal table and column names and a database pathname.");
        }
        let parts=split_top(&toks[11..n-2],&["COMMA"]);
        if ![1,3].contains(&parts.len()) || parts.iter().any(|p|p.is_empty()) { return self.err(how); }
        let (direction,op)=if toks[7].value=="ascending" {("ASC",">")} else {("DESC","<")};
        let base=format!("SELECT * FROM \"{table}\" WHERE \"{field}\" = ? AND \"{sort}\" IS NOT NULL AND typeof(\"_id\") = 'integer'");
        let base=format!("{base} AND typeof(\"{sort}\") IN ('integer','real','text') AND CASE WHEN typeof(\"{sort}\") = 'real' THEN abs(\"{sort}\") <= 1.7976931348623157e308 ELSE 1 END");
        let order=format!(" ORDER BY \"{sort}\" {direction}, \"_id\" {direction} LIMIT ?");
        let (first,later)=if parts.len()==3 {
            (format!("{base} AND \"{sort}\" = ? AND \"_id\" {op} ?{order}"),
             format!("{base} AND \"{sort}\" {op} ?{order}"))
        } else {(format!("{base}{order}"),String::new())};
        let mut args=vec![text(db),text(table),text(&first),text(&later)];
        for part in parts { args.push(self.one_expr(part,"a page filter or cursor value")?); }
        let target=self.define(&toks[n-1]);
        Ok(self.at(St::Assign {target,expr:builtin("db_page",args)}))
    }

    /// run the query "select ..." on "app.db" [with a, b and c] [and remember the rows as rows]
    fn query_stmt(&mut self, toks: &[Tok]) -> Res<S> {
        let how = "Write it like: run the query \"select * from notes where id = ?\" on \"app.db\" with id and remember the rows as rows.";
        let n = toks.len();
        let ask = top_positions(toks, &["ANSWER_AS"]);
        let end = ask.last().copied().unwrap_or(n);
        if !ask.is_empty() && (end != n - 2 || toks[n - 1].kind != "WORD") {
            return self.err(how);
        }
        let Some(on) = (2..end).filter(|&p| toks[p].is_word(&["on"])).next_back() else {
            return self.err(how);
        };
        let with = (on + 1..end).find(|&p| toks[p].is_word(&["with"])).unwrap_or(end);
        let sql = self.one_expr(&toks[2..on], "the query")?;
        let db = self.one_expr(&toks[on + 1..with], "the database")?;
        let mut args = vec![db, sql];
        if with < end {
            for part in split_top(&toks[with + 1..end], &["COMMA", "AND"]) {
                if !part.is_empty() {
                    args.push(self.one_expr(part, "a value for the query")?);
                }
            }
        }
        let q = builtin("db_query", args);
        if !ask.is_empty() {
            let v = self.define(&toks[n - 1]);
            return Ok(self.at(St::Assign { target: v, expr: q }));
        }
        Ok(self.at(St::Eval(q)))
    }

    fn set_stmt(&mut self, toks: &[Tok], sep: &str) -> Res<Option<S>> {
        let mut cands = Vec::new();
        for pos in top_positions(toks, &[sep]) {
            for target in self.targets(&toks[..pos])? {
                if pos + 1 < toks.len() {
                    let vals = self.value_cands(&toks[pos + 1..])?;
                    for v in ustr(vals) {
                        cands.push((target.clone(), v));
                    }
                }
            }
        }
        if cands.is_empty() && sep == "TO" && toks.len() >= 6 && toks[0].is_word(&["byte"])
            && toks[2].is_word(&["of"]) && toks[3].kind == "WORD" && toks[4].kind == "TO"
            && self.scope_of(&toks[3].value).is_some()
        {
            let index = self.value(&toks[1..2])?;
            let value = self.value(&toks[5..])?;
            let target = self.make_var(&toks[3].value);
            let expr = builtin("buffer_set", vec![target.clone(), index, value]);
            return Ok(Some(self.at(St::Assign { target, expr })));
        }
        if cands.is_empty() {
            if sep == "TO" {
                let tos = top_positions(toks, &["TO"]);
                let head = if tos.is_empty() { toks } else { &toks[..tos[0]] };
                if head.is_empty() {
                    return self.err("Something is missing before \"to\". Remember that \"a\", \"an\" and \"the\" are left out of every sentence, so they can't be names. Write it like: set age to 18.");
                }
                if head.len() == 1 && head[0].kind != "WORD" && head[0].kind != "IT" {
                    return self.err(format!(
                        "\"{}\" is a word the language already uses, so it can't be a name. Pick another name for this value.",
                        head[0].text
                    ));
                }
                if head.len() + 1 == toks.len() && toks[head.len()].kind == "TO" {
                    let raw = self.raw_text.trim_end();
                    let where_ = if raw.to_ascii_lowercase().ends_with(" to") {
                        format!(" (character {} of this sentence)", raw.chars().count() + 1)
                    } else {
                        String::new()
                    };
                    return self.err(format!("Expected a value after \"to\"{where_}. Write it like: set age to 18."));
                }
                let hint = self.hint(toks);
                return self.err(if hint.is_empty() { "Write it like: set age to 18.".to_string() } else { hint.trim().to_string() });
            }
            return Ok(None);
        }
        let (target, v) = self.choose(
            cands,
            "this",
            toks,
            |c| format!("set {} to {}", describe(&c.0), en(&c.1)),
            |c| format!("{}|{}", describe(&c.0), c.1),
        )?;
        if let Target::Var(tok) = &target {
            if matches!(v.k, Ex::EmptyMap) {
                self.tables.insert(tok.value.clone());
            }
        }
        let lam_params = match &v.k {
            Ex::Lambda { params, .. } => Some(params.len()),
            _ => None,
        };
        let stmt = self.make_target(target, |p, t| p.at(St::Assign { target: t, expr: v }));
        if let (Some(n), St::Assign { target, .. }) = (lam_params, &stmt.k) {
            if let Some(t) = target.var() {
                // "f applied to a and b" takes that many values
                self.arity.insert((t.scope.clone(), t.func.clone(), t.name.clone()), n);
            }
        }
        Ok(Some(stmt))
    }

    fn try_is(&mut self, toks: &[Tok]) -> Res<Option<S>> {
        if top_positions(toks, &["IS"]).is_empty() {
            return Ok(None);
        }
        self.set_stmt(toks, "IS")
    }

    /// increase / decrease / double / halve: names and table entries start at zero.
    fn numeric_update(&mut self, target: Target, op: &str, e: E) -> S {
        if let Target::Var(tok) = &target {
            let var = self.define(tok);
            let name = var.var().unwrap().name.clone();
            let current = self.make_var(&name);
            return self.at(St::Assign { target: var, expr: bin(op, current, e) });
        }
        let op = op.to_string();
        self.make_target(target, move |p, t| {
            let current = match &t.k {
                Ex::Lookup { table, key, .. } => lookup(table.clone(), key.clone(), true),
                _ => t.clone(),
            };
            p.at(St::Assign { target: t, expr: bin(&op, current, e) })
        })
    }

    fn add_stmt(&mut self, toks: &[Tok]) -> Res<S> {
        enum C {
            File(E, E),
            Add(Target, E),
        }
        let mut cands = Vec::new();
        for pos in top_positions(toks, &["TO"]) {
            let what = sl(toks, 1, pos);
            let mut values = self.expr_full(what)?;
            if what.iter().any(|t| t.kind == "CONCAT") {
                for (parts, m) in self.print_args(what, 0)? {
                    if m == what.len() && parts.len() > 1 {
                        values.push(ex(Ex::Concat(parts)));
                    }
                }
            }
            let rest = &toks[pos + 1..];
            if !rest.is_empty() && rest[0].is_word(&["file"]) {
                for p in self.expr_full(&rest[1..])? {
                    for v in &values {
                        cands.push(C::File(p.clone(), v.clone()));
                    }
                }
            }
            for target in self.targets(rest)? {
                for v in &values {
                    cands.push(C::Add(target.clone(), v.clone()));
                }
            }
        }
        if cands.is_empty() {
            let hint = self.hint(toks);
            if !hint.is_empty() {
                return self.err(hint.trim());
            }
            return self.err("Write it like: add 5 to the score, or: add \"Eve\" to the guests.");
        }
        let c = self.choose(
            cands,
            "what to add to what",
            toks,
            |c| match c {
                C::Add(t, v) => format!("add {} to {}", en(v), describe(t)),
                C::File(p, v) => format!("add {} to the file {}", en(v), en(p)),
            },
            |c| match c {
                C::Add(t, v) => format!("add|{}|{}", describe(t), v),
                C::File(p, v) => format!("file|{}|{}", p, v),
            },
        )?;
        match c {
            C::File(p, v) => Ok(self.at(St::WriteFile { path: p, parts: vec![v], append: true })),
            C::Add(Target::Var(tok), v) => {
                let create = self.scope_of(&tok.value).is_none();
                let target = self.define(&tok);
                Ok(self.at(St::AddTo { target, expr: v, create, kind: RefCell::new(String::new()) }))
            }
            C::Add(t, v) => {
                Ok(self.make_target(t, |p, tg| p.at(St::AddTo { target: tg, expr: v, create: false, kind: RefCell::new(String::new()) })))
            }
        }
    }

    fn remove_stmt(&mut self, toks: &[Tok]) -> Res<S> {
        let rest = &toks[1..];
        if !rest.is_empty() && rest[0].is_word(&["file"]) {
            let p = self.one_expr(&rest[1..], "the file name")?;
            return Ok(self.at(St::DeleteFile(p)));
        }
        let mut cands = Vec::new();
        for pos in top_positions(rest, &["FROM"]) {
            let (what, src) = (&rest[..pos], &rest[pos + 1..]);
            for items in self.expr_full(src)? {
                if !what.is_empty() && what[0].is_word(&INDEX_WORDS) {
                    for i in self.expr_full(&what[1..])? {
                        cands.push(self.at(St::RemoveAt { items: items.clone(), index: i }));
                    }
                }
                for v in self.expr_full(what)? {
                    cands.push(self.at(St::RemoveValue { items: items.clone(), value: v }));
                }
            }
        }
        for e in self.expr_full(rest)? {
            if let Ex::Lookup { table, key, .. } = &e.k {
                cands.push(self.at(St::RemoveKey { table: table.clone(), key: key.clone() }));
            }
        }
        self.choose(cands, "what to remove", toks, stmt_key, stmt_key)
    }

    fn print_stmt(&mut self, toks: &[Tok]) -> Res<S> {
        let n = toks.len();
        let to_file: Vec<usize> = top_positions(toks, &["TO"]).into_iter().filter(|&p| p + 1 < n && toks[p + 1].is_word(&["file"])).collect();
        if let Some(&p) = to_file.last() {
            let c: Vec<Vec<E>> = self.print_args(toks, 1)?.into_iter().filter(|(_, j)| *j == p).map(|(ps, _)| ps).collect();
            let parts = self.choose(c, "what to write", sl(toks, 1, p), |ps| join_str(ps), |ps| join_str(ps))?;
            let path = self.one_expr(&toks[p + 2..], "the file name")?;
            return Ok(self.at(St::WriteFile { path, parts, append: false }));
        }
        let mut cands = Vec::new();
        for (parts, j) in self.print_args(toks, 1)? {
            if j == n {
                cands.push(self.at(St::Print(parts)));
            } else {
                for (cnt, k) in self.exprs(toks, j)? {
                    if k == n - 1 && toks[k].kind == "TIMES" {
                        let p = self.at(St::Print(parts.clone()));
                        cands.push(self.at(St::Repeat { count: cnt, body: body(vec![p]) }));
                    }
                }
            }
        }
        for w in self.whole_values(&toks[1..])? {
            cands.push(self.at(St::Print(vec![w])));
        }
        // Keep existing readings first, including user-defined phrases.
        if cands.is_empty() && n == 6 && toks[1].is_word(&["how"]) && toks[2].is_word(&["many"])
            && toks[3].kind == "WORD" && toks[4].kind == "IS" && toks[4].value == "are"
            && toks[5].kind == "WORD" && self.scope_of(&toks[3].value).is_some()
        {
            let items = self.make_var(&toks[3].value);
            for sig in self.adjectives.get(&toks[5].value).cloned().unwrap_or_default() {
                let func = self.func.as_ref().map(|f| f.name.clone()).unwrap_or_default();
                let var = ex(Ex::Var(VarRef {
                    name: format!("count.{}", toks[3].value),
                    display: "item".into(),
                    scope: if func.is_empty() { "global".into() } else { "local".into() },
                    func,
                }));
                let cond = Some(call(sig, vec![var.clone()]));
                let filtered = ex(Ex::Comprehension { var, items: items.clone(), expr: None, cond });
                cands.push(self.at(St::Print(vec![builtin("length", vec![filtered])])));
            }
        }
        if cands.is_empty() {
            let hint = self.hint(toks);
            return self.err(format!(
                "I couldn't understand what to {}: \"{}\". {}",
                toks[0].value,
                show(toks),
                if hint.is_empty() { "Put text with several words in quotes." } else { hint.trim() }
            ));
        }
        self.choose(cands, "this", toks, english_stmt, stmt_key)
    }

    fn reply_stmt(&mut self, toks: &[Tok]) -> Res<S> {
        let b = toks.iter().position(|t| t.kind == "BUTTONS").unwrap_or(toks.len());
        let mut buttons = Vec::new();
        if b < toks.len() {
            let (bs, j) = self.item_list(toks, b + 1)?;
            if bs.is_empty() || j != toks.len() {
                return self.err("Write buttons like this: reply \"Pick one\" with buttons \"yes\", \"no\" and \"maybe\".");
            }
            buttons = bs;
        }
        let head = &toks[..b];
        let mut c: Vec<Vec<E>> = self.print_args(head, 1)?.into_iter().filter(|(_, j)| *j == b).map(|(ps, _)| ps).collect();
        for w in self.whole_values(sl(toks, 1, b))? {
            c.push(vec![w]);
        }
        let parts = self.choose(
            c,
            "what to reply",
            head,
            |ps| format!("reply {}", ps.iter().map(|p| en(p)).collect::<Vec<_>>().join(" and then ")),
            |ps| join_str(ps),
        )?;
        Ok(self.at(St::Reply { parts, buttons }))
    }
}

fn join_str(ps: &[E]) -> String {
    ps.iter().map(|p| p.to_string()).collect::<Vec<_>>().join(", ")
}

// ───────────── blocks and files ─────────────

/// Where a statement goes while a program is being put together.
#[derive(Clone)]
enum Place {
    Root,
    Func(Sig),
    Then(S),
    Else(S),
    Body(S),
    Handler(S),
    Scrap(Rc<RefCell<Vec<S>>>), // the body of a sentence that could not be read
}

impl Place {
    fn with<T>(&self, root: &RefCell<Vec<S>>, f: impl FnOnce(&mut Vec<S>) -> T) -> T {
        match self {
            Place::Root => f(&mut root.borrow_mut()),
            Place::Func(sig) => f(&mut sig.body.borrow_mut()),
            Place::Then(s) => match &s.k {
                St::If { then, .. } => f(&mut then.borrow_mut()),
                _ => unreachable!(),
            },
            Place::Else(s) => match &s.k {
                St::If { else_, .. } => f(else_.borrow_mut().as_mut().unwrap()),
                _ => unreachable!(),
            },
            Place::Body(s) => match &s.k {
                St::Repeat { body, .. }
                | St::While { body, .. }
                | St::ForEach { body, .. }
                | St::ForRange { body, .. }
                | St::Handler { body, .. }
                | St::Try { body, .. } => f(&mut body.borrow_mut()),
                _ => unreachable!(),
            },
            Place::Handler(s) => match &s.k {
                St::Try { handler, .. } => f(handler.borrow_mut().as_mut().unwrap()),
                _ => unreachable!(),
            },
            Place::Scrap(v) => f(&mut v.borrow_mut()),
        }
    }
}

struct Frame {
    kind: &'static str,
    place: Place,
    single_line: bool,
}

/// The If that a following "otherwise" belongs to, following else-if chains.
fn open_if(list: &[S]) -> Option<S> {
    let mut node = list.last()?.clone();
    loop {
        let next = match &node.k {
            St::If { else_, .. } => match else_.borrow().as_ref() {
                Some(e) if e.len() == 1 && matches!(e[0].k, St::If { .. }) => Some(e[0].clone()),
                _ => None,
            },
            _ => None,
        };
        match next {
            Some(n) => node = n,
            None => break,
        }
    }
    match &node.k {
        St::If { else_, .. } if else_.borrow().is_none() => Some(node.clone()),
        _ => None,
    }
}

/// A statement whose body follows on the next lines.
fn is_header(node: &S) -> bool {
    match &node.k {
        St::If { then, .. } => then.borrow().is_empty(),
        St::Repeat { body, .. }
        | St::While { body, .. }
        | St::ForEach { body, .. }
        | St::ForRange { body, .. }
        | St::Handler { body, .. }
        | St::Try { body, .. } => body.borrow().is_empty(),
        _ => false,
    }
}

fn header_frame(node: &S, single_line: bool) -> Frame {
    match &node.k {
        St::If { .. } => Frame { kind: "then", place: Place::Then(node.clone()), single_line },
        St::Try { .. } => Frame { kind: "try", place: Place::Body(node.clone()), single_line },
        _ => Frame { kind: "block", place: Place::Body(node.clone()), single_line },
    }
}

pub fn starts_with_word(text: &str, words: &[&str]) -> bool {
    text.split_whitespace().next().is_some_and(|w| words.contains(&w.to_lowercase().as_str()))
}

pub fn dirname(path: &str) -> String {
    if cfg!(windows) {
        return std::path::Path::new(path).parent().map(|p| p.to_string_lossy().into_owned()).unwrap_or_default();
    }
    match path.rfind('/') {
        Some(0) => "/".into(),
        Some(i) => path[..i].to_string(),
        None => String::new(),
    }
}

pub fn join_path(dir: &str, name: &str) -> String {
    if cfg!(windows) {
        return std::path::Path::new(dir).join(name).to_string_lossy().into_owned();
    }
    if name.starts_with('/') || dir.is_empty() {
        name.to_string()
    } else if dir.ends_with('/') {
        format!("{}{}", dir, name)
    } else {
        format!("{}/{}", dir, name)
    }
}

/// os.path.abspath: absolute, with "." and ".." folded away (symbolic links are not followed).
pub fn abspath(path: &str) -> String {
    if cfg!(windows) {
        return std::path::absolute(path).map(|p| p.to_string_lossy().into_owned()).unwrap_or_else(|_| path.into());
    }
    let full = if path.starts_with('/') {
        path.to_string()
    } else {
        let cwd = std::env::current_dir().map(|p| p.to_string_lossy().to_string()).unwrap_or_default();
        join_path(&cwd, path)
    };
    let mut parts: Vec<&str> = Vec::new();
    for p in full.split('/') {
        match p {
            "" | "." => {}
            ".." => {
                parts.pop();
            }
            p => parts.push(p),
        }
    }
    format!("/{}", parts.join("/"))
}

/// use "helpers.eng": the file it names, or None for another sentence.
pub fn use_target(s: &Sentence, lx: &Lexicon) -> Res<Option<String>> {
    if !starts_with_word(&s.text, &["use"]) {
        return Ok(None);
    }
    let toks = canonical(&s.text, s.line, &s.file, lx)?;
    if let Some(form) = directive(&toks) {
        return Ok(match form {
            Directive::Only(_, _) => Some(toks[1].value.clone()),
            Directive::Declare(_, _) | Directive::Template(_, _) => None,
        });
    }
    if (toks.len() == 3 || toks.len() == 5)
        && toks[0].kind == "USE"
        && toks[1].is_word(&["package"])
        && toks[2].kind == "STR"
        && (toks.len() == 3 || (toks[3].is_word(&["version"]) && toks[4].kind == "STR"))
    {
        let version = if toks.len() == 5 { toks[4].value.clone() } else { String::new() };
        return crate::packages::package_target(&toks[2].value, &version, s.line, &s.file).map(Some);
    }
    if toks.len() != 2 || toks[0].kind != "USE" || toks[1].kind != "STR" {
        return Err(EngError::new("Write it like: use \"helpers.eng\", or: use the package \"geometry\" version \"1.2\".", s.line, &s.file));
    }
    Ok(Some(toks[1].value.clone()))
}

fn quoted_list(xs: &[String]) -> String {
    let q: Vec<String> = xs.iter().map(|x| format!("\"{}\"", x)).collect();
    if q.len() == 1 {
        q[0].clone()
    } else {
        format!("{} and {}", q[..q.len() - 1].join(", "), q[q.len() - 1])
    }
}

const ACCOUNTS: &str = include_str!("../../runtime/accounts.eng");
const ACCOUNT_EMAIL_LINKS: &str = include_str!("../../runtime/account_email_links.eng");
/// What a password is checked against when the email has no account: the same work, so the time tells nothing.
const UNKNOWN_HASH: &str = "pbkdf2-sha256$600000$143635bfb56787484c896cab2a11f0ca$d5f5ed249b68f4f53fbdcc4dd30eaa01eca425c753905f84797ee54c7b74cbe3";

fn is_word_char(c: char) -> bool {
    c.is_alphanumeric() || c == '_'
}

/// the app has accounts (with the roles "admin" and "member"): the screens and taps it adds, as Plain sentences
/// (runtime/accounts.eng); None for another sentence.
fn accounts_source(text: &str) -> Option<String> {
    let words: Vec<&str> = text.split_whitespace().collect();
    if words.len() < 4 || !words[0].eq_ignore_ascii_case("the") || !words[1].eq_ignore_ascii_case("app") || !words[2].eq_ignore_ascii_case("has") {
        return None;
    }
    let w = words[3].to_lowercase();
    if !w.starts_with("accounts") || w["accounts".len()..].chars().next().is_some_and(is_word_char) {
        return None;
    }
    // what comes before "in the database": the roles
    let low: Vec<char> = text.to_lowercase().chars().collect();
    let chars: Vec<char> = text.chars().collect();
    let mut cut = chars.len();
    let at = |i: usize, word: &str| -> Option<usize> {
        let w: Vec<char> = word.chars().collect();
        if i + w.len() <= low.len() && low[i..i + w.len()] == w[..] && low.get(i + w.len()).map_or(true, |c| !is_word_char(*c)) {
            Some(i + w.len())
        } else {
            None
        }
    };
    let spaces = |mut i: usize| -> Option<usize> {
        let start = i;
        while i < low.len() && low[i].is_whitespace() {
            i += 1;
        }
        if i > start { Some(i) } else { None }
    };
    for i in 0..low.len() {
        if i > 0 && is_word_char(low[i - 1]) {
            continue;
        }
        let found = at(i, "in")
            .and_then(spaces)
            .and_then(|j| at(j, "the").or_else(|| at(j, "an")).or_else(|| at(j, "a")))
            .and_then(spaces)
            .and_then(|j| at(j, "database"));
        if found.is_some() {
            cut = i;
            break;
        }
    }
    let mut roles = Vec::new();
    let mut i = 0;
    while i < cut {
        if chars[i] == '"' {
            let mut j = i + 1;
            let mut role = String::new();
            let mut closed = false;
            while j < chars.len() {
                if chars[j] == '\\' && j + 1 < chars.len() {
                    role.push(chars[j]);
                    role.push(chars[j + 1]);
                    j += 2;
                } else if chars[j] == '"' {
                    closed = true;
                    break;
                } else {
                    role.push(chars[j]);
                    j += 1;
                }
            }
            if !closed || j >= cut {
                break;
            }
            roles.push(role);
            i = j + 1;
        } else {
            i += 1;
        }
    }
    if roles.is_empty() {
        roles.push("member".to_string());
    }
    let template = if words.get(4..7).is_some_and(|p| p.iter().zip(["with", "email", "links"]).all(|(a,b)| a.eq_ignore_ascii_case(b))) { ACCOUNT_EMAIL_LINKS } else { ACCOUNTS };
    Some(template.replace("{first role}", &roles[0]).replace("{role}", roles.last().unwrap()).replace("{unknown}", UNKNOWN_HASH))
}

/// All sentences of a file, with "use" lines replaced by the used file's sentences.
/// main: the program's own file (packages live next to it); url: where this file was downloaded from.
fn load_sentences(src: &str, file: &str, seen: &mut HashSet<String>, lx: &Lexicon, main: &str, url: Option<&str>, named_entry: bool, modules: &mut Modules, authored_through: Option<u32>, mut mock: Option<(&str, &str, &mut bool)>) -> Res<Vec<Sentence>> {
    use crate::packages::{is_address, joined, locked_address, open_package};
    if std::env::var_os("PLAIN_OBJECT_CACHE").is_some() {
        modules.cache_sources.push(format!("{:?}", (file, url, crate::packages::sha256(src.as_bytes()))));
    }
    if let Some(sources) = modules.navigation_sources.as_mut() {
        sources.insert(file.to_string(), src.to_string());
    }
    if let Some(sources) = modules.recipe_sources.as_mut() {
        if url.is_none() {
            sources.insert(file.to_string(), crate::packages::sha256(src.as_bytes()));
        }
    }
    let mut out = Vec::new();
    let sentences = match authored_through {
        Some(last_line) => split_authored_sentences(src, file, last_line)?,
        None => split_sentences(src, file)?,
    };
    for s in crate::app_tests::split_tests(sentences)?.0 {
        let form = if starts_with_word(&s.text, &["use"]) {
            directive(&canonical(&s.text, s.line, &s.file, lx)?)
        } else { None };
        if let Some(Directive::Template(alternate, target)) = form {
            let address = url.ok_or_else(|| EngError::new("Command templates require a locked package.", s.line, &s.file))?;
            modules.template_headers.push((address.to_string(), s, alternate, target));
            continue;
        }
        if let Some(Directive::Declare(name, visible)) = form {
            if url.is_some() && !named_entry {
                return Err(EngError::new("Explicit modules require local files or locked named package entries.", s.line, &s.file));
            }
            if named_entry { modules.named_entries.insert(s.file.clone()); }
            modules.declare(&s, name, visible)?;
            continue;
        }
        let mut target = match use_target(&s, lx)? {
            Some(t) => t,
            None => {
                let added = accounts_source(&s.text);
                out.push(s);
                if let Some(added) = added {
                    if seen.insert("accounts.eng".to_string()) {
                        out.extend(split_sentences(&added, "accounts.eng")?);
                    }
                }
                continue;
            }
        };
        if form.is_some() && (url.is_some() || is_address(&target) || target.starts_with("package:")) {
            return Err(EngError::new("Selective imports require local files.", s.line, &s.file));
        }
        let named = target.starts_with("package:");
        if named {
            target = locked_address(&dirname(&abspath(main)), main, &target, s.line, &s.file)?;
        }
        if is_address(&target) || url.is_some() {
            let address = if is_address(&target) { target.clone() } else { joined(url.unwrap(), &target) };
            modules.package_users.entry(address.clone()).or_default().insert(s.file.clone());
            let root = dirname(&abspath(main));
            let path = crate::packages::cached(&root, &address);
            if named {
                modules.edges.push((s.clone(), abspath(&path), None));
            }
            if !seen.insert(address.clone()) {
                if !named && modules.declarations.contains_key(&path) {
                    return Err(EngError::new("Explicit modules require local files or locked named package entries.", s.line, &s.file));
                }
                continue;
            }
            let (path, used) = open_package(&root, main, &address, s.line, &s.file)?;
            out.extend(load_sentences(&used, &path, seen, lx, main, Some(&address), named, modules, None, None)?);
            continue;
        }
        let path = if file.is_empty() { target.clone() } else { join_path(&dirname(file), &target) };
        let key = abspath(&path);
        modules.edges.push((s.clone(), key.clone(), form));
        if seen.contains(&key) {
            continue;
        }
        seen.insert(key);
        let replacement = mock.as_mut().and_then(|(name, body, used)| {
            if *name == target {
                **used = true;
                Some(*body)
            } else {
                None
            }
        });
        let used = if let Some(body) = replacement {
            for row in split_sentences(body, &path)? {
                if use_target(&row, lx)?.is_some() {
                    return Err(EngError::new("Mock replacement modules cannot import dependencies.", row.line, &path));
                }
            }
            body.to_string()
        } else {
            let overlay = modules.navigation_docs.as_ref().and_then(|docs| docs.get(&abspath(&path)));
            overlay.filter(|_| std::path::Path::new(&path).is_file()).map(|s| Ok(s.clone()))
                .unwrap_or_else(|| std::fs::read_to_string(&path))
                .map_err(|_| EngError::new(format!("I can't find the file \"{}\".", target), s.line, &s.file))?
        };
        out.extend(load_sentences(&used, &path, seen, lx, main, None, false, modules, authored_through.map(|_| u32::MAX), None)?);
    }
    Ok(out)
}

const MAX_ERRORS: usize = 20;
const GROUP_STARTS: [&str; 7] = ["if", "while", "for", "repeat", "try", "when", "until"];

/// Whether a sentence would open a group (no comma or colon outside quotes), judged by its words only.
fn opens_group(text: &str) -> bool {
    let words: Vec<String> = text.split_whitespace().map(|w| w.to_lowercase()).collect();
    let first = words.first().cloned().unwrap_or_default();
    // in the "List" tab, in a section "Advanced" that opens and closes, in a dialog "New shard"
    let mut marked_text = String::new();
    let (mut quoted, mut escaped) = (false, false);
    for c in text.chars() {
        if quoted {
            if escaped {
                escaped = false;
            } else if c == '\\' {
                escaped = true;
            } else if c == '"' {
                quoted = false;
                marked_text.push_str(" \"q\" ");
            }
        } else if c == '"' {
            quoted = true;
        } else {
            marked_text.push(c);
        }
    }
    let marked: Vec<String> =
        marked_text.to_lowercase().split_whitespace().filter(|w| !["the", "a", "an"].contains(w)).map(String::from).collect();
    let three: Vec<&str> = marked.iter().take(3).map(String::as_str).collect();
    let layout = (words.len() >= 2 && words[0] == "side" && words[1] == "by")
        || (words.len() >= 3 && words[0] == "in" && words[2].starts_with("column"))
        || [["in", "\"q\"", "tab"], ["in", "section", "\"q\""], ["in", "dialog", "\"q\""]].iter().any(|p| three == p);
    if !GROUP_STARTS.contains(&first.as_str()) && !layout {
        return false;
    }
    let (mut outside, mut quoted, mut escaped) = (String::new(), false, false);
    for c in text.chars() {
        if quoted {
            if escaped {
                escaped = false;
            } else if c == '\\' {
                escaped = true;
            } else if c == '"' {
                quoted = false;
            }
        } else if c == '"' {
            quoted = true;
        } else {
            outside.push(c);
        }
    }
    !outside.contains(',') && !outside.contains(':')
}

pub fn parse_program(src: &str, file: &str, lx: &mut Lexicon, strict: bool) -> Res<(Vec<S>, Funcs)> {
    read_program(src, file, lx, false, strict, None, None, false, false, None)
}

pub fn parse_test_program(src: &str, file: &str, lx: &mut Lexicon, target: &str, replacement: &str) -> Res<(Vec<S>, Funcs)> {
    read_program(src, file, lx, false, false, None, Some((target, replacement)), false, false, None)
}

/// The sentences read into a tree, with an app's screens and taps kept as they are written (for fmt) instead of
/// turned into the rules of a site.
pub fn parse_as_written(src: &str, file: &str, lx: &mut Lexicon) -> Res<(Vec<S>, Funcs)> {
    read_program(src, file, lx, true, false, None, None, false, false, None)
}

pub(crate) fn parse_program_with_authored_ifs(
    src: &str, file: &str, lx: &mut Lexicon, strict: bool, last_line: u32,
) -> Res<(Vec<S>, Funcs)> {
    read_program(src, file, lx, false, strict, Some(last_line), None, false, false, None)
}

pub(crate) fn parse_recorded_program(src: &str, file: &str, lx: &mut Lexicon) -> Res<(Vec<S>, Funcs)> {
    read_program(src, file, lx, false, false, None, None, true, false, None)
}

pub(crate) fn parse_navigation(src: &str, file: &str, lx: &mut Lexicon) -> Res<(Vec<S>, Funcs)> {
    let lines = src.bytes().filter(|&b| b == b'\n').count().saturating_add(1);
    read_program(src, file, lx, false, false, Some(lines as u32), None, false, true, None)
}

pub(crate) fn parse_references(src: &str, file: &str, lx: &mut Lexicon, docs: std::rc::Rc<IndexMap<String,String>>) -> Res<(Vec<S>, Funcs)> {
    read_program(src, file, lx, false, false, Some(u32::MAX), None, false, true, Some(docs))
}

fn read_program(src: &str, file: &str, lx: &mut Lexicon, as_written: bool, strict: bool, authored_through: Option<u32>, test_mock: Option<(&str, &str)>, record_recipes: bool, navigation: bool, navigation_docs: Option<std::rc::Rc<IndexMap<String,String>>>) -> Res<(Vec<S>, Funcs)> {
    // Field words are derived from this program, not an earlier check.
    lx.protected.clear();
    let mut seen = HashSet::new();
    if !file.is_empty() {
        seen.insert(abspath(file));
    }
    let mut modules = Modules::default();
    modules.recipe_sources = record_recipes.then(IndexMap::new);
    modules.navigation_sources = navigation.then(IndexMap::new);
    modules.navigation_docs = navigation_docs;
    let mut replaced = false;
    let mock = test_mock.map(|(name, body)| (name, body, &mut replaced));
    let sentences = load_sentences(src, file, &mut seen, lx, file, None, false, &mut modules, authored_through, mock)?;
    if let Some((name, _)) = test_mock {
        if !replaced {
            return Err(EngError::new(format!("Mock target \"{name}\" must be a direct local import not already loaded."), 0, file));
        }
    }
    let mut decls: Vec<KindInfo> = Vec::new();
    for s in &sentences {
        if is_kind_decl(&s.text) {
            if let Some(k) = parse_kind_decl(s, lx, &mut decls)? {
                decls.push(k);
            }
        }
    }
    if !decls.iter().any(|k| k.name == "moment") {
        // what "the current time" gives
        let fields: Vec<String> = MOMENT_FIELDS.iter().map(|f| f.to_string()).collect();
        decls.push(KindInfo {
            name: "moment".into(),
            display: "moment".into(),
            field_display: fields.iter().map(|f| (f.clone(), f.clone())).collect(),
            own: fields.clone(),
            fields,
            id: Cell::new(0),
            line: 0,
            file: String::new(),
            required_fields: RefCell::new(vec![]), raw_specs: vec![],
            field_specs: RefCell::new(IndexMap::new()),
            parent: String::new(),
            members: vec![],
        });
    }
    let mut file_box = false;
    for s in sentences.iter().filter(|s| s.text.to_ascii_lowercase().contains("file")) {
        let tokens = canonical(&s.text, s.line, &s.file, lx)?;
        file_box |= tokens.windows(3).any(|w| w[0].kind == "PRINT" && w[0].value == "show"
            && w[1].is_word(&["file"]) && w[2].is_word(&["box"]));
    }
    if file_box {
        let fields: Vec<String> = ["name", "size", "kind", "address"].iter().map(|f| f.to_string()).collect();
        decls.push(KindInfo {
            name: "__plain_upload".into(), display: "uploaded file".into(),
            field_display: fields.iter().map(|name| (name.clone(), name.clone())).collect(),
            field_specs: RefCell::new(fields.iter().map(|name| (name.clone(), if name == "size" { Spec::Int } else { Spec::Text })).collect()),
            own: vec![], fields, id: Cell::new(0), line: 0, file: String::new(),
            required_fields: RefCell::new(vec![]), raw_specs: vec![], parent: String::new(), members: vec![],
        });
    }
    resolve_inheritance(&mut decls)?;
    let mut kinds = Kinds::default();
    for k in decls {
        kinds.add(k);
    }
    resolve_field_specs(&kinds)?;
    lx.protected = kinds.fields.values().flatten().cloned().collect();
    let lx: &Lexicon = lx;
    let mut funcs = Funcs::default();
    let app = sentences.iter().any(|s| is_screen_header(&s.text));
    for s in &sentences {
        if starts_with_word(&s.text, &["to"]) {
            let sig = parse_header(s, lx, funcs.sigs.len(), &kinds, app)?;
            funcs.add(sig);
        }
    }
    for s in &sentences {
        if is_adjective_decl(&s.text) && !is_kind_decl(&s.text) {
            let sig = adjective_header(s, lx, funcs.sigs.len(), &kinds)?;
            funcs.add(sig);
        }
    }
    modules.bind(&funcs.sigs)?;
    funcs.modules = modules;
    let sentences = check_contracts(sentences, &mut funcs, &kinds)?;
    make_families(&mut funcs, &kinds)?;
    bind_templates(&mut funcs, lx, &kinds)?;
    let root: RefCell<Vec<S>> = RefCell::new(Vec::new());
    let kept_as_written;
    {
        let mut p = Parser::new(lx, &funcs, &kinds, strict, app);
        for sig in &funcs.sigs {
            if sig.adjective && sig.member_of.borrow().is_empty() {
                if let Pat::Lit { value, .. } = &sig.pattern[2] {
                    p.adjectives.entry(value.clone()).or_default().push(sig.clone());
                }
            }
        }
        let mut stack: Vec<Frame> = Vec::new();

        fn current(stack: &[Frame]) -> Place {
            stack.last().map(|f| f.place.clone()).unwrap_or(Place::Root)
        }

        let mut errors: Vec<EngError> = Vec::new();
        for item in &sentences {
            let result = (|| -> Res<()> {
                p.line = item.line;
                p.file = item.file.clone();
                p.navigation = None;
                if is_kind_decl(&item.text) {
                    stack.clear();
                    p.exit_function();
                    return Ok(());
                }
                if let Some(sig) = funcs.by_header.get(&(item.file.clone(), item.line)).filter(|s| s.adjective).cloned() {
                    stack.clear();
                    p.exit_function();
                    root.borrow_mut().push(Rc::new(Stmt { line: 0, file: String::new(), authored_if: None, k: St::FuncDef(sig.clone()) }));
                    p.enter_function(&sig);
                    p.last_var = Some(sig.params[0].clone()); // "it" is the thing being described
                    let toks = canonical(&item.text, item.line, &item.file, lx)?;
                    let cut = toks.iter().position(|t| t.kind == "IF").unwrap();
                    p.memo.clear();
                    p.sentence_toks = toks.clone();
                    let cond = p.one_cond(&toks[cut + 1..])?;
                    sig.body.borrow_mut().push(p.at(St::Return(Some(cond))));
                    p.exit_function();
                    return Ok(());
                }
                if starts_with_word(&item.text, &["to"]) {
                    stack.clear();
                    p.exit_function();
                    let sig = funcs.by_header[&(item.file.clone(), item.line)].clone();
                    root.borrow_mut().push(Rc::new(Stmt { line: 0, file: String::new(), authored_if: None, k: St::FuncDef(sig.clone()) }));
                    p.enter_function(&sig);
                    let (_, inline) = header_split(&item.text, item.line, &item.file)?;
                    match inline {
                        Some(b) if !b.is_empty() => {
                            p.memo.clear();
                            let toks = apply_lexicon(&normalize(&b, lx), lx);
                            p.sentence_toks = toks.clone();
                            let physical = item.origins.as_deref()
                                .filter(|points| points.iter().flatten().all(|(line, _)| *line == item.line));
                            let mapped = physical.and_then(|physical| {
                                // A failed optional map must not change ordinary parsing.
                                let mapped = canonical_inline_body_with_offsets(&item.text, item.line, &item.file, lx).ok()?;
                                if mapped.len() == toks.len() && mapped.iter().zip(&toks).all(|((a, _), b)| {
                                    a.kind == b.kind && a.value == b.value && a.num == b.num
                                        && a.dec.to_bits() == b.dec.to_bits() && a.text == b.text
                                        && a.sym == b.sym && a.pos == b.pos
                                }) {
                                    Some((physical, mapped.into_iter().map(|(_, span)| span).collect::<Vec<_>>()))
                                } else {
                                    None
                                }
                            });
                            let origins = mapped.as_ref().map(|(physical, offsets)| {
                                SentenceOrigins { physical, offsets, legacy: false }
                            });
                            if navigation {
                                p.set_navigation(&toks, origins.as_ref());
                            }
                            let node = p.inline_with_origins(&toks, if navigation { None } else { origins.as_ref() })?;
                            sig.body.borrow_mut().push(node.clone());
                            if is_header(&node) {
                                stack.push(Frame { kind: "function", place: Place::Func(sig.clone()), single_line: false });
                                stack.push(header_frame(&node, item.header_colon));
                            } else {
                                p.exit_function();
                            }
                        }
                        _ => stack.push(Frame { kind: "function", place: Place::Func(sig.clone()), single_line: item.header_colon }),
                    }
                    return Ok(());
                }
                let (toks, offsets) = if item.origins.is_some() {
                    let (toks, offsets) = canonical_with_offsets(&item.text, item.line, &item.file, lx)?
                        .into_iter().unzip();
                    (toks, Some(offsets))
                } else {
                    (canonical(&item.text, item.line, &item.file, lx)?, None::<Vec<_>>)
                };
                if !toks.is_empty() && ["ON_MESSAGE", "ON_OPEN", "ON_POST"].contains(&toks[0].kind.as_str()) {
                    stack.clear();
                    p.exit_function();
                }
                p.sentence_toks = toks.clone();
                p.raw_text = item.text.clone();
                let origins = item.origins.as_deref().zip(offsets.as_deref())
                    .map(|(physical, offsets)| SentenceOrigins { physical, offsets, legacy: true });
                if navigation {
                    p.set_navigation(&toks, origins.as_ref());
                }
                let node = if !navigation && origins.is_some() {
                    p.sentence_with_origins(&toks, origins.as_ref())?
                } else {
                    p.sentence(&toks)?
                };
                if let Node::Stmt(s) = &node {
                    if is_app_handler(s).is_some() {
                        stack.clear();
                        p.exit_function();
                    }
                }
                let pop = |stack: &mut Vec<Frame>, p: &mut Parser| {
                    if let Some(f) = stack.pop() {
                        if f.kind == "function" {
                            p.exit_function();
                        }
                    }
                };
                match node {
                    Node::Empty => return Ok(()),
                    Node::End => {
                        if stack.is_empty() {
                            return Err(EngError::new("\"That's all\" closes a group, but no group is open here.", item.line, &item.file));
                        }
                        pop(&mut stack, &mut p);
                    }
                    Node::Else(stmt) => {
                        let mut prev = current(&stack).with(&root, |l| open_if(l));
                        if prev.is_none() && stack.last().is_some_and(|f| f.kind == "then") {
                            pop(&mut stack, &mut p); // "otherwise" ends the block of a multi-line "if"
                            prev = current(&stack).with(&root, |l| open_if(l));
                        }
                        let prev = match prev {
                            None => return Err(EngError::new("\"Otherwise\" needs an \"if\" sentence right before it.", item.line, &item.file)),
                            Some(p) => p,
                        };
                        if let St::If { else_, .. } = &prev.k {
                            *else_.borrow_mut() = Some(vec![]);
                        }
                        match stmt {
                            None => stack.push(Frame { kind: "else", place: Place::Else(prev.clone()), single_line: item.header_colon }),
                            Some(s) => {
                                Place::Else(prev.clone()).with(&root, |l| l.push(s.clone()));
                                if is_header(&s) {
                                    // "otherwise, if X" with a block below
                                    stack.push(header_frame(&s, item.header_colon));
                                }
                            }
                        }
                    }
                    Node::OnError(stmt) => {
                        if stack.last().is_some_and(|f| f.kind == "try") {
                            pop(&mut stack, &mut p); // "if something goes wrong" ends the block of "try the following"
                        }
                        let prev = current(&stack).with(&root, |l| l.last().cloned());
                        let ok = matches!(&prev, Some(s) if matches!(&s.k, St::Try { handler, .. } if handler.borrow().is_none()));
                        if !ok {
                            let one = matches!(&prev, Some(s) if is_as_one(s));
                            return Err(EngError::new(
                                &format!(
                                    "\"If something goes wrong\" needs \"try the following\" right before it.{}",
                                    if one {
                                        " A change made as one goes on failing after it is undone: to do something when it fails, put it inside \"try the following\"."
                                    } else {
                                        ""
                                    }
                                ),
                                item.line,
                                &item.file,
                            ));
                        }
                        let prev = prev.unwrap();
                        if let St::Try { handler, .. } = &prev.k {
                            *handler.borrow_mut() = Some(vec![]);
                        }
                        match stmt {
                            None => stack.push(Frame { kind: "handler", place: Place::Handler(prev.clone()), single_line: item.header_colon }),
                            Some(s) => {
                                Place::Handler(prev.clone()).with(&root, |l| l.push(s.clone()));
                                if matches!(&s.k, St::Assign { expr, .. } if matches!(&expr.k, Ex::Builtin(n, _) if n == "catch_record")) {
                                    stack.push(Frame { kind: "handler", place: Place::Handler(prev.clone()), single_line: item.header_colon });
                                } else if is_header(&s) {
                                    stack.push(header_frame(&s, item.header_colon));
                                }
                            }
                        }
                    }
                    Node::Stmt(s) => {
                        if matches!(s.k, St::Persist(_)) && !stack.is_empty() {
                            return Err(EngError::new(
                                "\"Remember everything in\" must stand on its own, outside of any group.",
                                item.line,
                                &item.file,
                            ));
                        }
                        current(&stack).with(&root, |l| l.push(s.clone()));
                        // a same-line body ("repeat 5 times: say hi") holds one sentence
                        while stack.last().is_some_and(|f| f.single_line && f.place.with(&root, |l| !l.is_empty())) {
                            pop(&mut stack, &mut p);
                        }
                        if is_header(&s) {
                            stack.push(header_frame(&s, item.header_colon));
                        }
                    }
                }
                Ok(())
            })();
            if let Err(err) = result {
                // go on, to find the other problems too
                errors.push(err);
                if errors.len() == MAX_ERRORS {
                    break;
                }
                if starts_with_word(&item.text, &["to"]) {
                    stack.clear();
                    p.exit_function();
                } else if opens_group(&item.text) {
                    // so its "that's all" still closes something
                    stack.push(Frame { kind: "broken", place: Place::Scrap(Rc::new(RefCell::new(Vec::new()))), single_line: false });
                }
            }
        }
        if !errors.is_empty() {
            let mut first = errors.remove(0);
            first.more = errors;
            return Err(first);
        }
        kept_as_written = p.app.is_some() && as_written;
        if p.app.is_some() && !as_written {
            let r = root.take();
            let lowered = p.lower_app(r)?;
            *root.borrow_mut() = lowered;
        }
    }
    let mut root = root.into_inner();
    if kept_as_written {
        return Ok((root, funcs));
    }
    for rule in &mut root {
        let St::Handler { cond, body: action } = &rule.k else { continue };
        let Ex::Builtin(name, args) = &cond.k else { continue };
        if as_written || name != "web_is" || !matches!(&args[0].k, Ex::Text(m) if m == "POST") {
            continue;
        }
        let at = |k| Rc::new(Stmt { line: rule.line, file: rule.file.clone(), authored_if: None, k });
        // Generated REST uses a strict header and its own JSON error.
        if matches!(args.as_slice(), [_,_,marker] if matches!(&marker.k, Ex::Text(s) if s=="rest-header-token")) {
            continue;
        }
        let signed = args.len() == 4;
        let condition = if signed { builtin("web_signature", args[2..].to_vec()) } else { builtin("web_csrf", vec![]) };
        let problem = if signed { "Invalid request signature." } else { "The form token is missing or invalid." };
        let denied = vec![at(St::Eval(builtin("web_status", vec![num(403)]))),
                          at(St::Reply { parts: vec![text(problem)], buttons: vec![] })];
        let guard = at(St::If { cond: condition,
                                then: action.clone(), else_: RefCell::new(Some(denied)) });
        *rule = at(St::Handler { cond: builtin("web_is", args[..2].to_vec()), body: body(vec![guard]) });
    }
    let jobs: Vec<S> = root.iter().filter(|s| is_job(s)).cloned().collect();
    let mut used_https = false;
    for st in walk(&root) {
        if matches!(&st.k, St::Eval(e) if matches!(&e.k, Ex::Builtin(name, _) if name == "https")) {
            if used_https || !root.iter().any(|top| Rc::ptr_eq(top, &st)) {
                return Err(EngError::new("Write the HTTPS certificate and key once, outside screens, rules and commands.", st.line, &st.file));
            }
            used_https = true;
        }
    }
    let inside = walk(&root).into_iter().find(|s| is_job(s) && !root.iter().any(|t| Rc::ptr_eq(s, t)));
    if let Some(s) = inside {
        return Err(EngError::new(
            "Work on a schedule is written on its own, not inside another group: start the sentence \"every …\" at the left, outside rules, screens and commands.",
            s.line,
            &s.file,
        ));
    }
    let rules: Vec<S> = root.iter().filter(|s| matches!(s.k, St::Handler { .. }) && !is_job(s)).cloned().collect();
    let web: Vec<S> = rules.iter().filter(|s| is_web_rule(s)).cloned().collect();
    if !jobs.is_empty() && web.is_empty() {
        return Err(EngError::new(
            "Work on a schedule needs a site or an app, a program that keeps running: add a rule like when someone opens \"/\", or a screen.",
            jobs[0].line,
            &jobs[0].file,
        ));
    }
    if !web.is_empty() && web.len() != rules.len() {
        return Err(EngError::new(
            "A program can be a site or a bot, not both: use either \"when someone opens ...\" or \"when someone sends ...\".",
            web[0].line,
            &web[0].file,
        ));
    }
    let serving = root.iter().find(|s| matches!(&s.k, St::Eval(e) if matches!(&e.k, Ex::Builtin(n, _) if n == "serve_files")));
    if let Some(s) = serving {
        if web.is_empty() {
            return Err(EngError::new(
                "\"Serve the files in the folder\" works in a site: add a rule like when someone opens \"/\".",
                s.line,
                &s.file,
            ));
        }
    }
    root.extend(fill_families(&funcs));
    funcs.kinds = kinds;
    funcs.currencies = lx.currencies.clone();
    Ok((root, funcs))
}

// ───────────── apps: the description of a product is its code (plainc/app.py does exactly the same) ─────────────

/// The accent colors an app can name, and the color of text on them.
/// Words people use for a color, and the accent color nearest to each.
const COLOR_WORDS: [(&str, &str); 16] = [
    ("azure", "blue"), ("charcoal", "black"), ("cobalt", "blue"), ("gold", "yellow"), ("golden", "yellow"),
    ("grey", "gray"), ("jade", "emerald"), ("lavender", "violet"), ("magenta", "fuchsia"), ("olive", "lime"),
    ("ruby", "crimson"), ("salmon", "coral"), ("sapphire", "blue"), ("scarlet", "red"), ("silver", "slate"),
    ("turquoise", "teal"),
];

/// How an app can look besides its colors: "the app uses glass cards", "a compact layout", "sharp corners", a font.
const CARDS: [&str; 3] = ["glass", "outlined", "flat"];
const LAYOUTS: [&str; 2] = ["compact", "spacious"];
const FONTS: [(&str, &str); 5] = [
    ("serif", "var(--serif)"), ("monospace", "var(--mono)"), ("mono", "var(--mono)"), ("rounded", "var(--rounded)"), ("system", ""),
];
const LOOK_HELP: &str = "Write it like: the app uses a dark theme with the accent color blue, the app uses glass cards (or outlined or flat), a compact layout (or spacious), sharp corners, the font \"Inter\" (or a serif, monospace or rounded font), the style \"style.css\", or: the app uses the full width.";

/// The name in pool written almost like word, if there is one.
fn close_to<'a>(word: &str, pool: impl Iterator<Item = &'a String>) -> Option<String> {
    let mut pool: Vec<String> = pool.cloned().collect();
    pool.sort();
    close_match(word, &pool, 0.7)
}

fn did_you_mean<'a>(word: &str, pool: impl Iterator<Item = &'a String>) -> String {
    close_to(word, pool).map(|c| format!(" Did you mean \"{}\"?", c)).unwrap_or_default()
}

fn nearest_color(words: &[String]) -> Option<String> {
    for w in words.iter().rev() {
        if let Some(c) = COLOR_WORDS.iter().find(|c| c.0 == w) {
            return Some(c.1.to_string());
        }
    }
    let names: Vec<String> = ACCENTS.iter().map(|a| a.0.to_string()).collect();
    if let Some(c) = close_to(&words.join(" "), names.iter()) {
        return Some(c);
    }
    // electric violett -> violet
    words.iter().rev().find_map(|w| close_to(w, names.iter()))
}

const ACCENTS: [(&str, &str, &str); 26] = [
    ("neon green", "#39ff14", "#000000"),
    ("green", "#22c55e", "#000000"),
    ("lime", "#84cc16", "#000000"),
    ("teal", "#14b8a6", "#000000"),
    ("cyan", "#06b6d4", "#000000"),
    ("blue", "#3b82f6", "#ffffff"),
    ("indigo", "#6366f1", "#ffffff"),
    ("purple", "#a855f7", "#ffffff"),
    ("pink", "#ec4899", "#ffffff"),
    ("red", "#ef4444", "#ffffff"),
    ("orange", "#f97316", "#000000"),
    ("amber", "#f59e0b", "#000000"),
    ("yellow", "#eab308", "#000000"),
    ("gray", "#6b7280", "#ffffff"),
    ("black", "#111111", "#ffffff"),
    ("white", "#ffffff", "#000000"),
    ("violet", "#8b5cf6", "#ffffff"),
    ("fuchsia", "#d946ef", "#ffffff"),
    ("rose", "#f43f5e", "#ffffff"),
    ("crimson", "#dc2626", "#ffffff"),
    ("coral", "#fb7185", "#000000"),
    ("sky", "#0ea5e9", "#000000"),
    ("navy", "#1e40af", "#ffffff"),
    ("emerald", "#10b981", "#000000"),
    ("mint", "#2dd4bf", "#000000"),
    ("slate", "#64748b", "#ffffff"),
];

/// The icons an app can show (with the icon "shield"): a name, a tab and an SVG on each line of runtime/icons.txt.
const ICONS_TXT: &str = include_str!("../../runtime/icons.txt");

fn icon_names() -> Vec<String> {
    ICONS_TXT.lines().filter(|l| !l.is_empty() && !l.starts_with('#')).filter_map(|l| l.split('\t').next()).map(String::from).collect()
}

const RULE_HELP: &str = "A box can check: required, like \"a pattern\", from 1 to 100 (a text box: from 3 to 40 letters), and or say \"...\" for the message under it, like: show a text box \"Shard id\" as their id, required, like \"SHD-[0-9]+\", or say \"Write it like SHD-12\".";

/// The parts that can have an icon.
const ICON_PIECES: [&str; 6] = ["heading", "title", "card", "stat", "link", "button"];

const PIECES: [&str; 15] = ["repeater", "heading", "title", "card", "progress", "stat", "picture", "link", "button", "box", "choice", "popup", "table", "roster", "routemap"];
const TEXT_BOXES: [&str; 2] = ["text box", "password box"];
const PIECE_LIST: &str = "heading, title, card, table, progress ring, stat, picture, link, button, text box, number box, decimal box, password box, choice and popup; any other text is shown with show or say";

pub struct AppInfo {
    name: String,
    theme: String,
    accent: String,
    ink: String,
    style: String,
    component_script: String,
    nav: Vec<String>,
    line: u32,
    wide: bool,
    tables: usize,
    badges: IndexMap<String, String>,
    cards: String,
    layout: String,
    corners: String,
    font: String,
    nav_icons: HashMap<String, String>,
    keeps: IndexMap<String, String>, // the app keeps shards: the name, and as it is written
    stored: IndexMap<String, String>, // the app keeps shards in the database "ops.db": the name, and the file
    email_links: bool,
    accounts: Option<Vec<String>>,    // the app has accounts: its roles
}

fn new_app() -> AppInfo {
    AppInfo {
        name: String::new(),
        theme: "light".into(),
        accent: "#3b82f6".into(),
        ink: "#ffffff".into(),
        style: String::new(),
        component_script: String::new(),
        nav: vec![],
        line: 0,
        wide: false,
        tables: 0,
        badges: IndexMap::new(),
        cards: String::new(),
        layout: String::new(),
        corners: String::new(),
        font: String::new(),
        nav_icons: HashMap::new(),
        keeps: IndexMap::new(),
        stored: IndexMap::new(),
        accounts: None,
        email_links: false,
    }
}

/// The classes of a screen's body: the theme, then how the app looks.
fn look_classes(a: &AppInfo) -> String {
    let mut s = a.theme.clone();
    if !a.nav.is_empty() {
        s.push_str(" has-nav");
    }
    if a.wide {
        s.push_str(" wide");
    }
    if !a.cards.is_empty() {
        s.push_str(&format!(" cards-{}", a.cards));
    }
    if !a.layout.is_empty() {
        s.push_str(&format!(" {}", a.layout));
    }
    if !a.corners.is_empty() {
        s.push_str(" sharp");
    }
    s
}

/// CSS made from the app's description: its font, then the colors of its badges.
fn look_css(a: &AppInfo) -> String {
    let font = if a.font.is_empty() { String::new() } else { format!(":root{{--font:{}}}", a.font) };
    accent_css(a) + &font + &badge_css(a)
}

/// The background, the cards and the text of each theme (app.css): what text in a color has to be read on.
fn surfaces(theme: &str) -> (&'static str, &'static str, &'static str) {
    if theme == "dark" {
        ("#0b0b0d", "#17171b", "#f4f4f5")
    } else {
        ("#f5f6f8", "#ffffff", "#111827")
    }
}

fn hex_channels(color: &str) -> [i64; 3] {
    [1, 3, 5].map(|i| i64::from_str_radix(&color[i..i + 2], 16).unwrap_or(0))
}

/// The relative luminance of a color like "#22c55e" (WCAG 2).
fn luminance(color: &str) -> f64 {
    let channel = |x: i64| {
        let x = x as f64 / 255.0;
        if x <= 0.04045 {
            x / 12.92
        } else {
            ((x + 0.055) / 1.055).powf(2.4)
        }
    };
    let [r, g, b] = hex_channels(color);
    0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)
}

fn contrast(a: &str, b: &str) -> f64 {
    let (x, y) = (luminance(a), luminance(b));
    let (low, high) = if x <= y { (x, y) } else { (y, x) };
    (high + 0.05) / (low + 0.05)
}

/// Color a with k percent of color b, as CSS color-mix in sRGB does.
fn mix(a: &str, b: &str, k: i64) -> String {
    let (x, y) = (hex_channels(a), hex_channels(b));
    let c: Vec<String> = (0..3).map(|i| format!("{:02x}", (x[i] * (100 - k) + y[i] * k + 50) / 100)).collect();
    format!("#{}", c.concat())
}

/// The color, moved toward black or white only as far as it takes to be read on each of under (4.5 : 1).
fn readable(color: &str, toward: &str, under: &[&str]) -> String {
    for k in 0..=100 {
        let c = mix(color, toward, k);
        if under.iter().all(|s| contrast(&c, s) >= 4.5) {
            return c;
        }
    }
    toward.to_string()
}

/// The accent as text (links, the screen one is on) and under the ink of buttons, each readable (WCAG AA).
fn accent_css(a: &AppInfo) -> String {
    let (bg, card, _) = surfaces(&a.theme);
    let text = readable(&a.accent, if a.theme == "dark" { "#ffffff" } else { "#000000" }, &[bg, card]);
    let fill = readable(&a.accent, if a.ink == "#ffffff" { "#000000" } else { "#ffffff" }, &[a.ink.as_str()]);
    let mut shades = Vec::new();
    if text != a.accent {
        shades.push(format!("--accent-text:{}", text));
    }
    if fill != a.accent {
        shades.push(format!("--accent-fill:{}", fill));
    }
    if shades.is_empty() {
        String::new()
    } else {
        format!(":root{{{}}}", shades.join(";"))
    }
}

fn is_font_name(s: &str) -> bool {
    let mut c = s.chars();
    c.next().is_some_and(|f| f.is_ascii_alphanumeric()) && s.chars().all(|ch| ch.is_ascii_alphanumeric() || ch == ' ' || ch == '-')
}

/// skip whitespace from i; the index after it
fn skip_ws(c: &[char], mut i: usize) -> usize {
    while i < c.len() && c[i].is_whitespace() {
        i += 1;
    }
    i
}

/// the lowercase letters of a word at c[i..] (ASCII letters only), and where it ends
fn word_at(c: &[char], i: usize, word: &str) -> Option<usize> {
    let w: Vec<char> = word.chars().collect();
    if i + w.len() > c.len() {
        return None;
    }
    for k in 0..w.len() {
        if c[i + k].to_lowercase().next() != Some(w[k]) {
            return None;
        }
    }
    let end = i + w.len();
    if end < c.len() && (c[end].is_alphanumeric() || c[end] == '_') {
        return None;
    }
    Some(end)
}

/// on the "Dashboard" screen
pub fn is_screen_header(text: &str) -> bool {
    let c: Vec<char> = text.chars().collect();
    let mut i = skip_ws(&c, 0);
    let Some(e) = word_at(&c, i, "on") else { return false };
    let j = skip_ws(&c, e);
    if j == e {
        return false;
    }
    i = j;
    if let Some(e2) = word_at(&c, i, "the") {
        let j2 = skip_ws(&c, e2);
        if j2 == e2 {
            return false;
        }
        i = j2;
    }
    if i >= c.len() || c[i] != '"' {
        return false;
    }
    let Some(close) = (i + 1..c.len()).find(|&k| c[k] == '"') else { return false };
    let j = skip_ws(&c, close + 1);
    if j == close + 1 {
        return false;
    }
    word_at(&c, j, "screen").is_some()
}

/// "show a" or "show an" at the start of the sentence as written
/// The words after "show a" up to the first quote, in lowercase: show a slider "x". -> ("a", "slider").
fn shown_part(text: &str) -> Option<(String, String)> {
    let c: Vec<char> = text.chars().collect();
    let e = word_at(&c, skip_ws(&c, 0), "show")?;
    let j = skip_ws(&c, e);
    for a in ["an", "a"] {
        if let Some(e2) = word_at(&c, j, a) {
            let k = skip_ws(&c, e2);
            if k == e2 {
                continue;
            }
            let rest: String = c[k..].iter().collect();
            let what = match rest.find('"') {
                Some(q) => rest[..q].trim_end().to_string(),
                None => {
                    let t = rest.trim_end();
                    t.strip_suffix('.').unwrap_or(t).trim_end().to_string()
                }
            };
            return if what.is_empty() { None } else { Some((a.to_string(), what.to_lowercase())) };
        }
    }
    None
}

fn shows_a_part(text: &str) -> bool {
    let c: Vec<char> = text.chars().collect();
    let i = skip_ws(&c, 0);
    let Some(e) = word_at(&c, i, "show") else { return false };
    let j = skip_ws(&c, e);
    if j == e {
        return false;
    }
    for a in ["a", "an"] {
        if let Some(e2) = word_at(&c, j, a) {
            if e2 < c.len() && c[e2].is_whitespace() {
                return true;
            }
        }
    }
    false
}

/// text, number, decimal or password before "box", as written (the first such phrase)
fn box_kind(text: &str) -> Option<String> {
    let c: Vec<char> = text.chars().collect();
    for i in 0..c.len() {
        if i > 0 && (c[i - 1].is_alphanumeric() || c[i - 1] == '_') {
            continue;
        }
        for w in ["text", "number", "decimal", "password"] {
            if let Some(e) = word_at(&c, i, w) {
                let j = skip_ws(&c, e);
                if j > e && word_at(&c, j, "box").is_some() {
                    return Some(w.to_string());
                }
            }
        }
    }
    None
}

pub fn app_slug(name: &str) -> String {
    let mut out = String::new();
    let mut dash = false;
    for ch in name.to_lowercase().chars() {
        if ch.is_ascii_lowercase() || ch.is_ascii_digit() {
            if dash && !out.is_empty() {
                out.push('-');
            }
            dash = false;
            out.push(ch);
        } else {
            dash = true;
        }
    }
    if out.is_empty() {
        "screen".into()
    } else {
        out
    }
}

fn ink_for(hex6: &str) -> &'static str {
    let v = |a: usize| i64::from_str_radix(&hex6[a..a + 2], 16).unwrap_or(0);
    if 299 * v(1) + 587 * v(3) + 114 * v(5) > 150000 {
        "#000000"
    } else {
        "#ffffff"
    }
}

fn is_hex_color(s: &str) -> bool {
    s.len() == 7 && s.starts_with('#') && s[1..].chars().all(|c| c.is_ascii_hexdigit())
}

/// The title of a column from a field's name: "shardId" -> "Shard id", "iops" -> "Iops".
fn heading_of(words: &str) -> String {
    let chars: Vec<char> = words.chars().collect();
    let mut spaced = String::new();
    for (i, &c) in chars.iter().enumerate() {
        if i > 0 && c.is_ascii_uppercase() && (chars[i - 1].is_ascii_lowercase() || chars[i - 1].is_ascii_digit()) {
            spaced.push(' ');
        }
        spaced.push(c);
    }
    let spaced = spaced.to_lowercase();
    let mut it = spaced.chars();
    match it.next() {
        Some(f) => f.to_uppercase().collect::<String>() + it.as_str(),
        None => String::new(),
    }
}

/// 'the state of shard as a badge': the words before it, and whether it was said.
fn as_badge(toks: &[Tok]) -> (&[Tok], bool) {
    let n = toks.len();
    if n >= 3 && toks[n - 2].is_word(&["as"]) && toks[n - 1].is_word(&["badge"]) {
        (&toks[..n - 2], true)
    } else {
        (toks, false)
    }
}

/// The color of each badge the app names, as CSS: .badge[data-v="Healthy"]{--b:#22c55e}.
fn badge_css(a: &AppInfo) -> String {
    let quoted = |t: &str| -> String {
        t.chars()
            .map(|c| if c.is_ascii_alphanumeric() || " _-".contains(c) { c.to_string() } else { format!("\\{:x} ", c as u32) })
            .collect()
    };
    let (bg, card, fg) = surfaces(&a.theme);
    let toward = if a.theme == "dark" { "#ffffff" } else { "#000000" };
    let words = |c: &str| readable(&mix(c, fg, 28), toward, &[mix(bg, c, 16).as_str(), mix(card, c, 16).as_str()]);
    a.badges.iter().map(|(t, c)| format!(".badge[data-v=\"{}\"]{{--b:{};--bt:{}}}", quoted(t), c, words(c))).collect()
}

const WORDED: &[&str] = &["heading", "title", "button", "link", "stat", "text box", "number box", "decimal box", "password box", "file box", "choice", "popup"];
const VAGUE_LINKS: [&str; 13] = [
    "here", "click here", "click", "more", "read more", "learn more", "link", "this", "this link", "go", "details", "more details", "see more",
];

/// Whether these sentences show a heading (as written, or already made into a part of the page).
fn has_heading(stmts: &[S]) -> bool {
    walk(stmts).iter().any(|st| match &st.k {
        St::Eval(e) => app_marker(e, "app_show").is_some_and(|a| matches!(&a[0].k, Ex::Text(t) if t == "heading")),
        St::Reply { parts, .. } => {
            parts.first().and_then(|p| app_marker(p, "app_piece")).is_some_and(|a| matches!(&a[0].k, Ex::Text(t) if t == "heading"))
        }
        _ => false,
    })
}

fn app_marker<'e>(e: &'e E, name: &str) -> Option<&'e Vec<E>> {
    match &e.k {
        Ex::Builtin(n, args) if n == name => Some(args),
        _ => None,
    }
}

/// The names a tap reads or changes, also in the commands it uses.
fn names_used(stmts: &[S]) -> HashSet<String> {
    fn go(stmts: &[S], names: &mut HashSet<String>, seen: &mut HashSet<String>) {
        for st in walk(stmts) {
            for e in stmt_exprs(&st) {
                let mut all = Vec::new();
                walk_expr(&e, &mut all);
                for x in all {
                    match &x.k {
                        Ex::Var(r) => {
                            names.insert(r.name.clone());
                        }
                        Ex::Call { func, .. } => {
                            let sig = func.borrow().clone();
                            if seen.insert(sig.name.clone()) {
                                let b = sig.body.borrow().clone();
                                go(&b, names, seen);
                            }
                        }
                        _ => {}
                    }
                }
            }
        }
    }
    let (mut names, mut seen) = (HashSet::new(), HashSet::new());
    go(stmts, &mut names, &mut seen);
    names
}

/// The checks of a box when a tap uses it: the first that fails puts its message under the box.
fn box_check(kind: &str, v: &E, field: &str, rules: &[String], problem: &E, wrong: &E, src: &S, read: &str, name_of: &dyn Fn(&str) -> E) -> S {
    let at = |k: St| -> S { Rc::new(Stmt { line: src.line, file: src.file.clone(), authored_if: None, k }) };
    let raw = || builtin(read, vec![name_of(field)]);
    let typed = || cmp("!=", raw(), text(""));
    let bound = |x: &str| -> E {
        if kind == "decimal box" {
            ex(Ex::Dec(x.parse().unwrap_or(0.0)))
        } else {
            num(x.parse().unwrap_or(0))
        }
    };
    let mut tests: Vec<(E, String)> = Vec::new();
    let mut i = 0;
    while i < rules.len() {
        match rules[i].as_str() {
            "required" => {
                tests.push((cmp("==", raw(), text("")), rules[i + 1].clone()));
                i += 2;
            }
            "number" => {
                tests.push((logic("and", vec![typed(), logic("not", vec![builtin("is_number", vec![raw()])])]), rules[i + 1].clone()));
                i += 2;
            }
            "matching" => {
                tests.push((logic("and", vec![typed(), cmp("!=", raw(), builtin(read, vec![name_of(&rules[i + 1])]))]), rules[i + 2].clone()));
                i += 3;
            }
            "like" => {
                tests.push((logic("and", vec![typed(), logic("not", vec![cmp("pattern", v.clone(), text(&rules[i + 1]))])]), rules[i + 2].clone()));
                i += 3;
            }
            name => {
                // from low to high: the number, or the length of the text
                let what = || if name == "from" { v.clone() } else { builtin("length", vec![v.clone()]) };
                let out = logic("or", vec![cmp("<", what(), bound(&rules[i + 1])), cmp(">", what(), bound(&rules[i + 2]))]);
                tests.push((logic("and", vec![typed(), out]), rules[i + 3].clone()));
                i += 4;
            }
        }
    }
    let mut chain: Option<S> = None;
    for (cond, msg) in tests.into_iter().rev() {
        let then = vec![at(St::Assign { target: problem.clone(), expr: text(&msg) }), at(St::Assign { target: wrong.clone(), expr: num(1) })];
        chain = Some(at(St::If { cond, then: body(then), else_: RefCell::new(chain.map(|c| vec![c])) }));
    }
    chain.unwrap()
}

/// their shards are empty (or the number of items in their shards is 0).
fn is_empty_test(c: &E) -> bool {
    match &c.k {
        Ex::Cmp { op, left, right, .. } => {
            op == "==" && matches!(&left.k, Ex::Builtin(n, _) if n == "length") && matches!(right.k, Ex::Num(0))
        }
        _ => false,
    }
}

fn is_app_handler(s: &S) -> Option<&'static str> {
    if let St::Handler { cond, .. } = &s.k {
        for m in ["app_screen", "app_tap", "app_start"] {
            if app_marker(cond, m).is_some() {
                return Some(m);
            }
        }
    }
    None
}

fn first_text(e: &E) -> String {
    match &e.k {
        Ex::Builtin(_, args) => match &args[0].k {
            Ex::Text(s) => s.clone(),
            _ => String::new(),
        },
        _ => String::new(),
    }
}

impl<'a> Parser<'a> {
    /// A sentence about the app as a whole, a screen, a tap or a part; None if it is not one.
    fn app_sentence(&mut self, toks: &[Tok]) -> Res<Option<Node>> {
        let n = toks.len();
        let k: Vec<&str> = toks.iter().map(|t| t.kind.as_str()).collect();
        let w = |i: usize, words: &[&str]| -> bool { i < n && toks[i].is_word(words) };
        if w(0, &["app"]) && w(1, &["declares"]) {
            let how = r#"Write it like: the app declares a unique index for "orders" on "organization" and "number"."#;
            let unique = w(2, &["unique"]);
            let at = 2 + usize::from(unique);
            if n < at + 5 || !w(at, &["index"]) || !w(at + 1, &["for"])
                || k[at + 2] != "STR" || !w(at + 3, &["on"]) {
                return self.err(how);
            }
            let columns = split_top(&toks[at + 4..], &["AND", "COMMA"]);
            if columns.iter().any(|part| part.len() != 1 || part[0].kind != "STR") {
                return self.err(how);
            }
            let mut args = vec![text(&toks[at + 2].value), text(if unique { "unique" } else { "" })];
            args.extend(columns.into_iter().map(|part| text(&part[0].value)));
            return Ok(Some(Node::Stmt(self.at(St::Eval(builtin("app_index", args))))));
        }
        if w(0, &["app"]) && w(1, &["opens"]) && w(2, &["websocket"]) {
            if !matches!(n, 6|8) || toks[3].value!="room" || toks[4].value!="at" || k[5]!="STR"
                || (n==8 && (toks[6].value!="for" || k[7]!="STR" || toks[7].value.is_empty()))
            {
                return self.err("Write it like: the app opens a WebSocket room at \"/ws/updates\".");
            }
            let path=&toks[5].value;
            if path.len()>=192 || !path.strip_prefix("/ws/").is_some_and(|tail|tail.split('/').all(|part|
                !part.is_empty() && part.bytes().all(|c|c.is_ascii_alphanumeric()||c==b'-'||c==b'_')))
            {
                return self.err("A WebSocket room needs a literal /ws/ address shorter than 192 characters.");
            }
            let role=if n==8 { toks[7].value.as_str() } else { "" };
            return Ok(Some(Node::Stmt(self.at(St::Eval(builtin("app_socket",vec![text(path),text(role)]))))));
        }
        if n > 4 && w(0, &["app"]) && w(1, &["serves"]) && toks[4].value == "owned" {
            let help = "Write it like: the app serves \"/api/orders\" as owned \"orders\" keyed by \"code\" owned by \"courier\" editing \"status\".";
            let workspace = matches!(n,19|21) && [n-5,n-4,n-3].into_iter().zip(["in","workspace","field"])
                .all(|(i,v)| toks[i].value==v) && k[n-2..]==["STR","STR"];
            let n = if workspace { n-5 } else { n };
            if !matches!(n, 14 | 16)
                || [3,6,7,9,10,12].into_iter().zip(["as","keyed","by","owned","by","editing"]).any(|(i,v)| toks[i].value != v)
                || [2,5,8,11,13].into_iter().any(|i| k[i] != "STR")
                || (n == 16 && (toks[14].value != "for" || k[15] != "STR" || toks[15].value.is_empty()))
            { return self.err(help); }
            let [path, records, key, owner, edit] = [2,5,8,11,13].map(|i| toks[i].value.as_str());
            let valid = |s: &str| s.as_bytes().first().is_some_and(u8::is_ascii_lowercase)
                && s.bytes().all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == b'_');
            if !path.strip_prefix("/api/").is_some_and(|s| !s.is_empty() &&
                    s.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'-' || c == b'_'))
                || [records,key,owner,edit].into_iter().any(|s| !valid(s)) || key==owner || key==edit || owner==edit
            { return self.err(help); }
            let role = if n == 16 { toks[15].value.as_str() } else { "" };
            let mut args = vec![path,records,key,owner,edit,role];
            if workspace {
                let tenant=toks[n+3].value.as_str();
                if role.is_empty() || [key,owner,edit].contains(&tenant) || !valid(tenant) {
                    return self.err("Workspace records need a distinct text field and a declared edit role.");
                }
                args.extend([tenant,toks[n+4].value.as_str()]);
            }
            return Ok(Some(Node::Stmt(self.at(St::Eval(builtin("app_owned",
                args.into_iter().map(text).collect()))))));
        }
        if w(0, &["app"]) && w(1, &["checks"]) {
            if !matches!(n, 11 | 13) || [2,5,7,10].iter().any(|&i| k[i]!="STR")
                || ![ (3,"with"),(4,"path"),(6,"query"),(8,"and"),(9,"body") ].iter().all(|&(i,s)| toks[i].value==s)
                || (n==13 && (!w(11,&["for"]) || k[12]!="STR" || toks[12].value.is_empty())) {
                return self.err("Write it like: the app checks \"/api/order/{id}\" with path \"order path\" query \"order query\" and body \"order body\".");
            }
            let mut args: Vec<E> = [2,5,7,10].iter().map(|&i| text(&toks[i].value)).collect();
            args.push(text(if n==13 {&toks[12].value} else {""}));
            return Ok(Some(Node::Stmt(self.at(St::Eval(builtin("app_typed",args))))));
        }
        if w(0, &["app"]) && w(1, &["documents"]) {
            if n != 5 || !w(2, &["api"]) || !w(3, &["version"]) || k[4] != "STR"
                || !toks[4].value.strip_prefix('v').is_some_and(|number| {
                    matches!(number.as_bytes().first(), Some(b'1'..=b'9'))
                        && number.bytes().all(|c| c.is_ascii_digit())
                })
            {
                return self.err("Write it like: the app documents API version \"v1\".");
            }
            let marker = builtin("app_api_version", vec![text(&toks[4].value)]);
            return Ok(Some(Node::Stmt(self.at(St::Eval(marker)))));
        }
        if w(0, &["app"]) && w(1, &["serves"]) {
            if !matches!(n, 5 | 7) || k[2] != "STR"
                || toks[3].value != "as" || toks[4].value != "resource"
                || (n == 7 && (toks[5].value != "for" || k[6] != "STR" || toks[6].value.is_empty()))
            {
                return self.err("Write it like: the app serves \"/api/order\" as a resource.");
            }
            let path = &toks[2].value;
            if !path.strip_prefix("/api/").is_some_and(|tail| tail.split('/').all(|part| {
                !part.is_empty() && part.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'-' || c == b'_')
            })) {
                return self.err("An app API address starts with /api/ and uses letters, digits, dashes and underscores in each part.");
            }
            let role = if n == 7 { toks[6].value.as_str() } else { "" };
            return Ok(Some(Node::Stmt(self.at(St::Eval(builtin("app_rest", vec![text(path), text(role)]))))));
        }
        if w(0, &["app"]) && w(1, &["answers"]) {
            if n < 6 || k[2] != "STR" || !w(3, &["with"]) || k[n - 1] != "ASJSON" {
                return self.err("Write it like: the app answers \"/api/shards\" with the shards as json.");
            }
            let path = &toks[2].value;
            if !path.strip_prefix("/api/").is_some_and(|tail| tail.split('/').all(|part| {
                !part.is_empty() && part.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'-' || c == b'_')
            })) {
                return self.err("An app API address starts with /api/ and uses letters, digits, dashes and underscores in each part.");
            }
            let value = self.one_expr(&toks[4..n - 1], "this")?;
            if !matches!(&value.k, Ex::Var(v) if v.scope == "global" || v.scope == "user") {
                return self.err("An app API answers with a name the app already keeps, like the shards or their shards.");
            }
            return Ok(Some(Node::Stmt(self.at(St::Eval(builtin("app_api", vec![text(path), value]))))));
        }
        if n >= 3 && w(0, &["app"]) && k[1] == "IS" && w(2, &["called"]) {
            if n != 4 || k[3] != "STR" {
                return self.err("Write it like: the app is called \"Fit\".");
            }
            self.app.as_mut().unwrap().name = toks[3].value.clone();
            // the name on the home screen
            return Ok(Some(Node::Stmt(self.at(St::Eval(builtin("app_name", vec![text(&toks[3].value)]))))));
        }
        let accounts = n >= 3 && w(0, &["app"]) && w(1, &["has"]) && w(2, &["accounts"]);
        if (n >= 2 && w(0, &["app"]) && k[1] == "KEEP") || accounts {
            // the app keeps shards
            let bad = "Write it like: the app keeps shards (a list every visitor shares), or: the app keeps shards and alerts.";
            let mut kept = Vec::new();
            let mut rest = &toks[2..];
            let mut file: Option<String> = None;
            if let Some(at) = (1..rest.len().saturating_sub(1)).rev().find(|&i| rest[i].is_word(&["in"])) {
                if rest[at + 1].is_word(&["database"]) {
                    // the app keeps shards in the database "ops.db"
                    let place = &rest[at + 2..];
                    if place.len() > 1 || (place.len() == 1 && place[0].kind != "STR") {
                        return self.err("Write it like: the app keeps shards in the database \"ops.db\" (or: in a database).");
                    }
                    file = Some(place.first().map(|t| t.value.clone()).unwrap_or_else(|| "app.db".into()));
                    rest = &rest[..at];
                }
            }
            let linked_rest;
            if accounts {
                // the app has accounts with the roles "admin" and "member"
                let how = "Write it like: the app has accounts, or: the app has accounts with the roles \"admin\" and \"member\".";
                let email_links = rest.get(1..4).is_some_and(|p|
                    p.iter().zip(["with", "email", "links"]).all(|(a,b)| a.is_word(&[b])));
                if email_links {
                    linked_rest = [&rest[..1], &rest[4..]].concat();
                    rest = &linked_rest;
                }
                let mut roles: Vec<String> = Vec::new();
                if rest.len() > 1 {
                    if rest.len() < 4 || !rest[1].is_word(&["with"]) || !rest[2].is_word(&["roles", "role"]) {
                        return self.err(how);
                    }
                    for part in split_top(&rest[3..], &["COMMA", "AND"]) {
                        if part.len() != 1 || part[0].kind != "STR" || part[0].value.trim().is_empty() {
                            return self.err(how);
                        }
                        if roles.contains(&part[0].value) {
                            return self.err(format!("The role \"{}\" is named twice.", part[0].value));
                        }
                        roles.push(part[0].value.clone());
                    }
                }
                if self.app.as_ref().unwrap().accounts.is_some() {
                    return self.err("The app has accounts once: keep one of these sentences.");
                }
                if roles.is_empty() {
                    roles.push("member".into());
                }
                self.app.as_mut().unwrap().accounts = Some(roles);
                self.app.as_mut().unwrap().email_links = email_links;
                rest = &rest[..1];
            }
            for part in split_top(rest, &["COMMA", "AND"]) {
                if part.is_empty() || part.iter().any(|t| t.kind != "WORD" || t.value.starts_with(USER)) {
                    return self.err(bad);
                }
                let name = part.iter().map(|t| t.value.clone()).collect::<Vec<_>>().join(" ");
                let said = part.iter().map(|t| t.text.clone()).collect::<Vec<_>>().join(" ");
                if self.app.as_ref().unwrap().keeps.contains_key(&name) {
                    return self.err(format!("The app already keeps {}.", said));
                }
                self.app.as_mut().unwrap().keeps.insert(name.clone(), said.clone());
                if let Some(f) = &file {
                    self.app.as_mut().unwrap().stored.insert(name.clone(), f.clone());
                }
                kept.push(self.define(&Tok::word(&name, &said)));
            }
            if kept.is_empty() {
                return self.err(bad);
            }
            return Ok(Some(Node::Stmt(self.at(St::Eval(builtin("app_keeps", kept))))));
        }
        if n >= 2
            && w(0, &["only"])
            && toks.windows(2).any(|p| p[0].is_word(&["can"]) && p[1].is_word(&["open", "tap", "press", "click"]))
        {
            // only someone signed in can open the "Today" screen / only someone whose role is "admin" can tap "Delete"
            let how = "Write it like: only someone signed in can open the \"Today\" screen, or: only someone whose role is \"admin\" can tap \"Delete shard\".";
            let can = match toks.iter().position(|t| t.is_word(&["can"])) {
                Some(c) => c,
                None => return self.err(how),
            };
            if !w(1, &["someone"]) {
                return self.err(how);
            }
            let (who, what) = (&toks[2..can], &toks[can + 1..]);
            let mut roles: Vec<E> = Vec::new();
            if who.len() == 2 && who[0].is_word(&["signed"]) && who[1].is_word(&["in"]) {
            } else if who.len() >= 4 && who[0].kind == "WHERE" && who[1].is_word(&["role"]) && who[2].kind == "IS" {
                for part in split_top(&who[3..], &["COMMA", "OR"]) {
                    if part.len() != 1 || part[0].kind != "STR" {
                        return self.err(how);
                    }
                    roles.push(text(&part[0].value));
                }
            } else {
                return self.err(how);
            }
            let kind = if what.len() == 3 && what[0].is_word(&["open"]) && what[1].kind == "STR" && what[2].is_word(&["screen"]) {
                "screen"
            } else if what.len() == 2 && what[0].is_word(&["tap", "press", "click"]) && what[1].kind == "STR" {
                "tap"
            } else {
                return self.err(how);
            };
            let mut args = vec![text(kind), text(&what[1].value)];
            args.extend(roles);
            return Ok(Some(Node::Stmt(self.at(St::Eval(builtin("app_only", args))))));
        }
        if n >= 3 && w(0, &["app"]) && w(1, &["uses"]) {
            let rest = &toks[2..];
            if rest.len() == 2 && rest[0].is_word(&["full"]) && rest[1].is_word(&["width"]) {
                // on a computer
                self.app.as_mut().unwrap().wide = true;
                return Ok(Some(Node::Empty));
            }
            if rest.len() == 3 && rest[0].is_word(&["component"]) && rest[1].is_word(&["script"]) {
                let name = &rest[2].value;
                let valid = name.strip_suffix(".js").is_some_and(|slug| {
                    slug.len() <= 48 && slug.as_bytes().first().is_some_and(u8::is_ascii_lowercase)
                        && slug.bytes().all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == b'-')
                });
                if rest[2].kind != "STR" || !valid || !self.app.as_ref().unwrap().component_script.is_empty() {
                    return self.err("Choose one local component script filename, such as calendar.js.");
                }
                self.app.as_mut().unwrap().component_script = name.clone();
                return Ok(Some(Node::Empty));
            }
            if rest.len() == 2 && rest[0].is_word(&["style"]) && rest[1].kind == "STR" {
                let mut style = rest[1].value.clone();
                if !(style.starts_with('/') || style.starts_with("http://") || style.starts_with("https://")) {
                    style = format!("/{}", style); // a file in the served folder
                }
                self.app.as_mut().unwrap().style = style;
                return Ok(Some(Node::Empty));
            }
            if self.app_look(rest)? {
                return Ok(Some(Node::Empty));
            }
            if rest.len() >= 2 && rest[0].is_word(&["dark", "light"]) && rest[1].is_word(&["theme"]) {
                self.app.as_mut().unwrap().theme = rest[0].value.clone();
                let rest = &rest[2..];
                if rest.is_empty() {
                    return Ok(Some(Node::Empty));
                }
                if rest.len() >= 4 && rest[0].is_word(&["with"]) && rest[1].is_word(&["accent"]) && rest[2].is_word(&["color", "colour"]) {
                    let (accent, ink) = self.color_of(&rest[3..])?;
                    let app = self.app.as_mut().unwrap();
                    app.accent = accent;
                    app.ink = ink;
                    return Ok(Some(Node::Empty));
                }
            }
            return self.err(LOOK_HELP);
        }
        if n >= 4 && w(0, &["badge"]) {
            // a badge saying "Healthy" is green, ...
            let bad = "Write it like: a badge saying \"Healthy\" is green, \"Rebalancing\" is amber and \"Degraded\" is red.";
            let rest = if toks[1].kind == "PRINT" && toks[1].value == "saying" { &toks[2..] } else { &toks[1..] };
            for part in split_top(rest, &["COMMA", "AND"]) {
                if part.len() < 3 || part[0].kind != "STR" || part[1].kind != "IS" {
                    return self.err(bad);
                }
                let (color, _) = self.color_of(&part[2..])?;
                self.app.as_mut().unwrap().badges.insert(part[0].value.clone(), color);
            }
            return Ok(Some(Node::Empty));
        }
        if n >= 3 && w(0, &["navigation"]) && w(1, &["bar"]) && w(2, &["has"]) {
            let (mut names, mut icons, mut j) = (Vec::new(), HashMap::new(), 3);
            while j < n && toks[j].kind == "STR" {
                names.push(toks[j].value.clone());
                j += 1;
                if j + 2 < n && toks[j].is_word(&["with"]) && toks[j + 1].is_word(&["icon"]) {
                    // "Home" with the icon "home"
                    let icon = self.icon_name(&toks[j + 2])?;
                    icons.insert(toks[j - 1].value.clone(), icon);
                    j += 3;
                }
                if j < n && (toks[j].kind == "COMMA" || toks[j].kind == "AND") {
                    j += 1;
                }
            }
            if names.is_empty() || j != n {
                return self.err("Write it like: the navigation bar has \"Dashboard\", \"Add Workout\" and \"Analytics\".");
            }
            let line = self.line;
            let app = self.app.as_mut().unwrap();
            app.nav = names;
            app.nav_icons = icons;
            app.line = line;
            return Ok(Some(Node::Empty));
        }
        let header = |p: &mut Parser, cond: E, rest: usize, bad: &str| -> Res<Option<Node>> {
            if n == rest {
                return Ok(Some(Node::Stmt(p.at(St::Handler { cond, body: RefCell::new(vec![]) }))));
            }
            if toks[rest].kind != "COMMA" {
                return p.err(bad.to_string());
            }
            let inner = p.inline(strip_commas(&toks[rest + 1..]))?;
            Ok(Some(Node::Stmt(p.at(St::Handler { cond, body: RefCell::new(vec![inner]) }))))
        };
        if k[0] == "ON_OPEN" && n >= 2 && w(1, &["app"]) {
            // when someone opens the app
            return header(self, builtin("app_start", vec![]), 2, "Write it like: when someone opens the app, set their goal to 2000.");
        }
        if w(0, &["on"]) && n >= 3 && k[1] == "STR" && w(2, &["screen"]) {
            if w(3, &["for"]) {
                // on the "Shard" screen for a shard in their shards by its code
                let cond = self.record_screen(toks)?;
                return Ok(Some(Node::Stmt(self.at(St::Handler { cond, body: RefCell::new(vec![]) }))));
            }
            let cond = builtin("app_screen", vec![text(&toks[1].value)]);
            return header(self, cond, 3, "Write it like: on the \"Dashboard\" screen, show a heading \"Hello\".");
        }
        if k[0] == "IF" && n >= 4 && w(1, &["someone"]) && w(2, &["taps", "presses", "clicks"]) {
            if k[3] != "STR" {
                return self.err("Write it like: when someone taps \"Save Workout\".");
            }
            let cond = builtin("app_tap", vec![text(&toks[3].value)]);
            return header(self, cond, 4, "Write it like: when someone taps \"Save\", go to the \"Dashboard\" screen.");
        }
        if n >= 4 && w(0, &["in"]) && w(1, &["live"]) && w(2, &["fragment"]) {
            let message = "Write it like: in live fragment \"order-status\". Use 1-24 lowercase letters, digits or hyphens, starting with a letter.";
            let name = toks[3].value.as_bytes();
            if n != 4 || k[3] != "STR" || name.is_empty() || name.len() > 24 ||
                !name[0].is_ascii_lowercase() || !name.iter().all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || *c == b'-') {
                return self.err(message);
            }
            let cond = builtin("app_layout", vec![text("fragment"), text(&toks[3].value)]);
            return header(self, cond, 4, message);
        }
        let mut layout = None;
        if n >= 3 && w(0, &["side"]) && k[1] == "BY" && w(2, &["side"]) {
            layout = Some("row".to_string()); // side by side
        } else if n >= 3 && w(0, &["in"]) && w(2, &["columns", "column"]) {
            let cols = toks[1].value.clone();
            if k[1] != "NUM" || !["2", "3", "4"].contains(&cols.as_str()) {
                return self.err("Write it like: in two columns (two, three or four).");
            }
            layout = Some(format!("cols cols-{}", cols)); // in two columns
        }
        let bad = "Write it like: side by side, show ... , or with the parts on the next lines and then that's all.";
        if let Some(layout) = layout {
            let cond = builtin("app_layout", vec![text(&layout)]);
            return header(self, cond, 3, bad);
        }
        if n >= 3 && w(0, &["in"]) && k[1] == "STR" && w(2, &["tab"]) {
            // in the "List" tab
            let cond = builtin("app_layout", vec![text("tab"), text(&toks[1].value)]);
            return header(self, cond, 3, bad);
        }
        if n >= 3 && w(0, &["in"]) && w(1, &["section"]) && k[2] == "STR" {
            // in a section "Advanced" that opens and closes
            let end = (3..n).find(|&i| k[i] == "COMMA").unwrap_or(n);
            let words: Vec<&str> = toks[3..end].iter().map(|t| t.value.as_str()).collect();
            if words != ["that", "opens", "and", "closes"] {
                return self.err("Write it like: in a section \"Advanced\" that opens and closes, with the parts on the next lines and then that's all.");
            }
            let cond = builtin("app_layout", vec![text("fold"), text(&toks[2].value)]);
            return header(self, cond, end, bad);
        }
        if n >= 3 && w(0, &["in"]) && w(1, &["dialog"]) && k[2] == "STR" {
            // in a dialog "New shard" (with the icon "plus")
            let end = (3..n).find(|&i| k[i] == "COMMA").unwrap_or(n);
            let (head, sign) = self.icon_of(&toks[2..end])?;
            if head.len() != 1 {
                return self.err("Write it like: in a dialog \"New shard\", with the parts on the next lines and then that's all.");
            }
            let cond = builtin("app_layout", vec![text("dialog"), text(&toks[2].value), text(&sign)]);
            return header(self, cond, end, bad);
        }
        if k[0] == "ASK" && n >= 3 && w(n - 1, &["first"]) {
            // ask "Delete every shard?" first
            let q = self.text_of(&toks[1..n - 1], "the question")?;
            return Ok(Some(Node::Stmt(self.at(St::Eval(builtin("app_ask", vec![q]))))));
        }
        if k[0] == "REDIRECT" && n >= 3 && k[1] == "STR" && w(2, &["screen"]) {
            // (for shard)
            let args = match self.screen_ref(&toks[1..])?.k {
                Ex::Builtin(_, ref a) => a.clone(),
                _ => unreachable!(),
            };
            return Ok(Some(Node::Stmt(self.at(St::Eval(builtin("app_goto", args))))));
        }
        if k[0] == "PRINT" && n >= 2 && toks[0].value == "show" {
            // show a shard tile for shard
            let mut calls = Vec::new();
            for sig in self.funcs.commands(&toks[0], &self.file) {
                if !sig.part {
                    continue;
                }
                for (args, j) in self.matches(&sig.pattern, toks, 0, vec![], false)? {
                    if j == n {
                        calls.push(self.at(St::CallStmt(call(sig.clone(), args))));
                    }
                }
            }
            if !calls.is_empty() {
                return Ok(Some(Node::Stmt(self.choose(calls, "this part", toks, english_stmt, stmt_key)?)));
            }
        }
        if k[0] == "PRINT" && n >= 3 && toks[0].value == "show" && w(1, &["decimal", "password"]) && w(2, &["box"]) {
            // "text" and "number" are dropped before reading, "decimal" is not
            return Ok(Some(Node::Stmt(self.app_piece(&toks[2..])?)));
        }
        if k[0] == "PRINT" && n >= 3 && toks[0].value == "show" && w(1, &["file"]) && w(2, &["box"]) {
            let r = &toks[3..];
            let bad = "Write it like: show a file box \"Photo\" as their photo, at most 5 MB, of the kinds \"png\" and \"jpg\".";
            if r.len() < 12 || r[0].kind != "STR" || !r[1].is_word(&["as"]) || r[3].kind != "COMMA"
                || !r[4].is_word(&["at"]) || !r[5].is_word(&["most"]) || r[6].kind != "NUM" || !r[7].is_word(&["mb"])
                || r[8].kind != "COMMA" || !r[9].is_word(&["of"]) || !r[10].is_word(&["kinds"])
            {
                return self.err(bad);
            }
            let kinds = split_top(&r[11..], &["COMMA", "AND"]);
            if !(1..=5).contains(&r[6].num) || kinds.iter().any(|p| p.len() != 1 || p[0].kind != "STR"
                || !matches!(p[0].value.as_str(), "png" | "jpg"))
            {
                return self.err("A file box allows 1 to 5 MB and the kinds png and jpg.");
            }
            let v = self.their_var(r.get(2), "file box")?;
            let kinds = kinds.iter().map(|p| p[0].value.as_str()).collect::<Vec<_>>().join(",");
            let args = vec![text("file box"), text(&r[0].value), v, text(&(r[6].num * 1_000_000).to_string()), text(&kinds)];
            return Ok(Some(Node::Stmt(self.at(St::Eval(builtin("app_show", args))))));
        }
        if k[0] == "PRINT" && n >= 3 && toks[0].value == "show" && w(1, &["bar", "line", "pie"]) && w(2, &["chart"]) {
            let kind = toks[1].value.clone();
            return Ok(Some(Node::Stmt(self.chart_piece(&kind, &toks[3..])?)));
        }
        if k[0] == "PRINT" && n >= 2 && toks[0].value == "show" && toks[1].kind == "WORD" && (PIECES.contains(&toks[1].value.as_str())
            || (toks[1].value == "keyedpicker" && std::env::var("PLAIN_EXPERIMENTAL_KEYED_PICKER").as_deref() == Ok("1"))) {
            return Ok(Some(Node::Stmt(self.app_piece(&toks[1..])?)));
        }
        if k[0] == "PRINT" && toks[0].value == "show" && as_badge(toks).1 {
            // show the state of shard as a badge
            let t = self.text_of(&toks[1..n - 2], "the badge")?;
            return Ok(Some(Node::Stmt(self.at(St::Eval(builtin("app_show", vec![text("badge"), t]))))));
        }
        Ok(None)
    }

    /// The parts of a text ("Welcome back," and then their nickname) as one Concat.
    fn text_of(&mut self, toks: &[Tok], what: &str) -> Res<E> {
        if toks.is_empty() {
            return self.err(format!("Write what to show as {}.", what));
        }
        let mut cands: Vec<E> = self.print_args(toks, 0)?.into_iter().filter(|(_, j)| *j == toks.len()).map(|(p, _)| ex(Ex::Concat(p))).collect();
        for w in self.whole_values(toks)? {
            cands.push(ex(Ex::Concat(vec![w])));
        }
        self.choose_e(cands, what, toks)
    }

    /// A number of from A to B, as text: whole numbers, and decimals for a decimal box.
    fn bound(&self, t: &Tok, kind: &str) -> Res<String> {
        if t.kind == "DEC" {
            if kind != "decimal box" {
                return self.err(if !TEXT_BOXES.contains(&kind) { format!("A {} counts whole numbers: write from 1 to 100.", kind) } else { RULE_HELP.to_string() });
            }
            return Ok(float_repr(t.dec));
        }
        Ok(t.num.to_string())
    }

    /// required, like "SHD-[0-9]+", from 1 to 100, from 3 to 40 letters, or say "...": what a box checks, as the
    /// texts of its part: "required" msg, "number" msg, "like" pattern msg, "from" low high msg, "letters" low high msg.
    fn box_rules(&self, kind: &str, label: &str, toks: &[Tok]) -> Res<Vec<E>> {
        if toks.is_empty() {
            return Ok(vec![]);
        }
        let mut found: IndexMap<String, Vec<String>> = IndexMap::new();
        let mut say: Option<String> = None;
        for part in split_top(toks, &["COMMA", "AND"]) {
            let k: Vec<&str> = part.iter().map(|t| t.kind.as_str()).collect();
            let (name, more): (&str, Vec<String>) = if part.len() == 1 && part[0].is_word(&["required"]) {
                ("required", vec![])
            } else if part.len() == 2 && part[0].is_word(&["matching"]) && k[1] == "STR" && kind == "text box" {
                ("matching", vec![part[1].value.clone()])
            } else if part.len() == 2 && part[0].is_word(&["like"]) && k[1] == "STR" {
                if !TEXT_BOXES.contains(&kind) {
                    return self.err(format!("Only a text box can be like a pattern; a {} checks its number: from 1 to 100.", kind));
                }
                if let Some(why) = pattern_problem(&part[1].value, true) {
                    return self.err(format!("The pattern \"{}\" is not understood: {}.", part[1].value, why));
                }
                ("like", vec![part[1].value.clone()])
            } else if (part.len() == 4 || part.len() == 5) && k[0] == "FROM" && k[2] == "TO" && ["NUM", "DEC"].contains(&k[1]) && ["NUM", "DEC"].contains(&k[3]) {
                let letters = part.len() == 5;
                if letters && !part[4].is_word(&["letters", "characters"]) {
                    return self.err(RULE_HELP);
                }
                if letters == !TEXT_BOXES.contains(&kind) {
                    return self.err(if TEXT_BOXES.contains(&kind) { format!("A {} counts letters: from 3 to 40 letters.", kind) } else { format!("A {} checks its number: from 1 to 100.", kind) });
                }
                let (lo, hi) = (self.bound(&part[1], kind)?, self.bound(&part[3], kind)?);
                let value = |t: &Tok| if t.kind == "DEC" { t.dec } else { t.num as f64 };
                if value(&part[1]) > value(&part[3]) {
                    return self.err(format!("From {} to {}: the first number must not be the larger.", lo, hi));
                }
                if letters {
                    ("letters", vec![lo, hi, part[4].value.clone()])
                } else {
                    ("from", vec![lo, hi])
                }
            } else if part.len() == 3 && k[0] == "OR" && k[1] == "PRINT" && part[1].value == "say" && k[2] == "STR" {
                if say.is_some() {
                    return self.err("Write one message for a box: or say \"...\".");
                }
                say = Some(part[2].value.clone());
                continue;
            } else {
                return self.err(RULE_HELP);
            };
            if found.contains_key(name) || ((name == "from" || name == "letters") && (found.contains_key("from") || found.contains_key("letters"))) {
                let said = match name {
                    "required" => "required",
                    "like" => "like \"...\"",
                    _ => "from ... to ...",
                };
                return self.err(format!("This box has {} twice: keep one.", said));
            }
            found.insert(name.to_string(), more);
        }
        if found.is_empty() {
            return self.err("Or say \"...\" is the message of a check: write the check too, like: required, or say \"Name the shard.\"");
        }
        if !TEXT_BOXES.contains(&kind) {
            found.insert("number".into(), vec![]);
        }
        let mut out = Vec::new();
        for name in ["required", "number", "like", "from", "letters", "matching"] {
            let Some(more) = found.get(name) else { continue };
            let msg = match (&say, name) {
                (Some(s), _) => s.clone(),
                (None, "required") => format!("{} is needed.", label),
                (None, "number") => format!("{} must be a number.", label),
                (None, "like") => format!("{} is not written the right way.", label),
                (None, "matching") => format!("{} must match its related field.", label),
                (None, "from") => format!("{} must be from {} to {}.", label, more[0], more[1]),
                (None, _) => format!("{} must have {} to {} {}.", label, more[0], more[1], more[2]),
            };
            out.push(text(name));
            out.extend(more.iter().take(2).map(|x| text(x)));
            out.push(text(&msg));
        }
        Ok(out)
    }

    fn their_var(&mut self, tok: Option<&Tok>, piece: &str) -> Res<E> {
        match tok {
            Some(t) if t.kind == "WORD" && t.value.starts_with(USER) => {
                self.user_vars.entry(t.value.clone()).or_insert_with(|| t.text.clone());
                Ok(self.make_var(&t.value))
            }
            _ => self.err(format!(
                "A {} keeps what is typed in a value of the visitor, like: show a {} \"Name\" as their name.",
                piece, piece
            )),
        }
    }

    /// show a heading ..., show a card with ..., show a text box "Name" as their name, ...
    /// A color written as a name (blue, neon green) or like "#22c55e": the color and the ink that reads on it.
    fn color_of(&self, color: &[Tok]) -> Res<(String, String)> {
        let names: Vec<&str> = ACCENTS.iter().map(|a| a.0).collect();
        if color.len() == 1 && color[0].kind == "STR" {
            if !is_hex_color(&color[0].value) {
                return self.err(format!("\"{}\" is not a color: write it like \"#22c55e\", or name one: {}.", color[0].value, names.join(", ")));
            }
            let c = color[0].value.to_lowercase();
            let ink = ink_for(&c).to_string();
            return Ok((c, ink));
        }
        let words: Vec<String> = color.iter().filter(|t| t.kind == "WORD").map(|t| t.value.clone()).collect();
        let joined = words.join(" ");
        if words.len() == color.len() {
            if let Some(a) = ACCENTS.iter().find(|a| a.0 == joined) {
                return Ok((a.1.to_string(), a.2.to_string()));
            }
        }
        let written: Vec<String> = color.iter().map(|t| t.text.clone()).collect();
        let near = nearest_color(&words).map(|c| format!(" Did you mean \"{}\"?", c)).unwrap_or_default();
        self.err(format!(
            "I don't know the color \"{}\".{} The colors are: {}, or one written like \"#22c55e\".",
            written.join(" "),
            near,
            names.join(", ")
        ))
    }

    /// the app uses glass cards / a compact layout / sharp corners / the font "Inter" / a serif font /
    /// the accent color violet: whether it was one of these.
    fn app_look(&mut self, rest: &[Tok]) -> Res<bool> {
        let word = rest.first().filter(|t| t.kind == "WORD" || t.kind == "ROUNDED").map(|t| t.value.clone());
        if rest.len() >= 3 && rest[0].is_word(&["accent"]) && rest[1].is_word(&["color", "colour"]) {
            let (accent, ink) = self.color_of(&rest[2..])?;
            let app = self.app.as_mut().unwrap();
            app.accent = accent;
            app.ink = ink;
            return Ok(true);
        }
        let Some(word) = word else { return Ok(false) };
        if rest.len() != 2 {
            return Ok(false);
        }
        let last = &rest[1];
        let pool = |xs: &[&str]| -> Vec<String> { xs.iter().map(|x| x.to_string()).collect() };
        if last.is_word(&["cards", "card"]) {
            if !CARDS.contains(&word.as_str()) {
                let near = did_you_mean(&word, pool(&CARDS).iter());
                return self.err(format!("Cards can't look \"{}\".{} They can be glass, outlined or flat.", word, near));
            }
            self.app.as_mut().unwrap().cards = word;
            return Ok(true);
        }
        if last.is_word(&["layout"]) {
            if !LAYOUTS.contains(&word.as_str()) {
                let near = did_you_mean(&word, pool(&LAYOUTS).iter());
                return self.err(format!("There is no \"{}\" layout.{} A layout can be compact or spacious.", word, near));
            }
            self.app.as_mut().unwrap().layout = word;
            return Ok(true);
        }
        if last.is_word(&["corners"]) {
            if !["sharp", "square", "round", "rounded"].contains(&word.as_str()) {
                return self.err(format!("Corners can't be \"{}\". They can be sharp or round.", word));
            }
            self.app.as_mut().unwrap().corners = if word == "sharp" || word == "square" { "sharp".into() } else { String::new() };
            return Ok(true);
        }
        if rest[0].is_word(&["font"]) && last.kind == "STR" {
            // the app uses the font "Inter"
            if !is_font_name(&last.value) {
                return self.err(format!("\"{}\" is not the name of a font: write it like \"Inter\" (letters, digits, spaces and -).", last.value));
            }
            self.app.as_mut().unwrap().font = format!("\"{}\",var(--system)", last.value);
            return Ok(true);
        }
        if last.is_word(&["font"]) {
            let Some(f) = FONTS.iter().find(|f| f.0 == word) else {
                let names: Vec<String> = FONTS.iter().map(|f| f.0.to_string()).collect();
                let near = did_you_mean(&word, names.iter());
                return self.err(format!(
                    "There is no \"{}\" font.{} Name one in quotes, like the font \"Inter\", or use a serif, monospace or rounded font.",
                    word, near
                ));
            };
            self.app.as_mut().unwrap().font = f.1.to_string();
            return Ok(true);
        }
        Ok(false)
    }

    /// show a bar chart of the iops of s by the zone of s for every s in their shards [where ...].
    /// Each point is the text "label<tab>value"; the chart adds up the values of the same label (web.c: chart).
    fn chart_piece(&mut self, kind: &str, rest: &[Tok]) -> Res<S> {
        let bad = format!("Write it like: show a {} chart of the iops of s by the zone of s for every s in their shards.", kind);
        let mut rest = rest;
        let mut title = String::new();
        if !rest.is_empty() && rest[0].kind == "STR" {
            // show a bar chart "IOPS by zone" of ...
            title = rest[0].value.clone();
            rest = &rest[1..];
        }
        if rest.is_empty() || !rest[0].is_word(&["of"]) {
            return self.err(bad);
        }
        let body = &rest[1..];
        let fe = top_positions(body, &["FOREACH"]);
        if fe.is_empty() {
            return self.err(bad);
        }
        let by: Vec<usize> = top_positions(&body[..fe[0]], &["BY"]).into_iter().filter(|&i| i > 0 && i + 1 < fe[0]).collect();
        let Some(&by) = by.last() else {
            return self.err(format!(
                "Write what each value is shown by: show a {} chart of the iops of s by the zone of s for every s in their shards.",
                kind
            ));
        };
        let mut joined = body[..by].to_vec();
        joined.extend(body[fe[0]..].iter().cloned());
        let joined = Rc::new(joined);
        self.keep.push(joined.clone()); // memo keys point into it
        let cands = self.whole_values(&joined[..])?;
        let found = self.choose_e(cands, &format!("what the {} chart shows", kind), body)?;
        let lab = self.text_of(&body[by + 1..fe[0]], &format!("what the {} chart shows each value by", kind))?;
        let points = match &found.k {
            Ex::Comprehension { var, items, expr: Some(e), cond } => ex(Ex::Comprehension {
                var: var.clone(),
                items: items.clone(),
                expr: Some(ex(Ex::Concat(vec![lab, text("\t"), builtin("chart_value", vec![e.clone()])]))),
                cond: cond.clone(),
            }),
            _ => return self.err(bad),
        };
        Ok(self.at(St::Eval(builtin("app_show", vec![text(&format!("{} chart", kind)), points, text(&title)]))))
    }

    /// show a table of their shards with the columns name, zone and iops as "IOPS".
    /// on the "Shard" screen for a shard in their shards by its code: a screen for one thing of a list, at its own
    /// address (/shard/SHD-12). The marker keeps the name, the thing, the list and the field that makes the address.
    fn record_screen(&mut self, toks: &[Tok]) -> Res<E> {
        let n = toks.len();
        let name = toks[1].value.clone();
        let bad = format!(
            "Write it like: on the \"{}\" screen for a shard in their shards by its code (the field that is different for each one makes its address).",
            name
        );
        let j = (5..n).find(|&i| toks[i].kind == "WORD" && toks[i].value == "in");
        if j != Some(5) || toks[4].kind != "WORD" {
            return self.err(bad);
        }
        let j = 5;
        let by = (j + 1..n).find(|&i| toks[i].kind == "BY");
        let thing = toks[4].text.to_lowercase();
        let Some(by) = by else {
            return self.err(format!(
                "A screen for one {} needs an address: on the \"{}\" screen for a {} in {} by its code (a field that is different for each {}).",
                thing,
                name,
                thing,
                show(&toks[j + 1..]),
                thing
            ));
        };
        if by == j + 1 || by + 2 > n || !(toks[by + 1].kind == "WORD" && toks[by + 1].value == "its") {
            return self.err(bad);
        }
        let fieldt = &toks[by + 2..];
        let names = self.kinds.match_field(fieldt, 0);
        let Some((key, m)) = names.first().cloned().filter(|(_, m)| *m == fieldt.len()) else {
            let pool: Vec<String> = self.kinds.fields.keys().filter(|f| !f.contains('_')).cloned().collect();
            let near = fieldt.first().map(|t| did_you_mean(&t.value, pool.iter())).unwrap_or_default();
            return self.err(format!(
                "There is no field \"{}\".{} The address of a {} is made from one of its fields: by its code.",
                show(fieldt),
                near,
                thing
            ));
        };
        let _ = m;
        let items = self.one_expr(&toks[j + 1..by], &format!("the list the {} is in", thing))?;
        let rec = self.define(&Tok::word(&toks[4].value, &toks[4].text));
        Ok(builtin("app_screen", vec![text(&name), rec, items, text(&key)]))
    }

    /// "Shard" screen for shard, or "Shards" screen: where a link, a card, a table's rows or a tap go. Lowering
    /// makes it the address (app_href).
    fn screen_ref(&mut self, toks: &[Tok]) -> Res<E> {
        let n = toks.len();
        let word = |i: usize, w: &str| i < n && toks[i].kind == "WORD" && toks[i].value == w;
        if n < 2 || toks[0].kind != "STR" || !word(1, "screen") {
            return self.err("Write it like: the \"Shards\" screen, or for a screen of one thing: the \"Shard\" screen for shard.");
        }
        if n == 2 {
            return Ok(builtin("app_href", vec![text(&toks[0].value)]));
        }
        if !word(2, "for") || n == 3 {
            return self.err(format!("Write it like: the \"{}\" screen for shard (the thing it shows).", toks[0].value));
        }
        let thing = self.one_expr(&toks[3..], "the thing the screen shows")?;
        Ok(builtin("app_href", vec![text(&toks[0].value), thing]))
    }

    fn table_piece(&mut self, rest: &[Tok], layout: &str) -> Res<S> {
        let bad = "Write it like: show a table of their shards with the columns name, zone and iops as \"IOPS\".";
        if rest.is_empty() || !rest[0].is_word(&["of"]) {
            return self.err(bad);
        }
        let body = &rest[1..];
        let cut = (0..body.len().saturating_sub(1)).find(|&i| body[i].is_word(&["with"]) && body[i + 1].is_word(&["columns", "column"]));
        let cut = match cut {
            Some(c) if c > 0 && c + 2 < body.len() => c,
            _ => return self.err(bad),
        };
        let items = self.one_expr(&body[..cut], "what the table shows")?;
        let mut heads = Vec::new();
        let mut cols = Vec::new();
        let mut kinds = String::new();
        let mut opens: Option<String> = None;
        for col in split_top(&body[cut + 2..], &["COMMA", "AND"]) {
            if !cols.is_empty() && !col.is_empty() && col[0].is_word(&["opening"]) {
                // , opening the "Shard" screen: a row opens its screen
                if col.len() != 3 || col[1].kind != "STR" || !col[2].is_word(&["screen"]) {
                    return self.err("Write it like: show a table of their shards with the columns name and zone, opening the \"Shard\" screen (each row opens the screen for its own shard).");
                }
                opens = Some(col[1].value.clone());
                continue;
            }
            if opens.is_some() {
                return self.err("Opening a screen goes at the end of the table: ..., opening the \"Shard\" screen.");
            }
            let (col, badge) = as_badge(col);
            kinds.push(if badge { 'b' } else { 't' });
            let names = self.kinds.match_field(col, 0);
            let Some((key, j)) = names.first().cloned() else {
                let pool: Vec<String> = self.kinds.fields.keys().filter(|f| !f.contains('_')).cloned().collect();
                let near = col.first().map(|t| did_you_mean(&t.value, pool.iter())).unwrap_or_default();
                return self.err(format!(
                    "There is no field \"{}\".{} The columns of a table are fields of what it shows.",
                    show(col),
                    near
                ));
            };
            let mut label = None;
            let mut col = col;
            let m = col.len();
            if m >= j + 2 && col[m - 2].is_word(&["as"]) && col[m - 1].kind == "STR" {
                // iops as "IOPS"
                label = Some(col[m - 1].value.clone());
                col = &col[..m - 2];
            }
            let written = col[..j].iter().map(|t| t.text.clone()).collect::<Vec<_>>().join(" ");
            heads.push(text(&label.unwrap_or_else(|| heading_of(&written))));
            cols.push((key, written, j, col));
        }
        let n = {
            let app = self.app.as_mut().unwrap();
            app.tables += 1;
            app.tables
        };
        let row_tok = Tok::word(&format!("__row{}", n), "row");
        let row = self.define(&row_tok);
        let mut cells: Vec<E> = vec![text(&kinds)];
        for (key, written, j, col) in cols {
            if j == col.len() {
                cells.push(ex(Ex::Concat(vec![field(row.clone(), &key, &written)])));
            } else {
                // iops with thousands separators: the field of the row, then the rest
                let mut v = col[..j].to_vec();
                v.push(Tok::word("of", "of"));
                v.push(row_tok.clone());
                v.extend(col[j..].iter().cloned());
                let v = Rc::new(v);
                self.keep.push(v.clone()); // memo keys point into it
                let e = self.one_expr(&v[..], "a column of the table")?;
                cells.push(ex(Ex::Concat(vec![e])));
            }
        }
        let mut args = vec![text(layout), row.clone(), items, ex(Ex::ListLit(heads)), ex(Ex::ListLit(cells))];
        if let Some(opens) = opens {
            args.push(builtin("app_href", vec![text(&opens), row]));
        }
        Ok(self.at(St::Eval(builtin("app_show", args))))
    }

    /// The name of an icon from the built-in set (runtime/icons.txt), checked.
    fn icon_name(&self, tok: &Tok) -> Res<String> {
        if tok.kind != "STR" {
            return self.err("Write the icon in quotes, like: with the icon \"shield\".");
        }
        let names = icon_names();
        if !names.contains(&tok.value) {
            let near = close_to(&tok.value.to_lowercase(), names.iter()).map(|c| format!(" Did you mean \"{}\"?", c)).unwrap_or_default();
            return self.err(format!("There is no icon \"{}\".{} The icons are: {}.", tok.value, near, names.join(", ")));
        }
        Ok(tok.value.clone())
    }

    /// ... with the icon "shield" at the end of a part: the part without it, and the icon's name ("" if none).
    fn icon_of<'t>(&self, toks: &'t [Tok]) -> Res<(&'t [Tok], String)> {
        let n = toks.len();
        if n >= 3 && toks[n - 3].is_word(&["with"]) && toks[n - 2].is_word(&["icon"]) {
            return Ok((&toks[..n - 3], self.icon_name(&toks[n - 1])?));
        }
        Ok((toks, String::new()))
    }

    fn app_piece(&mut self, toks: &[Tok]) -> Res<S> {
        let w = toks[0].value.clone();
        let (rest, sign) = if ICON_PIECES.contains(&w.as_str()) { self.icon_of(&toks[1..])? } else { (&toks[1..], String::new()) };
        let show = |p: &Parser, kind: &str, args: Vec<E>| -> S {
            let mut all = vec![text(kind)];
            all.extend(args);
            if !sign.is_empty() && kind != "card" && kind != "link card" {
                all.push(text(&sign));
            }
            p.at(St::Eval(builtin("app_show", all)))
        };
        match w.as_str() {
            "routemap" => {
                let fields=split_top(rest,&["COMMA"]);
                let help="Write: show a routemap label, latitude, longitude, opening the \"Delivery\" screen for delivery.";
                if !(4..=64).contains(&fields.len()) || fields.len()%4!=0 {return self.err(help);}
                let mut props=Vec::new();
                for stop in fields.chunks_exact(4) {
                    if !stop[3].first().is_some_and(|t| t.is_word(&["opening"])) {return self.err(help);}
                    for part in &stop[..3] { props.push(self.text_of(part,"a route stop property")?); }
                    props.push(self.screen_ref(&stop[3][1..])?);
                }
                Ok(show(self,"routemap",props))
            }
            "repeater" => {
                if rest.len() != 1 || rest[0].kind != "STR" {
                    return self.err("Write a repeater with the name of a record screen: show a repeater \"Address\".");
                }
                Ok(show(self, &w, vec![text(&rest[0].value)]))
            }
            "keyedpicker" => {
                let fields = split_top(rest, &["COMMA"]);
                if !(6..=20).contains(&fields.len()) {
                    return self.err("Write: show a keyedpicker key, value, label, event, and two or more Text options.");
                }
                let props = fields.into_iter().map(|prop| self.one_expr(prop, "the picker property")).collect::<Res<Vec<_>>>()?;
                Ok(show(self, "keyedpicker", props))
            }
            "heading" | "title" => {
                let t = self.text_of(rest, &format!("the {}", w))?;
                Ok(show(self, &w, vec![t]))
            }
            "popup" => {
                let t = self.text_of(rest, &format!("the {}", w))?;
                Ok(show(self, &w, vec![t]))
            }
            "card" => {
                if rest.is_empty() || !rest[0].is_word(&["with"]) {
                    return self.err("Write it like: show a card with the name of workout, the time of workout and the calories of workout.");
                }
                let mut kinds = String::new();
                let mut lines = Vec::new();
                let mut href: Option<E> = None;
                for part in split_top(&rest[1..], &["COMMA", "AND"]) {
                    if href.is_none() && !lines.is_empty() && !part.is_empty() && part[0].is_word(&["opening"]) {
                        // , opening the "Shard" screen for shard
                        href = Some(self.screen_ref(&part[1..])?);
                        continue;
                    }
                    if href.is_some() {
                        return self.err("Opening a screen goes at the end of the card: show a card with the name of shard, opening the \"Shard\" screen for shard.");
                    }
                    let (part, badge) = as_badge(part);
                    kinds.push(if badge { 'b' } else { 't' });
                    lines.push(self.text_of(part, "a line of the card")?);
                }
                if !sign.is_empty() {
                    kinds = format!("{}|{}", kinds, sign);
                }
                lines.insert(0, text(&kinds));
                if let Some(href) = href {
                    lines.insert(0, href);
                    return Ok(show(self, "link card", lines));
                }
                Ok(show(self, "card", lines))
            }
            "progress" => {
                let bad = "Write it like: show a progress ring of burned out of their goal with the label \"kcal\".";
                if rest.len() < 2 || !rest[0].is_word(&["ring"]) || !rest[1].is_word(&["of"]) {
                    return self.err(bad);
                }
                let b = &rest[2..];
                let Some(out) = (0..b.len().saturating_sub(1)).find(|&i| b[i].is_word(&["out"]) && b[i + 1].is_word(&["of"])) else {
                    return self.err(bad);
                };
                let lab = (out + 2..b.len().saturating_sub(1)).find(|&i| b[i].is_word(&["with"]) && b[i + 1].is_word(&["label"])).unwrap_or(b.len());
                let value = self.text_of(&b[..out], "how much is done")?;
                let total = self.text_of(&b[out + 2..lab], "how much there is to do")?;
                let label = if lab < b.len() { self.text_of(&b[lab + 2..], "the label")? } else { ex(Ex::Concat(vec![text("")])) };
                Ok(show(self, "ring", vec![value, total, label]))
            }
            "table" => self.table_piece(rest, "table"),
            "roster" => self.table_piece(rest, "list"),
            "stat" => {
                let cut = rest.iter().position(|t| t.is_word(&["with"]));
                let Some(cut) = cut.filter(|&c| c > 0) else {
                    return self.err("Write it like: show a stat \"Total time\" with the sum of minutes.");
                };
                let name = self.text_of(&rest[..cut], "the name of the stat")?;
                let value = self.text_of(&rest[cut + 1..], "the stat")?;
                Ok(show(self, "stat", vec![name, value]))
            }
            "picture" => {
                if rest.first().is_some_and(|t| t.kind != "STR") {
                    if let Some(cut) = rest.iter().position(|t| t.is_word(&["described"]))
                        .filter(|&cut| cut + 2 < rest.len() && rest[cut + 1].is_word(&["as"])) {
                        let source = self.text_of(&rest[..cut], "the picture address")?;
                        let alt = self.text_of(&rest[cut + 2..], "what the picture shows")?;
                        return Ok(show(self, "picture", vec![source, alt]));
                    }
                }
                if rest.is_empty() || rest[0].kind != "STR" {
                    return self.err("Write it like: show a picture \"logo.png\" described as \"The Tip logo\" (a file in the served folder, or an address).");
                }
                let written = rest[0].value.clone();
                let mut src = written.clone();
                if !(src.starts_with('/') || src.starts_with("http://") || src.starts_with("https://")) {
                    src = format!("/{}", src);
                }
                if rest.len() == 1 {
                    return self.err(format!(
                        "A picture needs words for people who can't see it: show a picture \"{}\" described as \"What it shows\". A picture that only decorates: show a picture \"{}\" as decoration.",
                        written, written
                    ));
                }
                if rest.len() == 3 && rest[1].is_word(&["as"]) && rest[2].is_word(&["decoration"]) {
                    return Ok(show(self, "picture", vec![text(&src), text("")]));
                }
                if rest.len() < 4 || !rest[1].is_word(&["described"]) || !rest[2].is_word(&["as"]) {
                    return self.err(format!(
                        "Write it like: show a picture \"{}\" described as \"What it shows\", or show a picture \"{}\" as decoration.",
                        written, written
                    ));
                }
                let alt = self.text_of(&rest[3..], "what the picture shows")?;
                Ok(show(self, "picture", vec![text(&src), alt]))
            }
            "link" => {
                let to = rest.iter().position(|t| t.kind == "TO");
                let Some(to) = to.filter(|&c| c > 0) else {
                    return self.err("Write it like: show a link \"Help\" to \"/help\".");
                };
                let words = self.text_of(&rest[..to], "the words of the link")?;
                if rest.len() > to + 2 && rest[to + 1].kind == "STR" && rest[to + 2].is_word(&["screen"]) {
                    // to the "X" screen
                    let address = self.screen_ref(&rest[to + 1..])?;
                    return Ok(show(self, "link", vec![words, address]));
                }
                let address = self.text_of(&rest[to + 1..], "the address")?;
                Ok(show(self, "link", vec![words, address]))
            }
            "button" => {
                let n = rest.len();
                if n >= 3 && rest[n - 2].is_word(&["sending"]) && rest[n - 1].kind == "STR" {
                    let words = self.text_of(&rest[..n - 2], "the words of the button")?;
                    return Ok(self.at(St::Eval(builtin("app_show", vec![
                        text("button"), text(&rest[n - 1].value), text(&sign), words,
                    ]))));
                }
                if rest.len() != 1 || rest[0].kind != "STR" {
                    return self.err("Write it like: show a button \"Save Workout\".");
                }
                Ok(show(self, "button", vec![text(&rest[0].value)]))
            }
            "box" => {
                let Some(kind) = box_kind(&self.raw_text) else {
                    return self.err("Write it like: show a text box \"Name\" as their name, or: show a number box \"Age\" as their age.");
                };
                if rest.len() < 3
                    || rest[0].kind != "STR"
                    || !rest[1].is_word(&["as"])
                    || (rest.len() > 3 && rest[2].value.starts_with(USER) && (rest[3].kind != "COMMA" || rest.len() == 4))
                {
                    return self.err(format!("Write it like: show a {} box \"Label\" as their value.", kind));
                }
                let short = kind.clone();
                let kind = format!("{} box", kind);
                if !rest[2].value.starts_with(USER) {
                    // show a text box "Name" as the name of the shard: it changes the shard
                    let cut = (2..rest.len()).find(|&i| rest[i].kind == "COMMA").unwrap_or(rest.len());
                    let v = self.one_expr(&rest[2..cut], "what the box changes")?;
                    if !matches!(v.k, Ex::Field { .. }) {
                        return self.err(format!(
                            "Write it like: show a {} box \"{}\" as their value, or on a screen for one shard: show a {} box \"{}\" as the name of the shard.",
                            short, rest[0].value, short, rest[0].value
                        ));
                    }
                    let mut args = vec![text(&rest[0].value), v];
                    args.extend(self.box_rules(&kind, &rest[0].value, if cut + 1 < rest.len() { &rest[cut + 1..] } else { &[] })?);
                    return Ok(show(self, &kind, args));
                }
                let v = self.their_var(Some(&rest[2]), &kind)?;
                let mut args = vec![text(&rest[0].value), v];
                args.extend(self.box_rules(&kind, &rest[0].value, if rest.len() > 4 { &rest[4..] } else { &[] })?);
                Ok(show(self, &kind, args))
            }
            "choice" => {
                let bad = "Write it like: show a choice \"Category\" of \"Cardio\", \"Strength\" and \"Yoga\" as their category.";
                let at = (2..rest.len().saturating_sub(1)).find(|&i| rest[i].is_word(&["as"]));
                let Some(at) = at.filter(|_| rest.len() >= 5 && rest[0].kind == "STR" && rest[1].is_word(&["of"])) else {
                    return self.err(bad);
                };
                let opts: Vec<&Tok> = rest[2..at].iter().filter(|t| !["COMMA", "AND", "OR"].contains(&t.kind.as_str())).collect();
                if opts.is_empty() || opts.iter().any(|t| t.kind != "STR") {
                    return self.err(bad);
                }
                let v = if at + 2 == rest.len() {
                    self.their_var(rest.last(), "choice")?
                } else {
                    // as the state of the shard: it changes the shard
                    let v = self.one_expr(&rest[at + 1..], "what the choice changes")?;
                    if !matches!(v.k, Ex::Field { .. }) {
                        return self.err(bad);
                    }
                    v
                };
                let mut args = vec![text(&rest[0].value), v];
                args.extend(opts.iter().map(|t| text(&t.value)));
                Ok(show(self, "choice", args))
            }
            _ => self.err(format!("I don't know how to show that. The parts of a screen are: {}.", PIECE_LIST)),
        }
    }

    fn app_var(&mut self, name: &str, display: &str) -> E {
        let full = format!("{}{}", USER, name);
        self.user_vars.entry(full.clone()).or_insert_with(|| display.to_string());
        self.make_var(&full)
    }

    /// Replace screens, taps and the start of the app with the rules of a site.
    fn lower_app(&mut self, root: Vec<S>) -> Res<Vec<S>> {
        let fail = |msg: String, node: &S| -> EngError { EngError::new(msg, node.line, &node.file) };
        let owned: Vec<_> = root.iter().filter_map(|s| {
            let St::Eval(e) = &s.k else { return None };
            Some((s, app_marker(e, "app_owned")?))
        }).collect();
        if self.app.as_ref().is_some_and(|app| app.email_links) {
            let marker = root.iter().find(|s| matches!(&s.k, St::Eval(e) if app_marker(e, "app_keeps").is_some()))
                .unwrap_or(&root[0]);
            if std::env::var("PLAIN_EXPERIMENTAL_OIDC").as_deref() == Ok("1") {
                return Err(fail("Email links cannot be combined with the OIDC preview.".into(), marker));
            }
            if let Some((s,_))=owned.first() {
                return Err(fail("Email links cannot be combined with owned or workspace records.".into(), s));
            }
            if let Some(room) = root.iter().find(|s| matches!(&s.k, St::Eval(e) if app_marker(e, "app_socket").is_some())) {
                return Err(fail("Email links cannot be combined with WebSocket rooms.".into(), room));
            }
            if !self.app.as_ref().unwrap().stored.is_empty() || walk(&root).iter().any(|s| matches!(s.k, St::Persist(_))) {
                return Err(fail("Email links currently require an in-memory app without stored lists.".into(), marker));
            }
            for s in walk(&root) {
                if &*s.file=="accounts.eng" || matches!(&s.k, St::Eval(e) if app_marker(e,"app_keeps").is_some()) {continue;}
                for e in stmt_exprs(&s) {
                    let mut all=Vec::new();
                    walk_expr(&e,&mut all);
                    if all.iter().any(|e| matches!(&e.k, Ex::Var(v) if v.scope=="global" && v.name=="accounts"
                        || matches!(v.name.strip_prefix(USER),Some("email"|"role"|"authversion"|"stagedconfirmation"|"stagedreset")))) {
                        return Err(fail("Use account guards; email links reserve account and session identity state.".into(),&s));
                    }
                }
            }
        }
        if owned.len() > 1 { return Err(fail("Declare at most one owned record collection per app.".into(), owned[1].0)); }
        if let Some((marker, args)) = owned.first() {
            if std::env::var("PLAIN_EXPERIMENTAL_OIDC").as_deref() == Ok("1") {
                return Err(fail("OIDC preview cannot be combined with email-owned records.".into(), marker));
            }
            let [_, name, key, owner, edit, role] = [0,1,2,3,4,5].map(|i| text_value(&args[i]));
            let app = self.app.as_ref().unwrap();
            if app.accounts.as_ref().is_none_or(|roles| !role.is_empty() && !roles.contains(&role))
                || !app.keeps.contains_key(&name) || app.stored.contains_key(&name)
            { return Err(fail("Owned records need accounts, a declared role if given, and a shared in-memory list.".into(), marker)); }
            let tenant = args.get(6).map(text_value).unwrap_or_default();
            let mut members = HashSet::new();
            if !tenant.is_empty() {
                let source = text_value(&args[7]);
                let id = |v:&str| !v.is_empty() && v.len()<=64 &&
                    v.bytes().all(|c|c.is_ascii_alphanumeric()||c==b'_'||c==b'-');
                let email = |v:&str| v.split_once('@').is_some_and(|(user,host)|
                    !user.is_empty() && user.len()<=64 && !host.is_empty() && host.len()<=128 &&
                    user.bytes().all(|c|c.is_ascii_lowercase()||c.is_ascii_digit()||b"_.+-".contains(&c)) &&
                    host.bytes().all(|c|c.is_ascii_lowercase()||c.is_ascii_digit()||b".-".contains(&c)));
                let mut credentials=HashSet::new();
                if source.len()>16384 || source.split(';').any(|row| {
                    let list: Vec<_> = row.split(',').collect();
                    list.len()!=4 || !email(list[0]) || !id(list[1]) || !id(list[2]) ||
                        !app.accounts.as_ref().unwrap().contains(&list[2].to_string()) ||
                        !list[3].strip_prefix("PLAIN_WORKSPACE_TOKEN_").is_some_and(|v|!v.is_empty() &&
                            v.len()<=48 && v.bytes().all(|c|c.is_ascii_uppercase()||c.is_ascii_digit()||c==b'_')) ||
                        !credentials.insert(list[3]) ||
                        !members.insert((list[0].to_string(),list[1].to_string()))
                }) || members.len()>128 {
                    return Err(fail("Workspaces need unique email,workspace,role,credential memberships using declared roles.".into(),marker));
                }
            }
            let named = |e: &E| matches!(&e.k, Ex::Var(v) if v.name == name && v.scope == "global");
            let mut known = HashSet::new();
            let mut first_kind: Option<String> = None;
            for stmt in &root {
                if Rc::ptr_eq(stmt, marker) || matches!(&stmt.k, St::Eval(e) if app_marker(e, "app_keeps").is_some()) { continue; }
                if let St::AddTo { target, expr, .. } = &stmt.k {
                    if named(target) {
                        let bad = || fail("Initialize owned records with the same kind and every field as literal text.".into(), stmt);
                        let Ex::New(kind,inits) = &expr.k else { return Err(bad()); };
                        if first_kind.as_ref().is_some_and(|first| first != &kind.name)
                            || [&key,&owner,&edit].iter().any(|name| !kind.fields.contains(name))
                            || !tenant.is_empty() && !kind.fields.contains(&tenant)
                            || kind.fields.iter().any(|f| !f.as_bytes().first().is_some_and(u8::is_ascii_lowercase)
                                || !f.bytes().all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c==b'_'))
                            || kind.fields.iter().any(|f| !inits.iter().any(|(name,_)| name==f))
                            || inits.iter().any(|(_,v)| !matches!(v.k, Ex::Text(_)))
                        { return Err(bad()); }
                        let value = |field: &str| inits.iter().find(|(f,_)| f==field).map(|(_,v)| text_value(v)).unwrap_or_default();
                        let id = value(&key);
                        let space=value(&tenant);
                        if !tenant.is_empty() && !members.contains(&(value(&owner),space.clone())) {
                            return Err(fail("A workspace record owner must be a member of its workspace.".into(),stmt));
                        }
                        if id.is_empty() || id.len()>64 || !id.bytes().all(|c|c.is_ascii_alphanumeric()||c==b'_'||c==b'-')
                            || !known.insert((space,id)) || value(&owner).is_empty()
                        { return Err(fail("Each owned record needs a unique address key and a nonempty owner.".into(), stmt)); }
                        first_kind = Some(kind.name.clone());
                        continue;
                    }
                }
                for st in walk(&[stmt.clone()]) {
                    for expr in stmt_exprs(&st) {
                        let mut all = Vec::new();
                        walk_expr(&expr, &mut all);
                        if all.iter().any(&named) {
                            return Err(fail("An owned list can only be accessed through its generated record routes.".into(), &st));
                        }
                        if all.iter().any(|e| matches!(&e.k, Ex::Var(v) if
                            &*st.file != "accounts.eng" && matches!(v.name.strip_prefix(USER), Some("email" | "role"))
                            || !tenant.is_empty() && v.name.strip_prefix(USER)==Some("__workspace epoch")))
                        {
                            return Err(fail("An app with owned records reserves the session identity for built-in accounts.".into(), &st));
                        }
                    }
                }
            }
            if known.is_empty() { return Err(fail("Initialize at least one owned record before the app starts.".into(), marker)); }
        }
        // the app keeps shards: one list every visitor shares, empty at first
        let mut kept_root: Vec<S> = Vec::new();
        let mut stored: Vec<(E, String, Kind, S)> = Vec::new();
        let mut onlys: Vec<S> = Vec::new();
        let mut apis = Vec::new();
        let mut versions: Vec<(String, S)> = Vec::new();
        let mut index_nodes = Vec::<S>::new();
        let mut sockets = Vec::new();
        for s in root {
            if let St::Eval(e) = &s.k {
                if let Some(args) = app_marker(e, "app_api_version") {
                    let version = text_value(&args[0]);
                    if versions.iter().any(|(known, _)| known == &version) {
                        return Err(fail(format!("The app already documents API version \"{version}\"."), &s));
                    }
                    versions.push((version, s.clone()));
                    continue;
                }
                if app_marker(e, "app_only").is_some() {
                    onlys.push(s.clone());
                    continue;
                }
                if app_marker(e, "app_socket").is_some() {
                    sockets.push(s.clone());
                    continue;
                }
                if app_marker(e, "app_api").is_some() || app_marker(e, "app_rest").is_some() || app_marker(e, "app_owned").is_some() || app_marker(e, "app_typed").is_some() {
                    apis.push(s.clone());
                    continue;
                }
                if app_marker(e, "app_index").is_some() {
                    index_nodes.push(s.clone());
                    continue;
                }
                if let Some(args) = app_marker(e, "app_keeps") {
                    for v in args {
                        kept_root.push(Rc::new(Stmt { line: s.line, file: s.file.clone(), authored_if: None, k: St::Assign { target: v.clone(), expr: ex(Ex::ListLit(vec![])) } }));
                        if let Ex::Var(r) = &v.k {
                            let app = self.app.as_ref().unwrap();
                            if let Some(file) = app.stored.get(&r.name) {
                                let kind = self.stored_kind(&r.name, &app.keeps[&r.name], &s)?;
                                stored.push((v.clone(), file.clone(), kind, s.clone()));
                            }
                        }
                    }
                    continue;
                }
            }
            kept_root.push(s);
        }
        let mut indexes = IndexMap::<String, IndexMap<(bool, Vec<String>), S>>::new();
        if let Some(node) = index_nodes.first() {
            let mutable_api = apis.iter().any(|s| matches!(&s.k, St::Eval(e)
                if app_marker(e, "app_owned").is_some() || app_marker(e, "app_rest").is_some() || app_marker(e, "app_typed").is_some()));
            if mutable_api || kept_root.iter().any(|s| is_job(s))
                || std::env::var("PLAIN_EXPERIMENTAL_ATOMIC_KEPT").as_deref() == Ok("1")
                || std::env::var("PLAIN_EXPERIMENTAL_OIDC").as_deref() == Ok("1") {
                return Err(fail(concat!("Model indexes are not combined with owned routes, mutable resources, schedules, ",
                                        "or the paired-write and OIDC previews.").into(), node));
            }
        }
        for node in index_nodes {
            let St::Eval(expr) = &node.k else { unreachable!() };
            let values: Vec<String> = app_marker(expr, "app_index").unwrap().iter().map(|e| {
                if let Ex::Text(t) = &e.k { t.clone() } else { unreachable!() }
            }).collect();
            let (name, unique, fields) = (&values[0], !values[1].is_empty(), &values[2..]);
            let Some((_, filename, kind, _)) = stored.iter().find(|(v, _, _, _)|
                matches!(&v.k, Ex::Var(r) if r.name == *name)) else {
                return Err(fail(format!("The indexed list \"{}\" must be kept in a database by the app.", name), &node));
            };
            if unique && stored.len() != 1 {
                return Err(fail("A unique index currently requires one kept database list in the app.".into(), &node));
            }
            if filename.is_empty() || filename == ":memory:" || filename.contains('\0')
                || filename.contains("://") || filename.to_ascii_lowercase().starts_with("file:") {
                return Err(fail("A model index needs an ordinary SQLite database filename, not a URI or temporary database.".into(), &node));
            }
            if fields.iter().collect::<std::collections::HashSet<_>>().len() != fields.len() {
                return Err(fail("An index cannot list the same field twice.".into(), &node));
            }
            for key in fields {
                if !kind.fields.contains(key) || matches!(key.as_str(), "_id" | "_order") {
                    return Err(fail(format!("There is no indexable field \"{}\" in the kept kind \"{}\".", key, kind.name), &node));
                }
            }
            if indexes.entry(name.clone()).or_default().insert((unique, fields.to_vec()), node.clone()).is_some() {
                return Err(fail("The same index is declared twice.".into(), &node));
            }
        }
        let root = kept_root;
        let keeps = self.app.as_ref().unwrap().keeps.clone();
        for st in walk(&root) {
            if let St::Eval(e) = &st.k {
                if app_marker(e, "app_index").is_some() {
                    return Err(fail("An app index is declared outside screens, taps and commands.".into(), &st));
                }
                if app_marker(e, "app_keeps").is_some() {
                    return Err(fail("What the app keeps is said once for the whole app, outside screens, taps and commands: the app keeps shards.".into(), &st));
                }
                if app_marker(e, "app_only").is_some() {
                    return Err(fail("Who can open a screen or tap a button is said once for the whole app, outside screens, taps and commands: only someone signed in can open the \"Today\" screen.".into(), &st));
                }
                if app_marker(e, "app_socket").is_some() {
                    return Err(fail("A WebSocket room is declared outside screens, taps and commands.".into(), &st));
                }
                if ["app_api", "app_rest", "app_owned", "app_api_version", "app_typed"].iter().any(|name| app_marker(e, name).is_some()) {
                    return Err(fail("An app API is declared outside screens, taps and commands.".into(), &st));
                }
            }
            for e in stmt_exprs(&st) {
                let mut all = Vec::new();
                walk_expr(&e, &mut all);
                for x in all {
                    if let Ex::Var(r) = &x.k {
                        if let Some(said) = r.name.strip_prefix(USER).and_then(|n| keeps.get(n)) {
                            return Err(fail(format!("The app keeps {} for every visitor, so they are no one's own: write the {}, not their {}.", said, said, said), &st));
                        }
                    }
                }
            }
        }
        let screens: Vec<S> = root.iter().filter(|s| is_app_handler(s) == Some("app_screen")).cloned().collect();
        let taps: Vec<S> = root.iter().filter(|s| is_app_handler(s) == Some("app_tap")).cloned().collect();
        let starts: Vec<S> = root.iter().filter(|s| is_app_handler(s) == Some("app_start")).cloned().collect();
        let rest: Vec<S> = root.iter().filter(|s| is_app_handler(s).is_none()).cloned().collect();
        if screens.is_empty() {
            if let Some(node) = apis.iter().find(|s| matches!(&s.k, St::Eval(e) if app_marker(e,"app_typed").is_some())) {
                return Err(fail("A checked API needs a Home screen.".into(),node));
            }
            if let Some(node) = taps.iter().chain(starts.iter()).next() {
                return Err(fail("An app needs at least one screen: on the \"Home\" screen ... that's all.".into(), node));
            }
            return self.keep_stored(root, &stored, &indexes);
        }
        if starts.len() > 1 {
            return Err(fail("\"When someone opens the app\" is written twice: keep one.".into(), &starts[1]));
        }
        let cond_of = |s: &S| -> String {
            match &s.k {
                St::Handler { cond, .. } => first_text(cond),
                _ => String::new(),
            }
        };
        let mut paths: IndexMap<String, String> = IndexMap::new();
        let mut names: IndexMap<String, String> = IndexMap::new();
        for s in &screens {
            let name = cond_of(s);
            if names.contains_key(&name) {
                return Err(fail(format!("The \"{}\" screen is written twice.", name), s));
            }
            let path = format!("/{}", app_slug(&name));
            if let Some(other) = paths.get(&path) {
                return Err(fail(format!("The screens \"{}\" and \"{}\" would have the same address {}: rename one.", other, name, path), s));
            }
            paths.insert(path.clone(), name.clone());
            names.insert(name, path);
        }
        let (nav, nav_line) = {
            let app = self.app.as_ref().unwrap();
            (app.nav.clone(), app.line)
        };
        // screen -> (the thing, its list, the field of its address)
        let mut records: IndexMap<String, (E, E, String)> = IndexMap::new();
        for s in &screens {
            if let St::Handler { cond, .. } = &s.k {
                if let Ex::Builtin(_, a) = &cond.k {
                    if a.len() == 4 {
                        let key = match &a[3].k {
                            Ex::Text(t) => t.clone(),
                            _ => String::new(),
                        };
                        records.insert(cond_of(s), (a[1].clone(), a[2].clone(), key));
                    }
                }
            }
        }
        let display = |e: &E| e.var().map(|r| r.display.clone()).unwrap_or_default();
        for item in &nav {
            if !names.contains_key(item) {
                self.line = nav_line;
                return self.err(format!(
                    "The navigation bar has \"{}\", but there is no \"{}\" screen.{}",
                    item,
                    item,
                    did_you_mean(item, names.keys())
                ));
            }
            if let Some(r) = records.get(item) {
                self.line = nav_line;
                let thing = display(&r.0);
                return self.err(format!(
                    "The \"{}\" screen shows one {}, so it can't be in the navigation bar: open it from a card, a table or a link, like show a card with ..., opening the \"{}\" screen for {}.",
                    item, thing, item, thing
                ));
            }
        }
        let mut homes: Vec<S> = screens.iter().filter(|s| !records.contains_key(&cond_of(s)) && &*s.file != "accounts.eng").cloned().collect();
        if homes.is_empty() {
            homes = screens.iter().filter(|s| !records.contains_key(&cond_of(s))).cloned().collect();
        }
        if homes.is_empty() {
            return Err(fail("Every screen shows one thing: an app needs a screen to start on, like on the \"Shards\" screen ... that's all.".into(), &screens[0]));
        }
        let home_name = cond_of(&homes[0]);
        // accounts: who can open a screen or tap a button
        let account_roles = self.app.as_ref().unwrap().accounts.clone();
        // ("screen" or "tap", its name) -> the roles that may ([] for anyone signed in)
        let mut guards: IndexMap<(String, String), Vec<String>> = IndexMap::new();
        for s in &onlys {
            let args = match &s.k {
                St::Eval(e) => app_marker(e, "app_only").unwrap().to_vec(),
                _ => unreachable!(),
            };
            let tv = |e: &E| match &e.k {
                Ex::Text(t) => t.clone(),
                _ => String::new(),
            };
            let (kind, name) = (tv(&args[0]), tv(&args[1]));
            let roles: Vec<String> = args[2..].iter().map(tv).collect();
            let Some(all_roles) = &account_roles else {
                return Err(fail("Only someone signed in can do it, so the app needs accounts: write the app has accounts (or: the app has accounts with the roles \"admin\" and \"member\").".into(), s));
            };
            if kind == "screen" && !names.contains_key(&name) {
                let all: Vec<String> = names.keys().cloned().collect();
                return Err(fail(format!("There is no \"{}\" screen.{} The screens are: {}.", name, did_you_mean(&name, all.iter()), all.join(", ")), s));
            }
            if kind == "screen" && (name == "Sign in" || name == "Sign up") {
                return Err(fail(format!("Everyone can open the \"{}\" screen: it is how they sign in.", name), s));
            }
            for r in &roles {
                if !all_roles.contains(r) {
                    return Err(fail(format!("There is no role \"{}\": the roles are {}. Name them like: the app has accounts with the roles \"admin\" and \"member\".", r, quoted_list(all_roles)), s));
                }
            }
            if guards.contains_key(&(kind.clone(), name.clone())) {
                return Err(fail(
                    if kind == "screen" { format!("Who can open the \"{}\" screen is said twice: keep one.", name) } else { format!("Who can tap \"{}\" is said twice: keep one.", name) },
                    s,
                ));
            }
            guards.insert((kind, name), roles);
        }
        // whether the visitor may open the screen or tap the button
        let allowed = |p: &mut Parser, roles: &[String]| -> E {
            if roles.is_empty() {
                return cmp("!=", p.app_var("email", "their email"), text(""));
            }
            let mut tests: Vec<E> = roles.iter().map(|r| cmp("==", p.app_var("role", "their role"), text(r))).collect();
            if tests.len() == 1 { tests.remove(0) } else { logic("or", tests) }
        };
        let mut tap_allowed: IndexMap<String, E> = IndexMap::new();
        for ((kind, name), roles) in &guards {
            if kind == "tap" {
                let e = allowed(self, roles);
                tap_allowed.insert(name.clone(), e);
            }
        }
        let piece = |kind: &str, parts: Vec<E>| -> E { builtin("app_piece", vec![text(kind), ex(Ex::ListLit(parts))]) };
        let at = |k: St, src: &S| -> S { Rc::new(Stmt { line: src.line, file: src.file.clone(), authored_if: None, k }) };
        let mut buttons: IndexMap<String, Vec<String>> = IndexMap::new();
        let mut inputs: IndexMap<String, Vec<Input>> = IndexMap::new();
        // a box on a screen: its kind, the value it is kept in, the name of its field, what it checks, and the field of
        // the screen's thing it changes
        type Input = (String, E, String, Vec<String>, Option<E>);

        fn rule_offsets(rules: &[E]) -> Vec<usize> {
            let mut offsets = vec![];
            let mut i = 0;
            while i < rules.len() {
                offsets.push(i);
                i += match text_value(&rules[i]).as_str() {
                    "required" | "number" => 2,
                    "like" | "matching" => 3,
                    _ => 4,
                };
            }
            offsets
        }
        struct Ctx<'n> {
            screens: &'n [S],
            keyed: &'n HashSet<String>,
            inline_parent: &'n IndexMap<String, String>,
            inline_bodies: &'n RefCell<IndexMap<String, Vec<S>>>,
            live_choices: &'n IndexMap<String, (E, String, Vec<String>, E)>,
            live_branches: &'n IndexMap<usize, (E, E, E)>,
            records: &'n IndexMap<String, (E, E, String)>, // the screens for one thing
            removing: &'n HashSet<String>,                 // the taps that remove the thing of their screen
            edits: &'n IndexMap<String, Vec<String>>,      // screen -> the values of its boxes that change its thing
            names: &'n IndexMap<String, String>,
            asks: &'n IndexMap<String, E>, // label -> the question asked before its tap (ask "..." first)
            checked: &'n IndexMap<String, IndexMap<String, String>>, // screen -> its boxes that check: name -> field
            used: &'n IndexMap<String, HashSet<String>>, // label -> the names its tap reads or changes
            shown_on: &'n IndexMap<String, Vec<String>>, // a part of one's own -> the screens it is shown on
            tap_allowed: &'n IndexMap<String, E>,         // label -> who may tap it (the button is shown only to them)
        }
        // the screens a part is on: its own screen, or those that show a part of one's own ("\0" and its name)
        fn screens_of(ctx: &Ctx, screen: &str) -> Vec<String> {
            match screen.strip_prefix('\0') {
                Some(part) => ctx.shown_on.get(part).cloned().unwrap_or_default(),
                None => vec![screen.to_string()],
            }
        }
        fn field_of(v: &E) -> String {
            let vname = match &v.k {
                Ex::Var(r) => r.name[USER.len()..].to_string(),
                _ => String::new(),
            };
            format!("f-{}", app_slug(&vname))
        }
        // the address of the screen for one thing: /shard/SHD-12
        fn href(p: &Parser, ctx: &Ctx, name: &str, thing: E) -> E {
            let key = &ctx.records[name].2;
            let part = builtin("path_part", vec![ex(Ex::Concat(vec![field(thing, key, &p.kinds.display_of(key))]))]);
            builtin("join", vec![ex(Ex::ListLit(vec![text(&format!("{}/", ctx.names[name])), part])), text("")])
        }
        // the "Shard" screen for shard -> its address
        fn resolve(p: &Parser, ctx: &Ctx, e: &E, node: &S) -> Res<E> {
            let args = app_marker(e, "app_href").unwrap();
            let name = text_value(&args[0]);
            let fail = |msg: String| -> EngError { EngError::new(msg, node.line, &node.file) };
            let Some(path) = ctx.names.get(&name) else {
                let all: Vec<String> = ctx.names.keys().cloned().collect();
                let near = did_you_mean(&name, all.iter());
                return Err(fail(format!("There is no \"{}\" screen.{} The screens are: {}.", name, near, all.join(", "))));
            };
            if let Some(r) = ctx.records.get(&name) {
                let thing = r.0.var().map(|v| v.display.clone()).unwrap_or_default();
                if args.len() < 2 {
                    return Err(fail(format!("The \"{}\" screen shows one {}: say which, like the \"{}\" screen for {}.", name, thing, name, thing)));
                }
                return Ok(href(p, ctx, &name, args[1].clone()));
            }
            if args.len() > 1 {
                return Err(fail(format!("The \"{}\" screen is not for one thing: write the \"{}\" screen.", name, name)));
            }
            Ok(text(path))
        }
        fn editing(p: &mut Parser, sc: &str) -> E {
            p.app_var(&format!("__editing {}", app_slug(sc)), &format!("their changes on {}", sc))
        }
        // a box that changes a field of the screen's thing keeps what is typed here first
        fn route_key(p: &Parser, ctx: &Ctx, sc: &str, rec: &E) -> E {
            let key = &ctx.records[sc].2;
            builtin("path_part", vec![ex(Ex::Concat(vec![field(rec.clone(), key, &p.kinds.display_of(key))]))])
        }
        fn row_join(parts: Vec<E>) -> E {
            builtin("join", vec![ex(Ex::ListLit(parts)), text("")])
        }
        fn row_name(p: &Parser, ctx: &Ctx, sc: &str, rec: &E, label: &str) -> E {
            row_join(vec![text("r"), route_key(p, ctx, sc, rec), text("|"), text(label)])
        }
        fn draft_table(p: &mut Parser, sc: &str, slot: &str) -> E {
            p.app_var(&format!("__draft {} {}", app_slug(sc), slot), &format!("their draft {} on {}", slot, sc))
        }
        fn draft_value(p: &mut Parser, ctx: &Ctx, sc: &str, rec: &E, slot: &str) -> E {
            lookup(draft_table(p, sc, slot), href(p, ctx, sc, rec.clone()), false)
        }
        fn draft_known(p: &mut Parser, ctx: &Ctx, sc: &str, rec: &E) -> E {
            builtin("known", vec![draft_table(p, sc, "active"), href(p, ctx, sc, rec.clone())])
        }
        fn edit_of(p: &mut Parser, sc: &str, f: &E) -> E {
            let key = match &f.k {
                Ex::Field { field, .. } => field.clone(),
                _ => String::new(),
            };
            let shown = p.kinds.display_of(&key);
            p.app_var(&format!("__edit {} {}", app_slug(sc), key), &format!("their change to the {}", shown))
        }
        fn is_tab(s: &S) -> bool {
            match &s.k {
                St::Handler { cond, .. } => app_marker(cond, "app_layout").is_some_and(|a| matches!(&a[0].k, Ex::Text(t) if t == "tab")),
                _ => false,
            }
        }
        fn text_value(e: &E) -> String {
            match &e.k {
                Ex::Text(t) => t.clone(),
                _ => String::new(),
            }
        }
        fn convert(
            p: &mut Parser,
            ctx: &Ctx,
            stmts: Vec<S>,
            place: &str,
            screen: &str,
            buttons: &mut IndexMap<String, Vec<String>>,
            inputs: &mut IndexMap<String, Vec<Input>>,
        ) -> Res<Vec<S>> {
            let at = |k: St, src: &S| -> S { Rc::new(Stmt { line: src.line, file: src.file.clone(), authored_if: None, k }) };
            let piece = |kind: &str, parts: Vec<E>| -> E { builtin("app_piece", vec![text(kind), ex(Ex::ListLit(parts))]) };
            let fail = |msg: String, node: &S| -> EngError { EngError::new(msg, node.line, &node.file) };
            let mut out = Vec::new();
            let all = stmts.clone();
            for (i, s) in stmts.into_iter().enumerate() {
                if let Some((left, right, rec)) = ctx.live_branches.get(&(Rc::as_ptr(&s) as usize)) {
                    let St::If { then, .. } = &s.k else { unreachable!(); };
                    let field = &ctx.live_choices[screen].1;
                    let name = row_name(p, ctx, screen, rec, field);
                    let reply = |kind: &str, parts: Vec<E>| at(St::Reply { parts: vec![piece(kind, parts)], buttons: vec![] }, &s);
                    let branch = |value: E| at(St::If {
                        cond: cmp("==", value, right.clone()),
                        then: body(vec![reply("dependent start", vec![name.clone(), right.clone()])]),
                        else_: RefCell::new(Some(vec![reply("dependent start", vec![name.clone(), right.clone(), text("hidden")])])),
                    }, &s);
                    let cond = draft_known(p, ctx, screen, rec);
                    let draft = draft_value(p, ctx, screen, rec, field);
                    out.push(at(St::If { cond, then: body(vec![branch(draft)]), else_: RefCell::new(Some(vec![branch(left.clone())])) }, &s));
                    out.extend(convert(p, ctx, then.borrow().clone(), place, screen, buttons, inputs)?);
                    out.push(reply("dependent end", vec![]));
                    continue;
                }
                if let St::CallStmt(c) = &s.k {
                    if let Ex::Call { func, .. } = &c.k {
                        let sig = func.borrow().clone();
                        if sig.part && place != "screen" && place != "part" {
                            return Err(fail(
                                format!("\"{}\" is a part of your own: it is shown on a screen, so put it in on the \"...\" screen (or in another part of your own).", sig.display),
                                &s,
                            ));
                        }
                    }
                }
                if let St::Eval(e) = &s.k {
                    if app_marker(e, "app_ask").is_some() {
                        return Err(fail("Ask \"...\" first goes at the start of when someone taps \"...\": the question is asked before the tap does anything.".into(), &s));
                    }
                    if let Some(args) = app_marker(e, "app_show") {
                        let kind = match &args[0].k {
                            Ex::Text(t) => t.clone(),
                            _ => String::new(),
                        };
                        let args = &args[1..];
                        if kind == "popup" {
                            if place == "screen" || place == "top" || place == "part" {
                                return Err(fail("A popup is shown after a tap: put \"show a popup\" in when someone taps \"...\".".into(), &s));
                            }
                            let v = p.app_var("__popup", "their popup");
                            out.push(at(St::Assign { target: v, expr: args[0].clone() }, &s));
                            continue;
                        }
                        if place != "screen" && place != "part" {
                            let shown = if kind == "ring" { "progress ring" } else { kind.as_str() };
                            return Err(fail(
                                format!("A {} is shown on a screen: put it in on the \"...\" screen, or in a part of your own (to show a shard tile for a shard ... that's all).", shown),
                                &s,
                            ));
                        }
                        // the words of the part when they are written in the program ("Save", or "Save" made into text)
                        let said = match args.first().map(|a| &a.k) {
                            Some(Ex::Text(t)) => Some(t.trim().to_string()),
                            Some(Ex::Concat(xs)) if xs.len() == 1 => match &xs[0].k {
                                Ex::Text(t) => Some(t.trim().to_string()),
                                _ => None,
                            },
                            _ => None,
                        };
                        if said.as_deref() == Some("") && WORDED.contains(&kind.as_str()) {
                            return Err(fail(format!("A {} needs words: they are what people read and what a screen reader says.", kind), &s));
                        }
                        if let Some(w) = said.as_ref().filter(|_| kind == "link") {
                            if VAGUE_LINKS.contains(&w.to_lowercase().trim_matches(|c| " .!?:".contains(c))) {
                                return Err(fail(
                                    format!("A link says where it goes: \"{}\" says nothing on its own, and screen readers list links by their words. Write it like: show a link \"Pricing\" to \"/pricing\".", w),
                                    &s,
                                ));
                            }
                        }
                        if kind.ends_with(" chart") {
                            // the points of the chart are worked out on the screen
                            out.push(at(St::Reply { parts: vec![piece("chart start", vec![args[1].clone()])], buttons: vec![] }, &s));
                            out.push(at(St::Reply { parts: vec![builtin("app_piece", vec![text(&kind), args[0].clone()])], buttons: vec![] }, &s));
                            out.push(at(St::Reply { parts: vec![piece("chart end", vec![])], buttons: vec![] }, &s));
                            continue;
                        }
                        if kind == "table" || kind == "list" {
                            let prefix = if kind == "table" { "table" } else { "list" };
                            let list_of = |e: &E| match &e.k {
                                Ex::ListLit(xs) => xs.clone(),
                                _ => vec![],
                            };
                            let line = if args.len() == 4 {
                                piece(&format!("{prefix} row"), list_of(&args[3]))
                            } else {
                                // each row opens its screen
                                let mut cells = vec![resolve(p, ctx, &args[4], &s)?];
                                cells.extend(list_of(&args[3]));
                                piece(&format!("{prefix} link row"), cells)
                            };
                            out.push(at(St::Reply { parts: vec![piece(&format!("{prefix} start"), list_of(&args[2]))], buttons: vec![] }, &s));
                            let row = at(St::Reply { parts: vec![line], buttons: vec![] }, &s);
                            out.push(at(
                                St::ForEach { var: args[0].clone(), items: args[1].clone(), body: body(vec![row]), kind: RefCell::new(String::new()) },
                                &s,
                            ));
                            out.push(at(St::Reply { parts: vec![piece(&format!("{prefix} end"), vec![])], buttons: vec![] }, &s));
                            continue;
                        }
                        if kind == "repeater" {
                            let target = text_value(&args[0]);
                            let (rec, items, _) = ctx.records[&target].clone();
                            let mut row = ctx.inline_bodies.borrow()[&target].clone();
                            let count = p.app_var(&format!("__inline count {}", app_slug(&target)), "their repeated row count");
                            let mut inside = vec![at(St::If { cond: cmp(">=", count.clone(), num(24)), then: body(vec![at(St::Break, &s)]), else_: RefCell::new(None) }, &s),
                                at(St::Assign { target: count.clone(), expr: ex(Ex::Bin("+".into(), count.clone(), num(1))) }, &s)];
                            inside.append(&mut row);
                            out.push(at(St::Assign { target: count, expr: num(0) }, &s));
                            out.push(at(St::ForEach { var: rec, items, body: body(inside), kind: RefCell::new(String::new()) }, &s));
                            continue;
                        }
                        let parts: Vec<E> = if kind == "button" {
                            let label = match &args[0].k {
                                Ex::Text(t) => t.clone(),
                                _ => String::new(),
                            };
                            let on = buttons.entry(label.clone()).or_default();
                            for sc in screens_of(ctx, screen) {
                                if !on.contains(&sc) {
                                    on.push(sc);
                                }
                            }
                            let mut parts = vec![args.get(2).cloned().unwrap_or_else(|| text(&label)), text(&format!("/tap/{}", app_slug(&label)))];
                            if ctx.inline_parent.contains_key(screen) {
                                parts[1] = row_join(vec![parts[1].clone(), text("/r"), route_key(p, ctx, screen, &ctx.records[screen].0)]);
                            }
                            parts.extend(args.get(1).cloned()); // and its icon
                            if let Some(q) = ctx.asks.get(&label) {
                                // the question asked before the tap: worked out when the screen is made
                                while parts.len() < 3 {
                                    parts.push(text(""));
                                }
                                parts.push(q.clone());
                            }
                            let mut boxes: IndexMap<String, String> = IndexMap::new();
                            for sc in screens_of(ctx, screen) {
                                for (n, f) in ctx.checked.get(&sc).into_iter().flatten() {
                                    boxes.insert(n.clone(), f.clone());
                                }
                            }
                            let mut saved: HashSet<String> = HashSet::new();
                            if !ctx.removing.contains(&label) {
                                for sc in screens_of(ctx, screen) {
                                    saved.extend(ctx.edits.get(&sc).into_iter().flatten().cloned());
                                }
                            }
                            if !boxes.is_empty() {
                                // the boxes of its screens its tap uses, checked first
                                let used = ctx.used.get(&label);
                                let fields: Vec<String> =
                                    boxes.iter().filter(|(n, _)| used.is_some_and(|u| u.contains(*n)) || saved.contains(*n)).map(|(_, f)| f.clone()).collect();
                                while parts.len() < 4 {
                                    parts.push(text(""));
                                }
                                if ctx.inline_parent.contains_key(screen) && !fields.is_empty() {
                                    let mut names = Vec::new();
                                    for f in fields {
                                        if !names.is_empty() { names.push(text(" ")); }
                                        names.push(row_name(p, ctx, screen, &ctx.records[screen].0, &f));
                                    }
                                    parts.push(row_join(names));
                                } else {
                                    parts.push(text(&if fields.is_empty() { "none".to_string() } else { fields.join(" ") }));
                                }
                            }
                            if ctx.removing.contains(&label) {
                                // its tap removes the thing of its screen
                                while parts.len() < 5 {
                                    parts.push(text(""));
                                }
                                parts.push(text("danger"));
                            }
                            parts
                        } else if (kind.ends_with(" box") || kind == "choice") && matches!(args[1].k, Ex::Field { .. }) {
                            // a box (or a choice) that changes the thing of the screen
                            let f = args[1].clone();
                            let rec = if place == "screen" { ctx.records.get(screen).map(|r| r.0.clone()) } else { None };
                            let label = text_value(&args[0]);
                            let obj_name = match &f.k {
                                Ex::Field { obj, .. } => obj.var().map(|r| r.name.clone()),
                                _ => None,
                            };
                            let fkey = match &f.k {
                                Ex::Field { field, .. } => field.clone(),
                                _ => String::new(),
                            };
                            match &rec {
                                None => {
                                    return Err(fail(
                                        format!("A box changes a field of the thing a screen is for: on the \"Shard\" screen for a shard in their shards by its code, show a {} \"{}\" as the name of the shard. Elsewhere a box keeps a value of the visitor: as their name.", kind, label),
                                        &s,
                                    ))
                                }
                                Some(r) if obj_name.as_deref() != r.var().map(|v| v.name.as_str()) => {
                                    let thing = r.var().map(|v| v.display.clone()).unwrap_or_default();
                                    return Err(fail(
                                        format!("A box on the \"{}\" screen changes the {} it shows: show a {} \"{}\" as the {} of the {}.", screen, thing, kind, label, p.kinds.display_of(&fkey), thing),
                                        &s,
                                    ));
                                }
                                _ => {}
                            }
                            let rec = rec.unwrap();
                            let temp = edit_of(p, screen, &f);
                            let field = field_of(&temp);
                            let mut rules: Vec<E> = if kind != "choice" { args[2..].to_vec() } else { vec![] };
                            for i in rule_offsets(&rules) {
                                if text_value(&rules[i]) != "matching" { continue; }
                                let target = text_value(&rules[i + 1]);
                                let candidates: Vec<E> = ctx.screens.iter().filter(|node| {
                                    matches!(&node.k, St::Handler { cond, .. } if app_marker(cond, "app_screen").is_some_and(|a| text_value(&a[0]) == screen))
                                }).flat_map(|node| match &node.k { St::Handler { body, .. } => body.borrow().clone(), _ => vec![] }).filter_map(|node| {
                                    let St::Eval(e) = &node.k else { return None; };
                                    let a = app_marker(e, "app_show")?;
                                    if text_value(&a[0]) == "text box" && text_value(&a[1]) == target && matches!(&a[2].k, Ex::Field { .. }) {
                                        Some(a[2].clone())
                                    } else { None }
                                }).collect();
                                if candidates.len() != 1 || matches!(&candidates[0].k, Ex::Field { field, .. } if field == &fkey) {
                                    return Err(fail("A matching check names one different top-level text box on the same record screen.".into(), &s));
                                }
                                rules[i + 1] = text(&field_of(&edit_of(p, screen, &candidates[0])));
                            }
                            let opts: Vec<E> = if kind == "choice" { args[2..].to_vec() } else { vec![] };
                            inputs.entry(screen.to_string()).or_default().push((kind.clone(), temp.clone(), field.clone(),
                                rules.iter().chain(opts.iter()).map(text_value).collect(), Some(f.clone())));
                            let keyed = ctx.keyed.contains(screen);
                            if keyed && fkey == ctx.records[screen].2 {
                                return Err(fail("A matching record form must not edit its record key.".into(), &s));
                            }
                            let draft = if keyed { draft_value(p, ctx, screen, &rec, &field) } else { temp };
                            let problem = if rules.is_empty() {
                                None
                            } else {
                                Some(if keyed { draft_value(p, ctx, screen, &rec, &format!("{} problem", field)) }
                                     else { p.app_var(&format!("__problem {}", &field[2..]), &format!("their problem with {}", &field[2..])) })
                            };
                            let inline = ctx.inline_parent.contains_key(screen);
                            let render_name = if inline { row_name(p, ctx, screen, &rec, &field) } else { text(&field) };
                            let mut render_rules = rules.clone();
                            if inline {
                                for i in rule_offsets(&rules) {
                                    if text_value(&rules[i]) == "matching" {
                                        render_rules[i + 1] = row_name(p, ctx, screen, &rec, &text_value(&rules[i + 1]));
                                    }
                                }
                            }
                            let made_box = |value: E, draft: bool| -> S {
                                let mut parts = vec![args[0].clone(), render_name.clone(), ex(Ex::Concat(vec![value]))];
                                if let Some(pr) = &problem {
                                    parts.push(ex(Ex::Concat(vec![if draft { pr.clone() } else { text("") }])));
                                    parts.extend(render_rules.iter().cloned());
                                }
                                parts.extend(opts.iter().cloned());
                                at(St::Reply { parts: vec![piece(&kind, parts)], buttons: vec![] }, &s)
                            };
                            let cond = if keyed { draft_known(p, ctx, screen, &rec) } else { cmp("==", editing(p, screen), href(p, ctx, screen, rec.clone())) };
                            out.push(at(St::If { cond, then: body(vec![made_box(draft, true)]), else_: RefCell::new(Some(vec![made_box(f, false)])) }, &s));
                            continue;
                        } else if kind == "text box" && rule_offsets(&args[2..]).iter().any(|i| text_value(&args[i + 2]) == "matching") {
                            return Err(fail("A matching check needs a text box editing a field on a record screen.".into(), &s));
                        } else if kind == "file box" {
                            let v = args[1].clone();
                            let field = field_of(&v);
                            let limits = args[2..].iter().map(text_value).collect::<Vec<_>>();
                            for sc in screens_of(ctx, screen) {
                                inputs.entry(sc).or_default().push((kind.clone(), v.clone(), field.clone(), limits.clone(), None));
                            }
                            let mut parts = vec![args[0].clone(), text(&field)];
                            parts.extend(args[2..].iter().cloned());
                            parts
                        } else if kind.ends_with(" box") && args.len() > 2 {
                            // a box that checks what is typed
                            let v = args[1].clone();
                            let field = field_of(&v);
                            let problem = p.app_var(&format!("__problem {}", &field[2..]), &format!("their problem with {}", &field[2..]));
                            let rules: Vec<String> = args[2..].iter().map(text_value).collect();
                            for sc in screens_of(ctx, screen) {
                                inputs.entry(sc).or_default().push((kind.clone(), v.clone(), field.clone(), rules.clone(), None));
                            }
                            let mut parts = vec![args[0].clone(), text(&field), ex(Ex::Concat(vec![v])), ex(Ex::Concat(vec![problem.clone()]))];
                            parts.extend(args[2..].iter().cloned());
                            out.push(at(St::Reply { parts: vec![piece(&kind, parts)], buttons: vec![] }, &s));
                            out.push(at(St::Assign { target: problem, expr: text("") }, &s)); // the message is shown once
                            continue;
                        } else if kind.ends_with(" box") || kind == "choice" {
                            let v = args[1].clone();
                            let field = field_of(&v);
                            for sc in screens_of(ctx, screen) {
                                inputs.entry(sc).or_default().push((kind.clone(), v.clone(), field.clone(),
                                    args[2..].iter().map(text_value).collect(), None));
                            }
                            let mut parts = vec![args[0].clone(), text(&field), ex(Ex::Concat(vec![v]))];
                            parts.extend(args[2..].iter().cloned());
                            parts
                        } else {
                            // the "Shard" screen for shard -> its address
                            let mut parts = Vec::new();
                            for a in args {
                                parts.push(if app_marker(a, "app_href").is_some() { resolve(p, ctx, a, &s)? } else { a.clone() });
                            }
                            parts
                        };
                        let mut shown = at(St::Reply { parts: vec![piece(&kind, parts)], buttons: vec![] }, &s);
                        if kind == "button" {
                            if let Some(ok) = ctx.tap_allowed.get(&text_value(&args[0])) {
                                // shown only to those who may tap it
                                shown = at(St::If { cond: ok.clone(), then: body(vec![shown]), else_: RefCell::new(None) }, &s);
                            }
                        }
                        out.push(shown);
                        continue;
                    }
                    if let Some(args) = app_marker(e, "app_goto") {
                        let name = match &args[0].k {
                            Ex::Text(t) => t.clone(),
                            _ => String::new(),
                        };
                        if !ctx.names.contains_key(&name) {
                            let all: Vec<String> = ctx.names.keys().cloned().collect();
                            let near = did_you_mean(&name, all.iter());
                            return Err(fail(format!("There is no \"{}\" screen.{} The screens are: {}.", name, near, all.join(", ")), &s));
                        };
                        if place == "top" || place == "part" {
                            return Err(fail(format!("Going to a screen works after a tap: put go to the \"{}\" screen in when someone taps \"...\".", name), &s));
                        }
                        let to = resolve(p, ctx, &builtin("app_href", args.to_vec()), &s)?;
                        out.push(at(St::Eval(builtin("redirect", vec![to])), &s));
                        continue;
                    }
                }
                if let St::Handler { cond, body } = &s.k {
                    if let Some(args) = app_marker(cond, "app_layout") {
                        let kind = text_value(&args[0]);
                        if place != "screen" && place != "part" {
                            let what = match kind.as_str() {
                                "tab" => "Tabs are shown on a screen: put them",
                                "fold" => "A section that opens and closes is shown on a screen: put it",
                                "dialog" => "A dialog is shown on a screen: put it",
                                _ => "Side by side and columns arrange the parts of a screen: put them",
                            };
                            return Err(fail(format!("{} in on the \"...\" screen.", what), &s));
                        }
                        let reply = |kind: &str, parts: Vec<E>| at(St::Reply { parts: vec![piece(kind, parts)], buttons: vec![] }, &s);
                        let b = body.borrow().clone();
                        if kind == "fragment" && b.iter().any(|st| match &st.k {
                            St::Print(_) => false,
                            St::Eval(e) => !app_marker(e, "app_show").is_some_and(|parts| {
                                matches!(text_value(&parts[0]).as_str(), "heading" | "stat" | "badge")
                            }),
                            _ => true,
                        }) {
                            return Err(fail("A live fragment can contain only display text, headings, stats and badges.".into(), &s));
                        }
                        if kind == "tab" {
                            let first = i == 0 || !is_tab(&all[i - 1]);
                            let last = i + 1 == all.len() || !is_tab(&all[i + 1]);
                            if first {
                                let mut run: Vec<String> = Vec::new();
                                for t in &all[i..] {
                                    if !is_tab(t) {
                                        break;
                                    }
                                    let label = match &t.k {
                                        St::Handler { cond, .. } => text_value(&app_marker(cond, "app_layout").unwrap()[1]),
                                        _ => String::new(),
                                    };
                                    if run.contains(&label) {
                                        return Err(fail(format!("The \"{}\" tab is written twice in these tabs.", label), t));
                                    }
                                    run.push(label);
                                }
                                if run.len() < 2 {
                                    return Err(fail(
                                        format!("Tabs come in twos or more: after in the \"{}\" tab ... that's all, write the next one, like in the \"Settings\" tab ... that's all.", run[0]),
                                        &s,
                                    ));
                                }
                                out.push(reply("tabs start", run.iter().map(|x| text(x)).collect()));
                            }
                            out.push(reply("tab start", vec![text(if first { "first" } else { "" })]));
                            out.extend(convert(p, ctx, b, place, screen, buttons, inputs)?);
                            out.push(reply("tab end", vec![]));
                            if last {
                                out.push(reply("tabs end", vec![]));
                            }
                            continue;
                        }
                        let (start, end, parts) = match kind.as_str() {
                            "fold" => ("fold start", "fold end", args[1..].to_vec()),
                            "fragment" => ("fragment start", "fragment end", args[1..].to_vec()),
                            "dialog" => ("dialog start", "dialog end", args[1..].to_vec()),
                            _ => ("group start", "group end", vec![args[0].clone()]),
                        };
                        out.push(reply(start, parts));
                        out.extend(convert(p, ctx, b, place, screen, buttons, inputs)?);
                        out.push(reply(end, vec![]));
                        continue;
                    }
                }
                if let St::Print(parts) = &s.k {
                    if place == "screen" || place == "part" {
                        out.push(at(St::Reply { parts: vec![piece("text", vec![ex(Ex::Concat(parts.clone()))])], buttons: vec![] }, &s));
                        continue;
                    }
                }
                match &s.k {
                    St::FuncDef(sig) => {
                        // only a part of one's own shows parts; it is on the screens that show it
                        let b = sig.body.borrow().clone();
                        let nb = if sig.part {
                            convert(p, ctx, b, "part", &format!("\0{}", sig.name), buttons, inputs)?
                        } else {
                            convert(p, ctx, b, "top", "", buttons, inputs)?
                        };
                        *sig.body.borrow_mut() = nb;
                    }
                    St::Repeat { body, .. } | St::While { body, .. } | St::ForEach { body, .. } | St::ForRange { body, .. } | St::Handler { body, .. } => {
                        let b = body.borrow().clone();
                        let nb = convert(p, ctx, b, place, screen, buttons, inputs)?;
                        *body.borrow_mut() = nb;
                    }
                    St::If { cond, then, else_ } => {
                        let t = then.borrow().clone();
                        let mut nt = convert(p, ctx, t, place, screen, buttons, inputs)?;
                        if (place == "screen" || place == "part") && is_empty_test(cond) {
                            // when their shards are empty, say "No shards yet": what a screen shows when there is nothing yet
                            nt.insert(0, at(St::Reply { parts: vec![piece("group start", vec![text("empty")])], buttons: vec![] }, &s));
                            nt.push(at(St::Reply { parts: vec![piece("group end", vec![])], buttons: vec![] }, &s));
                        }
                        *then.borrow_mut() = nt;
                        let e = else_.borrow().clone();
                        if let Some(e) = e {
                            let ne = convert(p, ctx, e, place, screen, buttons, inputs)?;
                            *else_.borrow_mut() = Some(ne);
                        }
                    }
                    St::Try { body, handler } => {
                        let b = body.borrow().clone();
                        let nb = convert(p, ctx, b, place, screen, buttons, inputs)?;
                        *body.borrow_mut() = nb;
                        let h = handler.borrow().clone();
                        if let Some(h) = h {
                            let nh = convert(p, ctx, h, place, screen, buttons, inputs)?;
                            *handler.borrow_mut() = Some(nh);
                        }
                    }
                    _ => {}
                }
                out.push(s);
            }
            Ok(out)
        }

        let body_of = |s: &S| -> Vec<S> {
            match &s.k {
                St::Handler { body, .. } => body.borrow().clone(),
                _ => vec![],
            }
        };
        let ask_of = |s: &S| -> Option<E> {
            match body_of(s).first().map(|f| &f.k) {
                Some(St::Eval(e)) => app_marker(e, "app_ask").map(|a| a[0].clone()),
                _ => None,
            }
        };
        let mut asks: IndexMap<String, E> = IndexMap::new();
        for s in &taps {
            if let Some(q) = ask_of(s) {
                let label = cond_of(s);
                if asks.contains_key(&label) {
                    return Err(fail(format!("Two rules for \"{}\" ask a question first: keep one.", label), s));
                }
                asks.insert(label, q);
            }
        }
        // the parts of one's own these sentences show, and those they show in turn
        fn parts_in(stmts: &[S]) -> IndexMap<String, Sig> {
            let mut found: IndexMap<String, Sig> = IndexMap::new();
            let mut todo: Vec<Vec<S>> = vec![stmts.to_vec()];
            while let Some(next) = todo.pop() {
                for st in walk(&next) {
                    if let St::CallStmt(c) = &st.k {
                        if let Ex::Call { func, .. } = &c.k {
                            let sig = func.borrow().clone();
                            if !sig.part || found.contains_key(&sig.name) {
                                continue;
                            }
                            found.insert(sig.name.clone(), sig.clone());
                            match &sig.dispatch {
                                Some((_, order, _)) => {
                                    for (m, _) in order {
                                        todo.push(m.body.borrow().clone());
                                    }
                                    for (m, _) in order {
                                        found.entry(m.name.clone()).or_insert_with(|| m.clone());
                                    }
                                }
                                None => todo.push(sig.body.borrow().clone()),
                            }
                        }
                    }
                }
            }
            found
        }
        let mut shown_on: IndexMap<String, Vec<String>> = IndexMap::new();
        let mut screen_parts: IndexMap<String, IndexMap<String, Sig>> = IndexMap::new();
        for s in &screens {
            let name = cond_of(s);
            let found = parts_in(&body_of(s));
            for part in found.keys() {
                shown_on.entry(part.clone()).or_default().push(name.clone());
            }
            screen_parts.insert(name, found);
        }
        let mut checked: IndexMap<String, IndexMap<String, String>> = IndexMap::new();
        for s in &screens {
            let name = cond_of(s);
            let mut all = vec![body_of(s)];
            all.extend(screen_parts[&name].values().map(|sig| sig.body.borrow().clone()));
            for b in &all {
                for st in walk(b) {
                    if let St::Eval(e) = &st.k {
                        if let Some(args) = app_marker(e, "app_show") {
                            if text_value(&args[0]).ends_with(" box") && text_value(&args[0]) != "file box" && args.len() > 3 {
                                let v = if matches!(args[2].k, Ex::Field { .. }) { edit_of(self, &name, &args[2]) } else { args[2].clone() };
                                if let Ex::Var(r) = &v.k {
                                    checked.entry(name.clone()).or_default().insert(r.name.clone(), field_of(&v));
                                }
                            }
                        }
                    }
                }
            }
        }
        // screen -> the visitor's values of the boxes that change a field of its thing
        let mut edits: IndexMap<String, Vec<String>> = IndexMap::new();
        for s in &screens {
            let name = cond_of(s);
            for st in walk(&body_of(s)) {
                if let St::Eval(e) = &st.k {
                    if let Some(args) = app_marker(e, "app_show") {
                        let k0 = text_value(&args[0]);
                        if (k0.ends_with(" box") || k0 == "choice") && args.len() > 2 && matches!(args[2].k, Ex::Field { .. }) {
                            let v = edit_of(self, &name, &args[2]);
                            edits.entry(name.clone()).or_default().push(v.var().unwrap().name.clone());
                        }
                    }
                }
            }
        }
        let mut record_input_guards: IndexMap<(String, String), E> = IndexMap::new();
        for node in &screens {
            let name = cond_of(node);
            let Some((rec, _, _)) = records.get(&name) else { continue; };
            for branch in body_of(node) {
                let St::If { cond, then, else_ } = &branch.k else { continue; };
                let Ex::Cmp { op, left, right, .. } = &cond.k else { continue; };
                let Ex::Field { obj, .. } = &left.k else { continue; };
                if !matches!(op.as_str(), "==" | "!=") || !matches!(&right.k, Ex::Text(_))
                    || obj.var().map(|v| &v.name) != rec.var().map(|v| &v.name) { continue; }
                let controller = edit_of(self, &name, left);
                let Some(bound) = edits.get(&name) else { continue; };
                if bound.contains(&controller.var().unwrap().name) { continue; }
                let inverse = if op == "==" { "!=" } else { "==" };
                for (children, check) in [(then.borrow().clone(), op.as_str()), (else_.borrow().clone().unwrap_or_default(), inverse)] {
                    for st in children {
                        let St::Eval(e) = &st.k else { continue; };
                        let Some(a) = app_marker(e, "app_show") else { continue; };
                        let kind = text_value(&a[0]);
                        if !(kind.ends_with(" box") || kind == "choice") || !matches!(&a[2].k, Ex::Field { .. }) { continue; }
                        let v = edit_of(self, &name, &a[2]).var().unwrap().name.clone();
                        if bound.iter().filter(|b| **b == v).count() != 1 {
                            return Err(EngError::new("A conditional record box must be the only box editing its field.", st.line, &st.file));
                        }
                        record_input_guards.insert((name.clone(), v), cmp(check, left.clone(), right.clone()));
                    }
                }
            }
        }
        let record_vars: HashSet<String> = records.values().filter_map(|r| r.0.var().map(|v| v.name.clone())).collect();
        let mut removing: HashSet<String> = HashSet::new();
        for s in &taps {
            for st in walk(&body_of(s)) {
                if let St::RemoveValue { value, .. } = &st.k {
                    if value.var().is_some_and(|r| record_vars.contains(&r.name)) {
                        removing.insert(cond_of(s));
                    }
                }
            }
        }
        let mut used: IndexMap<String, HashSet<String>> = IndexMap::new();
        for s in &taps {
            used.insert(cond_of(s), names_used(&body_of(s)));
        }
        let keyed: HashSet<String> = screens.iter().filter(|node| {
            walk(&body_of(node)).iter().any(|st| {
                let St::Eval(e) = &st.k else { return false; };
                let Some(a) = app_marker(e, "app_show") else { return false; };
                text_value(&a[0]) == "text box" && rule_offsets(&a[3..]).iter().any(|i| text_value(&a[i + 3]) == "matching")
            })
        }).map(cond_of).collect();
        let mut inline_parent = IndexMap::new();
        let inline_bodies = RefCell::new(IndexMap::new());
        for sc in &screens {
            let parent = cond_of(sc);
            let top_level = body_of(sc);
            for st in walk(&top_level) {
                let St::Eval(e) = &st.k else { continue; };
                let Some(a) = app_marker(e, "app_show") else { continue; };
                if text_value(&a[0]) != "repeater" { continue; }
                let target = text_value(&a[1]);
                if !top_level.iter().any(|candidate| Rc::ptr_eq(candidate, &st))
                    || records.contains_key(&parent) || !records.contains_key(&target) || !keyed.contains(&target)
                    || inline_parent.contains_key(&target) || inline_parent.values().any(|v| v == &parent)
                    || !records[&target].1.var().is_some_and(|v| v.scope == "user") || guards.contains_key(&("screen".into(), target.clone()))
                    || guards.contains_key(&("screen".into(), parent.clone())) {
                    return Err(fail("A repeater needs one visitor-owned matching record screen on one ordinary screen, without screen role gates.".into(), &st));
                }
                inline_parent.insert(target, parent.clone());
            }
        }
        let mut live_branches = IndexMap::new();
        let mut live_choices = IndexMap::new();
        for sc in &screens {
            let name = cond_of(sc);
            if !inline_parent.contains_key(&name) { continue; }
            let rec = &records[&name].0;
            let top = body_of(sc);
            for branch in &top {
                let St::If { cond, then, else_ } = &branch.k else { continue; };
                let Ex::Cmp { op, left, right, .. } = &cond.k else { continue; };
                let Ex::Field { obj, field, .. } = &left.k else { continue; };
                if op != "==" || !matches!(&right.k, Ex::Text(_)) || obj.var().map(|r| &r.name) != rec.var().map(|r| &r.name) { continue; }
                let choices: Vec<_> = top.iter().filter_map(|node| {
                    let St::Eval(e) = &node.k else { return None; };
                    let a = app_marker(e, "app_show")?;
                    if text_value(&a[0]) == "choice" && matches!(&a[2].k, Ex::Field { field: f, .. } if f == field) { Some(a) } else { None }
                }).collect();
                if choices.is_empty() { continue; }
                let dependents: Option<Vec<E>> = then.borrow().iter().map(|node| {
                    let St::Eval(e) = &node.k else { return None; };
                    let a = app_marker(e, "app_show")?;
                    if text_value(&a[0]) == "text box" && matches!(&a[2].k, Ex::Field { .. }) { Some(a[2].clone()) } else { None }
                }).collect();
                if choices.len() != 1 || live_choices.contains_key(&name) || else_.borrow().is_some() || dependents.is_none() {
                    return Err(fail("A repeater choice can show one branch containing only text boxes.".into(), branch));
                }
                let temp = edit_of(self, &name, left);
                live_choices.insert(name.clone(), (left.clone(), field_of(&temp), choices[0][3..].iter().map(text_value).collect(), temp.clone()));
                live_branches.insert(Rc::as_ptr(branch) as usize, (left.clone(), right.clone(), rec.clone()));
                for f in dependents.unwrap() {
                    let var = edit_of(self, &name, &f).var().unwrap().name.clone();
                    if edits[&name].iter().filter(|v| **v == var).count() != 1 {
                        return Err(fail("A conditional record box must be the only box editing its field.".into(), branch));
                    }
                    record_input_guards.insert((name.clone(), var), cmp("==", temp.clone(), right.clone()));
                }
            }
        }
        let ctx = Ctx { screens: &screens, keyed: &keyed, inline_parent: &inline_parent, inline_bodies: &inline_bodies, live_choices: &live_choices, live_branches: &live_branches, records: &records, removing: &removing, edits: &edits, names: &names, asks: &asks, checked: &checked, used: &used, shown_on: &shown_on, tap_allowed: &tap_allowed };
        let rest = convert(self, &ctx, rest, "top", "", &mut buttons, &mut inputs)?;
        let start_body = if let Some(st) = starts.first() { convert(self, &ctx, body_of(st), "start", "", &mut buttons, &mut inputs)? } else { vec![] };
        let (app_name, theme, accent, ink, style, more, component_script) = {
            let a = self.app.as_ref().unwrap();
            (a.name.clone(), look_classes(a), a.accent.clone(), a.ink.clone(), a.style.clone(), look_css(a), a.component_script.clone())
        };
        let mut nav_parts: Vec<E> = nav.iter().map(|x| text(x)).collect();
        nav_parts.extend(nav.iter().map(|x| text(&names[x])));
        let nav_icons = self.app.as_ref().unwrap().nav_icons.clone();
        if !nav_icons.is_empty() {
            nav_parts.extend(nav.iter().map(|x| text(nav_icons.get(x).map(String::as_str).unwrap_or(""))));
        }
        for sc in &screens {
            let name = cond_of(sc);
            if inline_parent.contains_key(&name) {
                let mut row = vec![at(St::Reply { parts: vec![piece("group start", vec![text("empty")])], buttons: vec![] }, sc)];
                row.extend(convert(self, &ctx, body_of(sc), "screen", &name, &mut buttons, &mut inputs)?);
                if live_choices.contains_key(&name) {
                    let url = row_join(vec![text("/repeat-choice/"), text(&app_slug(&name)), text("/r"),
                        route_key(self, &ctx, &name, &records[&name].0)]);
                    row.push(at(St::Reply { parts: vec![piece("choice refresh", vec![url])], buttons: vec![] }, sc));
                }
                row.push(at(St::Reply { parts: vec![piece("group end", vec![])], buttons: vec![] }, sc));
                inline_bodies.borrow_mut().insert(name, row);
            }
        }
        let mut made: Vec<S> = Vec::new();
        let mut denied: IndexMap<String, Vec<S>> = IndexMap::new();
        for s in &screens {
            let name = cond_of(s);
            let path = names[&name].clone();
            let unnamed = !has_heading(&body_of(s)) && !screen_parts[&name].values().any(|sig| has_heading(&sig.body.borrow()));
            let mut b = if let Some(row) = inline_bodies.borrow().get(&name) { row.clone() }
                else { convert(self, &ctx, body_of(s), "screen", &name, &mut buttons, &mut inputs)? };
            if unnamed {
                // a screen reader starts with the screen's heading: its name, for it alone
                b.insert(0, at(St::Reply { parts: vec![piece("screen name", vec![text(&name)])], buttons: vec![] }, s));
            }
            let mut first: Vec<S> = Vec::new();
            if let Some(st) = starts.first() {
                let started = self.app_var("__started", "their start");
                let started2 = self.app_var("__started", "their start");
                let mut then = vec![at(St::Assign { target: started2, expr: num(1) }, st)];
                then.extend(start_body.iter().cloned());
                first.push(at(St::If { cond: cmp("==", started, num(0)), then: body(then), else_: RefCell::new(None) }, st));
            }
            let shown = if app_name.is_empty() { name.clone() } else { app_name.clone() };
            let multipart = inputs.get(&name).is_some_and(|boxes| boxes.iter().any(|b| b.0 == "file box"));
            let top = |p: &mut Parser, here: E| -> Vec<S> {
                let popup = p.app_var("__popup", "their popup");
                let popup2 = p.app_var("__popup", "their popup");
                let mut parts = vec![text(&shown), text(&name), text(&theme), text(&accent), text(&ink), here, popup, text(&style), text(&more)];
                if multipart || !component_script.is_empty() {
                    parts.push(text(if multipart { "multipart" } else { "" }));
                }
                if !component_script.is_empty() {
                    parts.push(text(&component_script));
                }
                vec![
                    at(
                        St::Reply {
                            parts: vec![piece(
                                "page start",
                                parts,
                            )],
                            buttons: vec![],
                        },
                        s,
                    ),
                    at(St::Assign { target: popup2, expr: text("") }, s),
                ]
            };
            let mut end_parts = vec![text(&path), text(&nav.len().to_string())];
            end_parts.extend(nav_parts.iter().cloned());
            end_parts.push(text(&app_name));
            let end = at(St::Reply { parts: vec![piece("page end", end_parts)], buttons: vec![] }, s);
            if guards.contains_key(&("screen".to_string(), name.clone())) {
                // the page for a role that may not open the screen
                let reply = |kind: &str, parts: Vec<E>| at(St::Reply { parts: vec![piece(kind, parts)], buttons: vec![] }, s);
                let mut no = top(self, builtin("request_path", vec![]));
                no.extend([
                    reply("group start", vec![text("empty")]),
                    reply("heading", vec![text("Not allowed")]),
                    reply("text", vec![text(&format!("Your account can't open the {} screen.", name))]),
                    reply("link", vec![text(&format!("Back to {}", home_name)), text(&names[&home_name])]),
                    reply("group end", vec![]),
                    end.clone(),
                    reply("not allowed", vec![]),
                ]);
                denied.insert(name.clone(), no);
            }
            if let Some(parent) = inline_parent.get(&name) {
                let response = at(St::Eval(builtin("redirect", vec![text(&names[parent])])), s);
                made.push(at(St::Handler { cond: builtin("web_is", vec![text("GET"), text(&format!("{}/{{_record}}", path))]), body: RefCell::new(vec![response]) }, s));
                continue;
            }
            let Some((rec, items, key)) = records.get(&name).cloned() else {
                let mut all = first;
                all.extend(top(self, text(&path)));
                all.extend(b);
                all.push(end);
                made.push(at(St::Handler { cond: builtin("web_is", vec![text("GET"), text(&path)]), body: RefCell::new(all) }, s));
                continue;
            };
            // the screen for one thing: find it by its address, or say it is not here
            let has_edits = edits.get(&name).is_some_and(|e| !e.is_empty());
            if has_edits && !buttons.iter().any(|(label, scs)| scs.iter().any(|sc| *sc == name) && !removing.contains(label)) {
                return Err(fail(
                    format!("The boxes on the \"{}\" screen change the {} when a button is tapped: add one, like show a button \"Save\".", name, display(&rec)),
                    s,
                ));
            }
            let found = self.app_var("__found", "their found");
            let mut page = vec![at(St::Assign { target: found.clone(), expr: num(1) }, s)];
            let here = href(self, &ctx, &name, rec.clone());
            page.extend(top(self, here));
            page.extend(b);
            page.push(end.clone());
            page.push(at(St::Break, s));
            let same = cmp("==", ex(Ex::Concat(vec![field(rec.clone(), &key, &self.kinds.display_of(&key))])), builtin("form_value", vec![text("_record")]));
            let reply = |kind: &str, parts: Vec<E>| at(St::Reply { parts: vec![piece(kind, parts)], buttons: vec![] }, s);
            let mut missing = top(self, builtin("request_path", vec![]));
            missing.extend([
                reply("group start", vec![text("empty")]),
                reply("heading", vec![text("Not found")]),
                reply("text", vec![text(&format!("There is no {} at this address. It may have been removed.", name.to_lowercase()))]),
                reply("link", vec![text(&format!("Back to {}", home_name)), text(&names[&home_name])]),
                reply("group end", vec![]),
                end,
                reply("not found", vec![]),
            ]);
            let mut all = first;
            all.push(at(St::Assign { target: found.clone(), expr: num(0) }, s));
            let find = at(St::If { cond: same, then: body(page), else_: RefCell::new(None) }, s);
            all.push(at(St::ForEach { var: rec, items, body: body(vec![find]), kind: RefCell::new(String::new()) }, s));
            all.push(at(St::If { cond: cmp("==", found, num(0)), then: body(missing), else_: RefCell::new(None) }, s));
            made.push(at(St::Handler { cond: builtin("web_is", vec![text("GET"), text(&format!("{}/{{_record}}", path))]), body: RefCell::new(all) }, s));
        }
        for s in &taps {
            let label = cond_of(s);
            if !buttons.contains_key(&label) {
                if let Some(near) = close_to(&label, buttons.keys()) {
                    return Err(fail(format!("There is no button \"{}\" on any screen. Did you mean \"{}\"?", label, near), s));
                }
                return Err(fail(format!("There is no button \"{}\" on any screen. Show one with: show a button \"{}\".", label, label), s));
            }
        }
        let tapped: HashSet<String> = taps.iter().map(|s| cond_of(s)).collect();
        for (label, wher) in &buttons {
            if !tapped.contains(label) {
                let mut src = &screens[0];
                for sc in &screens {
                    if cond_of(sc) == wher[0] {
                        src = sc;
                    }
                }
                return Err(fail(format!("The button \"{}\" does nothing: add when someone taps \"{}\".", label, label), src));
            }
        }
        for (kind, name) in guards.keys() {
            if kind == "tap" && !buttons.contains_key(name) {
                let s = onlys
                    .iter()
                    .find(|o| match &o.k {
                        St::Eval(e) => app_marker(e, "app_only").is_some_and(|a| text_value(&a[0]) == "tap" && text_value(&a[1]) == *name),
                        _ => false,
                    })
                    .unwrap();
                return Err(fail(format!("There is no button \"{}\" on any screen.{}", name, did_you_mean(name, buttons.keys())), s));
            }
        }
        // what was typed in a box, into the value it is kept in
        let upload_kind = self.kinds.by_name.get("__plain_upload").cloned();
        let fill = |kind: &str, v: &E, field: &str, rules: &[String], s: &S| -> S {
            if kind == "choice" {
                return at(St::Assign { target: v.clone(), expr: builtin("form_choice",
                    vec![text(field), ex(Ex::ListLit(rules.iter().map(|x| text(x)).collect()))]) }, s);
            }
            if kind == "file box" {
                let data = builtin("keep_upload", vec![text(field), num(rules[0].parse().unwrap()), text(&rules[1])]);
                let spec = Spec::Kind(upload_kind.as_ref().unwrap().clone());
                let expr = ex(Ex::FromJson(data, spec, Cell::new(false)));
                let save = at(St::Assign { target: v.clone(), expr }, s);
                return at(St::If { cond: builtin("has_upload", vec![text(field)]), then: body(vec![save]), else_: RefCell::new(None) }, s);
            }
            let got = || builtin("form_value", vec![text(field)]);
            if kind == "number box" || kind == "decimal box" {
                let (conv, zero) = if kind == "number box" { ("to_int", num(0)) } else { ("to_float", ex(Ex::Dec(0.0))) };
                return at(
                    St::If {
                        cond: builtin("is_number", vec![got()]),
                        then: body(vec![at(St::Assign { target: v.clone(), expr: builtin(conv, vec![got()]) }, s)]),
                        else_: RefCell::new(Some(vec![at(St::Assign { target: v.clone(), expr: zero }, s)])),
                    },
                    s,
                );
            }
            at(St::Assign { target: v.clone(), expr: got() }, s)
        };
        let home_path = names[&home_name].clone();
        let mut all_taps: Vec<(S, Option<String>)> = Vec::new();
        for name in live_choices.keys() {
            let screen = screens.iter().find(|node| cond_of(node) == *name).unwrap();
            let fake = at(St::Handler { cond: builtin("app_tap", vec![text("__stage")]), body: RefCell::new(vec![]) }, screen);
            all_taps.push((fake, Some(name.clone())));
        }
        all_taps.extend(taps.iter().cloned().map(|s| (s, None)));
        for (s, stage) in &all_taps {
            let label = cond_of(s);
            let wher = stage.as_ref().map(|sc| vec![sc.clone()]).unwrap_or_else(|| buttons[&label].clone());
            let own: Vec<String> = wher.iter().filter(|sc| records.contains_key(*sc)).cloned().collect();
            if !own.is_empty() && wher.len() > 1 {
                let other = wher.iter().find(|sc| **sc != own[0]).unwrap();
                return Err(fail(
                    format!(
                        "The button \"{}\" is on the \"{}\" screen, which shows one {}, and also on the \"{}\" screen: give one of them other words.",
                        label,
                        own[0],
                        display(&records[&own[0]].0),
                        other
                    ),
                    s,
                ));
            }
            if let Some(sc) = own.first() {
                // A tap on the screen for one thing: find the thing by the address the tap was sent from, keep what was
                // typed, check it, change the thing's fields and then do the tap's own work. A tap that removes the
                // thing changes none of its fields and goes back to the first screen.
                let (rec, items, _) = records[sc].clone();
                let gone = removing.contains(&label);
                let all_boxes = inputs.get(sc).cloned().unwrap_or_default();
                let strict = keyed.contains(sc);
                if inline_parent.contains_key(sc) && all_boxes.len() > 5 {
                    return Err(fail("A repeater supports at most five fields per row.".into(), s));
                }
                let controller = live_choices.get(sc);
                if strict && all_boxes.iter().any(|(kind, v, _, _, f)|
                    (kind != "text box" && !(kind == "choice" && controller.is_some_and(|c| v.var().map(|r| &r.name) == c.3.var().map(|r| &r.name)))) || f.is_none()) {
                    return Err(fail("A matching record form currently supports only text boxes for fields of its record.".into(), s));
                }
                let read = if strict { "body_form_value" } else { "form_value" };
                let parent = inline_parent.get(sc);
                let row_prefix = parent.map(|_| route_key(self, &ctx, sc, &rec));
                let name_of = |field: &str| if let Some(k) = &row_prefix {
                    row_join(vec![text("r"), k.clone(), text("|"), text(field)])
                } else { text(field) };
                let boxes: Vec<Input> = all_boxes.iter().cloned().filter(|b| b.4.is_none() || !gone).collect();
                let visible = |v: &E, st: S| -> S {
                    if let Some(cond) = v.var().and_then(|r| record_input_guards.get(&(sc.to_string(), r.name.clone()))) {
                        at(St::If { cond: cond.clone(), then: body(vec![st]), else_: RefCell::new(None) }, s)
                    } else { st }
                };
                let mut fills: Vec<S> = boxes.iter().map(|(kind, v, field, rules, _)| visible(v, if strict { at(St::Assign { target: v.clone(), expr: builtin(read, vec![name_of(field)]) }, s) } else { fill(kind, v, field, rules, s) })).collect();
                if strict {
                    fills.splice(0..0, boxes.iter().map(|(_, v, _, _, _)| at(St::Assign { target: v.clone(), expr: text("") }, s)));
                }
                if !gone {
                    if let Some((_, field, _, ctrl)) = controller {
                        fills.retain(|st| !matches!(&st.k, St::Assign { target, .. } if target.var().map(|r| &r.name) == ctrl.var().map(|r| &r.name)));
                        fills.insert(0, at(St::Assign { target: ctrl.clone(), expr: builtin(read, vec![name_of(field)]) }, s));
                    }
                }
                let mut tests = Vec::new();
                for (kind, v, field, rules, f) in &boxes {
                    if kind != "file box" && kind != "choice" && !rules.is_empty() && (f.is_some() || used[&label].contains(&v.var().map(|r| r.name.clone()).unwrap_or_default())) {
                        let problem = self.app_var(&format!("__problem {}", &field[2..]), &format!("their problem with {}", &field[2..]));
                        let wrong = self.app_var("__wrong", "their wrong boxes");
                        fills.push(at(St::Assign { target: problem.clone(), expr: text("") }, s));
                        tests.push(visible(v, box_check(kind, v, field, rules, &problem, &wrong, s, read, &name_of)));
                    }
                }
                let saves: Vec<S> = boxes.iter().filter_map(|(_, v, field, _, f)| f.as_ref().map(|f| {
                    let mut save = at(St::Assign { target: f.clone(), expr: v.clone() }, s);
                    if strict {
                        save = at(St::If { cond: builtin("body_form_has", vec![name_of(field)]), then: body(vec![save]), else_: RefCell::new(None) }, s);
                    }
                    visible(v, save)
                })).collect();
                // the address again: the key may change
                let here = |p: &Parser| at(St::Eval(builtin("redirect", vec![parent.map(|s| text(&names[s])).unwrap_or_else(|| href(p, &ctx, sc, rec.clone()))])), s);
                let mut tb = body_of(s);
                if ask_of(s).is_some() {
                    tb.remove(0); // asked on the screen, before the tap
                }
                let mut b = convert(self, &ctx, tb, "tap", "", &mut buttons, &mut inputs)?;
                let saving = !saves.is_empty();
                let mut clear = vec![];
                if strict {
                    let mut slots = vec!["active".to_owned()];
                    for (kind, _, field, rules, _) in &all_boxes {
                        slots.push(field.clone());
                        if kind != "choice" && !rules.is_empty() { slots.push(format!("{} problem", field)); }
                    }
                    for slot in slots {
                        clear.push(at(St::RemoveKey { table: draft_table(self, sc, &slot), key: href(self, &ctx, sc, rec.clone()) }, s));
                    }
                }
                if saving {
                    let mut nb = if strict { clear.clone() } else { vec![] };
                    nb.extend(saves);
                    if !strict {
                        let e = editing(self, sc);
                        nb.push(at(St::Assign { target: e, expr: text("") }, s));
                    }
                    nb.push(here(self));
                    nb.extend(b);
                    b = nb;
                }
                if gone && strict {
                    b.splice(0..0, clear);
                } else if gone && edits.get(sc).is_some_and(|edits| !edits.is_empty()) {
                    let e = editing(self, sc);
                    let cond = cmp("==", e.clone(), href(self, &ctx, sc, rec.clone()));
                    b.insert(0, at(St::If { cond, then: body(vec![at(St::Assign { target: e, expr: text("") }, s)]), else_: RefCell::new(None) }, s));
                }
                if stage.is_some() {
                    let mut keep = vec![at(St::Assign { target: draft_value(self, &ctx, sc, &rec, "active"), expr: num(1) }, s)];
                    for (kind, v, field, rules, _) in &boxes {
                        keep.push(at(St::Assign { target: draft_value(self, &ctx, sc, &rec, field), expr: v.clone() }, s));
                        if kind != "choice" && !rules.is_empty() {
                            keep.push(at(St::Assign { target: draft_value(self, &ctx, sc, &rec, &format!("{} problem", field)), expr: text("") }, s));
                        }
                    }
                    let marker = draft_table(self, sc, "active");
                    let room = logic("or", vec![draft_known(self, &ctx, sc, &rec), cmp("<", builtin("length", vec![marker]), num(24))]);
                    b = vec![at(St::If { cond: room, then: body(keep), else_: RefCell::new(None) }, s)];
                } else if !tests.is_empty() {
                    // the tap does its work only when every box it uses is right
                    let wrong = self.app_var("__wrong", "their wrong boxes");
                    let wrong2 = self.app_var("__wrong", "their wrong boxes");
                    let otherwise = if saving && strict {
                        let target = draft_value(self, &ctx, sc, &rec, "active");
                        let mut keep = vec![at(St::Assign { target, expr: num(1) }, s)];
                        for (kind, v, field, rules, _) in &boxes {
                            let target = draft_value(self, &ctx, sc, &rec, field);
                            keep.push(at(St::Assign { target, expr: v.clone() }, s));
                            if kind != "choice" && !rules.is_empty() {
                                let target = draft_value(self, &ctx, sc, &rec, &format!("{} problem", field));
                                let expr = self.app_var(&format!("__problem {}", &field[2..]), &format!("their problem with {}", &field[2..]));
                                keep.push(at(St::Assign { target, expr }, s));
                            }
                        }
                        let marker = draft_table(self, sc, "active");
                        let room = logic("or", vec![draft_known(self, &ctx, sc, &rec), cmp("<", builtin("length", vec![marker]), num(24))]);
                        let target = self.app_var("__popup", "their popup");
                        let full = at(St::Assign { target, expr: text("There are already 24 unsaved record drafts.") }, s);
                        Some(vec![at(St::If { cond: room, then: body(keep), else_: RefCell::new(Some(vec![full])) }, s)])
                    } else if saving {
                        let e = editing(self, sc);
                        Some(vec![at(St::Assign { target: e, expr: href(self, &ctx, sc, rec.clone()) }, s)])
                    } else {
                        None
                    };
                    let mut nb = vec![at(St::Assign { target: wrong, expr: num(0) }, s)];
                    nb.extend(tests);
                    nb.push(at(St::If { cond: cmp("==", wrong2, num(0)), then: body(b), else_: RefCell::new(otherwise) }, s));
                    b = nb;
                }
                let go = if gone { at(St::Eval(builtin("redirect", vec![text(&home_path)])), s) } else { here(self) };
                let same = cmp("==", href(self, &ctx, sc, rec.clone()), builtin(read, vec![text("_back")]));
                let same = if let Some(parent) = parent {
                    let key = &records[sc].2;
                    let row = row_join(vec![text("r"), ex(Ex::Concat(vec![field(rec.clone(), key, &self.kinds.display_of(key))]))]);
                    logic("and", vec![cmp("==", row, builtin("form_value", vec![text("__row")])),
                         cmp("==", builtin(read, vec![text("_back")]), text(&names[parent]))])
                } else { same };
                let same = if strict { logic("and", vec![builtin("body_form_valid", vec![]), same]) } else { same };
                let same = if let Some((_, field, options, _)) = controller.filter(|_| !gone) {
                    let mut allowed: Vec<E> = options.iter().map(|v| cmp("==", builtin(read, vec![name_of(field)]), text(v))).collect();
                    let valid = if allowed.len() == 1 { allowed.remove(0) } else { logic("or", allowed) };
                    logic("and", vec![same, valid])
                } else { same };
                let mut inner = vec![go];
                inner.extend(fills);
                inner.extend(b);
                inner.push(at(St::Break, s));
                let find = at(St::If { cond: same, then: body(inner), else_: RefCell::new(None) }, s);
                let all = vec![
                    at(St::Eval(builtin("redirect", vec![text(&home_path)])), s), // when the thing is no longer there
                    at(St::ForEach { var: rec, items, body: body(vec![find]), kind: RefCell::new(String::new()) }, s),
                ];
                let route = if stage.is_some() { format!("/repeat-choice/{}/{{__row}}", app_slug(sc)) }
                    else { format!("/tap/{}{}", app_slug(&label), if parent.is_some() { "/{__row}" } else { "" }) };
                made.push(at(St::Handler { cond: builtin("web_is", vec![text("POST"), text(&route)]), body: RefCell::new(all) }, s));
                continue;
            }
            let mut first: Vec<S> = Vec::new();
            if wher.len() > 1 {
                first.push(at(St::Eval(builtin("redirect", vec![text(&names[&wher[0]])])), s));
            }
            let mut checks = false;
            for sc in &wher {
                let mut fills = vec![at(St::Eval(builtin("redirect", vec![text(&names[sc])])), s)];
                let mut tests = Vec::new();
                for (kind, v, field, rules, _) in inputs.get(sc).cloned().unwrap_or_default() {
                    if kind != "file box" && kind != "choice" && !rules.is_empty() && used[&label].contains(&v.var().map(|r| r.name.clone()).unwrap_or_default()) {
                        let problem = self.app_var(&format!("__problem {}", &field[2..]), &format!("their problem with {}", &field[2..]));
                        let wrong = self.app_var("__wrong", "their wrong boxes");
                        tests.push(box_check(&kind, &v, &field, &rules, &problem, &wrong, s, "form_value", &|field| text(field)));
                    }
                }
                for (kind, v, field, rules, _) in inputs.get(sc).cloned().unwrap_or_default() {
                    fills.push(fill(&kind, &v, &field, &rules, s));
                }
                checks = checks || !tests.is_empty();
                fills.extend(tests); // what was typed is kept, so a wrong box shows it with the message
                if wher.len() == 1 {
                    first.extend(fills);
                } else {
                    first.push(at(
                        St::If {
                            cond: cmp("==", builtin("form_value", vec![text("_back")]), text(&names[sc])),
                            then: body(fills),
                            else_: RefCell::new(None),
                        },
                        s,
                    ));
                }
            }
            let mut tb = body_of(s);
            if ask_of(s).is_some() {
                tb.remove(0); // asked on the screen, before the tap
            }
            let mut b = convert(self, &ctx, tb, "tap", "", &mut buttons, &mut inputs)?;
            if label == "Sign in" && s.file == "accounts.eng" {
                let login = self.app_var("login", "their login");
                let email = self.app_var("email", "their email");
                b.push(at(St::Eval(builtin("signin_result", vec![login.clone(), cmp("!=", email, text(""))])), s));
                let popup = self.app_var("__popup", "their popup");
                let denied = at(St::Assign { target: popup, expr: text("The email or the password is wrong.") }, s);
                b = vec![at(St::If { cond: builtin("signin_allowed", vec![login]),
                    then: body(b), else_: RefCell::new(Some(vec![denied])) }, s)];
            }
            if checks {
                // the tap does its work only when every box it uses is right
                let wrong = self.app_var("__wrong", "their wrong boxes");
                first.insert(0, at(St::Assign { target: wrong.clone(), expr: num(0) }, s));
                b = vec![at(St::If { cond: cmp("==", wrong, num(0)), then: body(b), else_: RefCell::new(None) }, s)];
            }
            let mut all = first;
            all.extend(b);
            made.push(at(St::Handler { cond: builtin("web_is", vec![text("POST"), text(&format!("/tap/{}", app_slug(&label)))]), body: RefCell::new(all) }, s));
        }
        if account_roles.is_some() {
            // A screen or tap of an app with accounts: the visitor's account first, then whether they may open or tap
            // it. Someone not signed in goes to the "Sign in" screen (and comes back after); a role that may not gets a
            // 403 page, or for a tap its screen again with a popup. A password typed in a tap is forgotten when it ends.
            let secret: Vec<E> = inputs.values().flatten().filter(|b| b.0 == "password box").map(|b| b.1.clone()).collect();
            let screen_of_path: IndexMap<String, String> = names.iter().map(|(n, p)| (p.clone(), n.clone())).collect();
            let tap_of_path: IndexMap<String, String> = buttons.keys().map(|l| (format!("/tap/{}", app_slug(l)), l.clone())).collect();
            for h in &made {
                let St::Handler { cond, body: hb } = &h.k else { continue };
                let (method, path) = match &cond.k {
                    Ex::Builtin(_, a) => (text_value(&a[0]), text_value(&a[1])),
                    _ => continue,
                };
                let mut b = hb.borrow().clone();
                let dest = self.app_var("destination", "their destination");
                // where a tap goes back to: its screen, or the first one from a screen for one thing
                let tap_home = |label: &str| -> String {
                    let sc = &buttons[label][0];
                    if records.contains_key(sc) { names[&home_name].clone() } else { names[sc].clone() }
                };
                let back = if method == "GET" { builtin("request_path", vec![]) } else { text(&tap_home(&tap_of_path[&path])) };
                let sign_in = vec![
                    at(St::Assign { target: dest, expr: back }, h),
                    at(St::Eval(builtin("redirect", vec![text(&names["Sign in"])])), h),
                ];
                let email_is_empty = |p: &mut Parser| cmp("==", p.app_var("email", "their email"), text(""));
                if method == "GET" {
                    let name = screen_of_path.get(path.strip_suffix("/{_record}").unwrap_or(&path)).cloned().unwrap_or_default();
                    if let Some(roles) = guards.get(&("screen".to_string(), name.clone())).cloned() {
                        let then = if roles.is_empty() {
                            b
                        } else {
                            let ok = allowed(self, &roles);
                            vec![at(St::If { cond: ok, then: body(b), else_: RefCell::new(Some(denied[&name].clone())) }, h)]
                        };
                        b = vec![at(St::If { cond: email_is_empty(self), then: body(sign_in), else_: RefCell::new(Some(then)) }, h)];
                    }
                } else {
                    let label = tap_of_path.get(&path).cloned().unwrap_or_default();
                    if let Some(roles) = guards.get(&("tap".to_string(), label.clone())).cloned() {
                        let then = if roles.is_empty() {
                            b
                        } else {
                            let popup = self.app_var("__popup", "their popup");
                            let no = vec![
                                at(St::Eval(builtin("redirect", vec![text(&tap_home(&label))])), h),
                                at(St::Assign { target: popup, expr: text("Your account can't do this.") }, h),
                            ];
                            let ok = allowed(self, &roles);
                            vec![at(St::If { cond: ok, then: body(b), else_: RefCell::new(Some(no)) }, h)]
                        };
                        b = vec![at(St::If { cond: email_is_empty(self), then: body(sign_in), else_: RefCell::new(Some(then)) }, h)];
                    }
                    for v in &secret {
                        b.push(at(St::Assign { target: v.clone(), expr: text("") }, h));
                    }
                }
                let mut all = self.account_refresh(h);
                all.extend(b);
                *hb.borrow_mut() = all;
            }
        }
        let home = at(
            St::Handler { cond: builtin("web_is", vec![text("GET"), text("/")]), body: RefCell::new(vec![at(St::Eval(builtin("redirect", vec![text(&home_path)])), &homes[0])]) },
            &homes[0],
        );
        let mut out = rest;
        if inputs.values().flatten().any(|box_| box_.0 == "file box") {
            out.push(at(St::Eval(builtin("enable_uploads", vec![])), &homes[0]));
        }
        out.extend(made);
        out.push(home);
        let mut out = self.keep_stored(out, &stored, &indexes)?;
        for (version, source) in &versions {
            let prefix = format!("/api/{version}");
            let child = format!("{prefix}/");
            if !apis.iter().any(|s| {
                let St::Eval(e) = &s.k else { unreachable!() };
                let args = ["app_api", "app_rest", "app_owned", "app_typed"].iter().find_map(|name| app_marker(e, name)).unwrap();
                let path = text_value(&args[0]);
                path == prefix || path.starts_with(&child)
            }) {
                return Err(fail(format!("The app has no endpoints for API version \"{version}\"."), source));
            }
        }
        if !sockets.is_empty() {
            if apis.iter().any(|s| matches!(&s.k, St::Eval(e) if app_marker(e, "app_owned").is_some())) {
                return Err(fail("WebSocket rooms cannot share an app with owned or workspace record routes.".into(), &sockets[0]));
            }
            let mut paths: Vec<String> = out.iter().filter_map(|st| {
                let St::Handler { cond, .. } = &st.k else { return None; };
                let args = app_marker(cond, "web_is")?;
                (text_value(&args[0])=="GET").then(||text_value(&args[1]))
            }).collect();
            for src in &sockets {
                let St::Eval(e)=&src.k else { unreachable!() };
                let args=app_marker(e,"app_socket").unwrap();
                let path=text_value(&args[0]);
                let role=text_value(&args[1]);
                let wanted: Vec<_>=path.trim_matches('/').split('/').collect();
                if paths.iter().any(|known| {
                    let parts: Vec<_>=known.trim_matches('/').split('/').collect();
                    parts.len()==wanted.len() && parts.iter().zip(&wanted).all(|(a,b)|
                        a==b || (a.len()>2&&a.starts_with('{')&&a.ends_with('}')))
                }) {
                    return Err(fail(format!("The WebSocket address \"{path}\" already has a GET rule."),src));
                }
                paths.push(path.clone());
                let accounts=&self.app.as_ref().unwrap().accounts;
                if !role.is_empty()&&!accounts.as_ref().is_some_and(|roles|roles.contains(&role)) {
                    return Err(fail(format!("The WebSocket role \"{role}\" is not declared by the app."),src));
                }
                let restricted=accounts.is_some();
                let action=at(St::Eval(piece("websocket room",vec![text(&path),text(if restricted {"account"} else {"session"})])),src);
                let mut ops=vec![action];
                if restricted {
                    let roles=if role.is_empty(){vec![]}else{vec![role]};
                    let mut checked=self.account_refresh(src);
                    checked.push(at(St::If { cond:allowed(self,&roles),then:body(ops),
                        else_:RefCell::new(Some(vec![at(St::Eval(piece("websocket denied",vec![])),src)])) },src));
                    ops=checked;
                }
                out.push(at(St::Handler{cond:builtin("web_is",vec![text("GET"),text(&path)]),body:RefCell::new(ops)},src));
            }
        }
        if apis.is_empty() {
            return Ok(out);
        }
        let mut links = String::new();
        let mut typed_paths = HashSet::new();
        for s in &apis {
            let St::Eval(e)=&s.k else {unreachable!()};
            let Some(args)=app_marker(e,"app_typed") else {continue};
            let path=text_value(&args[0]);
            let role=text_value(&args[4]);
            let accounts=self.app.as_ref().unwrap().accounts.as_ref();
            let encoded=crate::api::request_contract(self.kinds,&path,&text_value(&args[1]),
                &text_value(&args[2]),&text_value(&args[3])).map_err(|e| fail(e.into(),s))?;
            if !role.is_empty() && !accounts.is_some_and(|a| a.contains(&role)) {
                return Err(fail("A checked API role must be declared by the app.".into(),s));
            }
            let overlaps=|other:&str| {
                let a: Vec<_>=path.trim_matches('/').split('/').collect();
                let b: Vec<_>=other.trim_matches('/').split('/').collect();
                let wild=|x:&str| x.starts_with('{')&&x.ends_with('}');
                a.len()==b.len()&&a.iter().zip(b).all(|(&x,y)|x==y||wild(x)||wild(y))
            };
            let candidates: Vec<_>=out.iter().enumerate().filter_map(|(i,r)| {
                let St::Handler{cond,..}=&r.k else {return None};
                let a=app_marker(cond,"web_is")?;
                (matches!(text_value(&a[0]).as_str(),"POST"|"*")&&overlaps(&text_value(&a[1]))).then_some((i,a))
            }).collect();
            if typed_paths.contains(&path)||candidates.len()!=1||candidates[0].1.len()!=2
                ||text_value(&candidates[0].1[0])!="POST"||text_value(&candidates[0].1[1])!=path {
                return Err(fail("A checked API needs exactly one matching ordinary POST rule and no overlapping POST rule.".into(),s));
            }
            if apis.iter().any(|o| matches!(&o.k,St::Eval(e) if app_marker(e,"app_rest").is_some_and(|a|overlaps(&text_value(&a[0]))))) {
                return Err(fail("A checked API cannot overlap a generated resource.".into(),s));
            }
            if apis.iter().any(|o| matches!(&o.k, St::Eval(e) if app_marker(e,"app_owned").is_some_and(|a| {
                let base=text_value(&a[0]); overlaps(&base)||overlaps(&format!("{base}/{{_owned_key}}"))
            }))) {
                return Err(fail("A checked API cannot overlap a generated owned record route.".into(),s));
            }
            typed_paths.insert(path.clone());
            let i=candidates[0].0;
            let r=out[i].clone();
            let St::Handler{body:action,..}=&r.k else {unreachable!()};
            let access=if !role.is_empty(){format!("role: {role}")}else if accounts.is_some(){"signed-in".into()}else{"session".into()};
            let meta=builtin("api_typed",vec![text(&encoded),text(&path),text(&access)]);
            let check=cmp("==",piece("typed check",vec![meta,text(&path)]),text("ok"));
            let mut guarded=vec![at(St::If{cond:check,then:action.clone(),else_:RefCell::new(None)},s)];
            if accounts.is_some(){
                let roles=if role.is_empty(){vec![]}else{vec![role]};
                let cond=allowed(self,&roles);
                let deny=at(St::Eval(piece("rest denied",vec![])),s);
                let mut auth=self.account_refresh(s);
                auth.push(at(St::If{cond,then:body(guarded),else_:RefCell::new(Some(vec![deny]))},s));
                guarded=auth;
            }
            out[i]=at(St::Handler {cond:builtin("web_is",vec![text("POST"),text(&path),text("rest-header-token")]),
                body:body(guarded)},&r);
            links.push_str(&format!("<li>POST <a href=\"{path}\">{path}</a></li>"));
        }
        let mut paths: Vec<(String, String)> = out.iter().filter_map(|s| {
            let St::Handler { cond, .. } = &s.k else { return None };
            let args = app_marker(cond, "web_is")?;
            Some((text_value(&args[0]), text_value(&args[1])))
        }).collect();
        let authored_paths = paths.clone();
        let mut api_route = |method: &str, path: &str, body: Vec<S>, source: &S, rest: bool| -> Res<()> {
            let path_parts: Vec<&str> = path.trim_matches('/').split('/').collect();
            if paths.iter().any(|(m, known)| {
                if m != method && m != "*" { return false; }
                let parts: Vec<&str> = known.trim_matches('/').split('/').collect();
                parts.len() == path_parts.len() && parts.iter().zip(&path_parts).all(|(a, b)| {
                    a == b || (a.len() > 2 && a.starts_with('{') && a.ends_with('}'))
                })
            }) {
                return Err(fail(format!("The app API address \"{}\" already has a {} rule.", path, method), source));
            }
            paths.push((method.to_owned(), path.to_owned()));
            let mut args = vec![text(method), text(path)];
            if rest { args.push(text("rest-header-token")); }
            let cond = builtin("web_is", args);
            out.push(at(St::Handler { cond, body: RefCell::new(body) }, source));
            Ok(())
        };
        let reply = |value: E, src: &S| at(St::Reply { parts: vec![value], buttons: vec![] }, src);
        for s in &apis {
            let St::Eval(e) = &s.k else { unreachable!() };
            if app_marker(e,"app_typed").is_some(){continue;}
            if let Some(args) = app_marker(e, "app_owned") {
                let path = text_value(&args[0]);
                let current = self.make_var(&text_value(&args[1]));
                let declared = builtin(if args.len()==8 {"api_workspace"} else {"api_owned"}, vec![args[0].clone(), args[4].clone()]);
                let mut inputs = vec![current.clone(), declared, args[2].clone(), args[3].clone(),
                    args[4].clone(), self.app_var("email", "their email"), args[5].clone(), self.app_var("role", "their role")];
                let data = if args.len()==8 {
                    inputs.extend([args[6].clone(),args[7].clone(),self.app_var("__workspace epoch","their workspace epoch")]);
                    builtin("workspace_acl",inputs)
                } else {builtin("owned_acl",inputs)};
                let ui = format!("/owned{}", &path[4..]);
                let conflicts = |a: &str, b: &str| {
                    let a: Vec<&str> = a.trim_matches('/').split('/').collect();
                    let b: Vec<&str> = b.trim_matches('/').split('/').collect();
                    a.len() == b.len() && a.iter().zip(&b).all(|(a,b)| a==b || a.starts_with('{') && a.ends_with('}') || b.starts_with('{') && b.ends_with('}'))
                };
                if args.len()==8 {
                    for (route,methods) in [("/workspace",&["GET","POST","*"][..]),
                                            ("/workspace/events/{_workspace_epoch}",&["GET","*"][..])] {
                        if authored_paths.iter().any(|(_,p)| conflicts(route,p)) {
                            return Err(fail("A workspace address conflicts with an existing route.".into(),s));
                        }
                        for verb in methods {
                            let mut ops=self.account_refresh(s);
                            ops.push(at(St::Eval(data.clone()),s));
                            api_route(verb,route,ops,s,true)?;
                        }
                    }
                    links.push_str("<li>GET/POST <a href=\"/workspace\">/workspace</a> (active workspace)</li>");
                }
                for (base,verb) in [(path.as_str(),"PATCH"),(ui.as_str(),"POST")] {
                    let leaf = format!("{base}/{{_owned_key}}");
                    if authored_paths.iter().any(|(_,p)| conflicts(base,p) || conflicts(&leaf,p)) {
                        return Err(fail("An owned record address conflicts with an existing route.".into(),s));
                    }
                    for (route,methods) in [(base,&["GET","*"][..]),(leaf.as_str(),&["GET",verb,"*"][..])] {
                        for method in methods {
                            let action = if *method == verb {
                                St::Assign { target: current.clone(), expr: data.clone() }
                            } else { St::Eval(data.clone()) };
                            let mut ops = self.account_refresh(s);
                            ops.push(at(action,s));
                            api_route(method,route,ops,s,true)?;
                        }
                    }
                }
                links.push_str(&format!("<li>GET <a href=\"{path}\">{path}</a> (owned records)</li>"));
                continue;
            }
            if let Some(args) = app_marker(e, "app_rest") {
                let path = text_value(&args[0]);
                let role = text_value(&args[1]);
                let accounts = self.app.as_ref().unwrap().accounts.is_some();
                if !role.is_empty() && !accounts {
                    return Err(fail("A resource role needs an app with accounts.".into(), s));
                }
                if !role.is_empty() && !self.app.as_ref().unwrap().accounts.as_ref().unwrap().contains(&role) {
                    return Err(fail(format!("The resource role \"{role}\" is not declared by the app."),s));
                }
                let current = self.app_var(&format!("__rest {path}"), &format!("their resource at {path}"));
                let access = if !role.is_empty() { format!("role: {role}") }
                    else if accounts { "signed-in".into() } else { "session".into() };
                for method in ["GET", "POST", "PUT", "PATCH", "DELETE", "*"] {
                    let data = piece("rest resource", vec![current.clone(),
                        builtin("api_resource", vec![text(&path), text(&access)])]);
                    let action = if matches!(method, "GET" | "*") { St::Eval(data) }
                        else { St::Assign { target: current.clone(), expr: data } };
                    let mut ops = vec![at(action, s)];
                    if accounts {
                        let roles = if role.is_empty() { vec![] } else { vec![role.clone()] };
                        let cond = allowed(self, &roles);
                        let deny = at(St::Eval(piece("rest denied", vec![])), s);
                        let mut auth = self.account_refresh(s);
                        auth.push(at(St::If { cond, then: body(ops),
                            else_: RefCell::new(Some(vec![deny])) }, s));
                        ops = auth;
                    }
                    api_route(method, &path, ops, s, true)?;
                    if method != "*" {
                        links.push_str(&format!("<li>{method} <a href=\"{path}\">{path}</a></li>"));
                    }
                }
                continue;
            }
            let args = app_marker(e, "app_api").unwrap();
            let path = text_value(&args[0]);
            let value = &args[1];
            let Ex::Var(v) = &value.k else { unreachable!() };
            let app = self.app.as_ref().unwrap();
            if app.accounts.is_some() && v.name == "accounts" {
                return Err(fail("An app API can't publish the accounts list. Make a list with just the public fields first.".into(), s));
            }
            if let Some(said) = v.name.strip_prefix(USER).and_then(|n| app.keeps.get(n)) {
                return Err(fail(format!("The app keeps {} for every visitor, so they are no one's own: write the {}, not their {}.", said, said, said), s));
            }
            let mut first = Vec::new();
            if let Some(st) = starts.first().filter(|_| v.scope == "user") {
                let started = self.app_var("__started", "their start");
                let mut then = vec![at(St::Assign { target: started.clone(), expr: num(1) }, st)];
                then.extend(start_body.iter().cloned());
                first.push(at(St::If { cond: cmp("==", started, num(0)), then: body(then), else_: RefCell::new(None) }, st));
            }
            let data = builtin("api_data", vec![value.clone(), args[0].clone()]);
            first.push(reply(piece("api json", vec![data]), s));
            api_route("GET", &path, first, s, false)?;
            links.push_str(&format!("<li>GET <a href=\"{0}\">{0}</a></li>", path));
        }
        let docs = format!("<!DOCTYPE html><html lang=\"en\"><meta charset=\"utf-8\"><title>API</title><h1>API</h1><ul>{}</ul><p><a href=\"/openapi.json\">OpenAPI document</a></p></html>", links);
        let source = &apis[0];
        api_route("GET", "/api", vec![reply(text(&docs), source)], source, false)?;
        api_route("GET", "/openapi.json", vec![reply(piece("api json", vec![builtin("api_schema", vec![])]), source)], source, false)?;
        for (version, source) in &versions {
            api_route("GET", &format!("/api/{version}/openapi.json"),
                vec![reply(piece("api json", vec![builtin("api_schema", vec![text(version)])]), source)],
                source, false)?;
        }
        Ok(out)
    }

    /// At the start of each screen and tap of an app with accounts: the visitor's account as it is now (an admin may
    /// have changed their role; a removed account is signed out).
    fn account_refresh(&mut self, s: &S) -> Vec<S> {
        let at = |k: St| -> S { Rc::new(Stmt { line: s.line, file: s.file.clone(), authored_if: None, k }) };
        self.globals.entry("__account".into()).or_insert_with(|| "account".into());
        let acct = self.make_var("__account");
        let seen = self.app_var("__account seen", "their account seen");
        let found = vec![
            at(St::Assign { target: self.app_var("role", "their role"), expr: field(acct.clone(), "role", "role") }),
            at(St::Assign { target: seen.clone(), expr: num(1) }),
        ];
        let accounts = self.make_var("accounts");
        let mut matches = cmp("==", field(acct.clone(), "email", "email"), self.app_var("email", "their email"));
        if self.app.as_ref().is_some_and(|app| app.email_links) {
            matches = logic("and", vec![matches, cmp("==", field(acct.clone(), "email_verified", "email verified"), num(1)),
                cmp("==", field(acct.clone(), "login_revision", "login revision"),
                    self.app_var("authversion", "their authversion"))]);
        }
        let each = at(St::If { cond: matches, then: body(found), else_: RefCell::new(None) });
        let refresh = vec![
            at(St::Assign { target: seen.clone(), expr: num(0) }),
            at(St::If {
                cond: cmp("!=", self.app_var("email", "their email"), text("")),
                then: body(vec![at(St::ForEach { var: acct.clone(), items: accounts, body: body(vec![each]), kind: RefCell::new(String::new()) })]),
                else_: RefCell::new(None),
            }),
            at(St::If {
                cond: cmp("==", seen, num(0)),
                then: body(vec![
                    at(St::Assign { target: self.app_var("email", "their email"), expr: text("") }),
                    at(St::Assign { target: self.app_var("role", "their role"), expr: text("") }),
                ]),
                else_: RefCell::new(None),
            }),
        ];
        if std::env::var("PLAIN_PRIVATE_MFA_REFRESH").as_deref() == Ok("1") {
            return vec![at(St::Eval(builtin("mfa_refresh", vec![])))];
        }
        if std::env::var("PLAIN_EXPERIMENTAL_OIDC").as_deref() == Ok("1") {
            vec![at(St::If { cond: builtin("oidc_current", vec![]), then: body(vec![]),
                             else_: RefCell::new(Some(refresh)) })]
        } else { refresh }
    }

    /// The kind of the things in a list kept in a database: shards are shard, boxes box, entries entry.
    fn stored_kind(&self, name: &str, said: &str, node: &S) -> Res<Kind> {
        let last = name.split(' ').last().unwrap_or(name);
        let mut cands = Vec::new();
        if let Some(c) = last.strip_suffix('s') {
            cands.push(c.to_string());
        }
        if let Some(c) = last.strip_suffix("es") {
            cands.push(c.to_string());
        }
        if let Some(c) = last.strip_suffix("ies") {
            cands.push(format!("{}y", c));
        }
        for c in cands {
            if !c.is_empty() {
                if let Some(k) = self.kinds.by_name.get(&c) {
                    return Ok(k.clone());
                }
            }
        }
        let one = last.strip_suffix('s').unwrap_or(last);
        Err(EngError::new(
            format!("The app keeps {} in a database, a row for each one, so it needs to know what one is: describe it, like: a {} has a name and a code.", said, one),
            node.line,
            &node.file,
        ))
    }

    /// The lists kept in a database: read back once the program's own first sentences have run, and written (only
    /// the rows that changed) when each rule ends.
    // Match the Python app lowering, stitching the SQL commit into the existing memory snapshot.
    fn lower_atomic_kept(out: &[S], stored: &[(E,String,Kind,S)]) -> Res<()> {
        if std::env::var("PLAIN_EXPERIMENTAL_ATOMIC_KEPT").as_deref()!=Ok("1") { return Ok(()) }
        for handler in out {
            let St::Handler { body: handler_body, .. } = &handler.k else { continue };
            let groups=walk(&handler_body.borrow());
            for group in groups {
                let St::Try {body: group_body,..}= &group.k else { continue };
                if !is_as_one(&group) { continue }
                let stmts=walk(&group_body.borrow());
                let mut nodes=Vec::new();
                for s in &stmts { for e in stmt_exprs(s) { walk_expr(&e,&mut nodes); } }
                let used: std::collections::HashSet<_> = nodes.iter().filter_map(|e|e.var())
                    .filter(|v|v.scope=="global").map(|v|v.name.as_str()).collect();
                let selected: Vec<_> = stored.iter().filter(|(e,_,_,_)|used.contains(e.var().unwrap().name.as_str())).collect();
                let err=|text|EngError::new(text,group.line,&group.file);
                if selected.len()!=2 || selected[0].1!=selected[1].1 || selected[0].1.is_empty() || selected[0].1==":memory:" {
                    return Err(err("One SQLite change needs exactly two kept tables in the same persistent database."));
                }
                if stmts.iter().any(|s|!matches!(&s.k, St::Assign{..}|St::AddTo{..}|St::If{..}))
                    || nodes.iter().any(|e|!matches!(&e.k,
                        Ex::Var(_)|Ex::Text(_)|Ex::Num(_)|Ex::Dec(_)|Ex::BoolLit(_)|Ex::Truth|Ex::New(..)
                        |Ex::Field{..}|Ex::Index{..}|Ex::Lookup{..}|Ex::ListLit(_)|Ex::Concat(_)|Ex::Bin(..)
                        |Ex::Cmp{..}|Ex::Logic(..)|Ex::Nothing)) {
                    return Err(err("A kept SQLite change preview accepts only in-memory mutations without calls or early exit."));
                }
                let mut args=vec![text(&selected[0].1)];
                for (var,_,_,_) in selected {
                    args.push(text(&var.var().unwrap().name.replace(' ', "_")));
                    args.push(builtin("to_json",vec![var.clone()]));
                }
                group_body.borrow_mut().push(Rc::new(Stmt { line: group.line,file:group.file.clone(),
                    authored_if: None,k:St::Eval(builtin("db_keep_pair",args)) }));
            }
        }
        Ok(())
    }

    fn keep_stored(&mut self, out: Vec<S>, stored: &[(E, String, Kind, S)],
                   indexes: &IndexMap<String, IndexMap<(bool, Vec<String>), S>>) -> Res<Vec<S>> {
        if stored.is_empty() {
            return Ok(out);
        }
        Self::lower_atomic_kept(&out,stored)?;
        let mut loads = Vec::new();
        let mut keeps = Vec::new();
        let protect_unique = indexes.values().any(|defs| defs.keys().any(|(unique, _)| *unique));
        for (v, file, kind, s) in stored {
            let at = |k: St| -> S { Rc::new(Stmt { line: s.line, file: s.file.clone(), authored_if: None, k }) };
            let name = match &v.k {
                Ex::Var(r) => r.name.clone(),
                _ => unreachable!(),
            };
            let display = match &v.k {
                Ex::Var(r) => r.display.clone(),
                _ => unreachable!(),
            };
            let place = vec![text(file), text(&name.replace(' ', "_"))];
            let rows_name = format!("__rows {}", name);
            self.globals.entry(rows_name.clone()).or_insert_with(|| format!("the rows of {}", display));
            let rows = self.make_var(&rows_name);
            let keep = || {
                let mut args = place.clone();
                args.push(builtin("to_json", vec![v.clone()]));
                St::Eval(builtin("db_keep", args))
            };
            loads.push(at(St::Assign { target: rows.clone(), expr: builtin("db_rows", place.clone()) }));
            let read = ex(Ex::FromJson(rows.clone(), Spec::List(Box::new(Spec::Kind(kind.clone()))), Cell::new(false)));
            loads.push(at(St::If {
                cond: cmp("!=", rows.clone(), text("")),
                then: body(vec![at(St::Assign { target: v.clone(), expr: read })]),
                else_: RefCell::new(None),
            }));
            loads.push(at(St::Assign { target: rows.clone(), expr: text("") }));
            // Migration and restore tooling read the consecutive db_rows/FromJson pair.
            if let Some(definitions) = indexes.get(&name) {
                let quote = |part: &str| format!("\"{}\"", part.replace('"', "\"\""));
                let table = name.replace(' ', "_");
                let mut columns = Vec::new();
                let mut entries = Vec::new();
                for (unique, fields) in definitions.keys() {
                    for key in fields {
                        if !columns.contains(key) { columns.push(key.clone()) }
                    }
                    let identity = std::iter::once(&table).chain(fields.iter()).map(|key|
                        key.as_bytes().iter().map(|ch| format!("{ch:02x}")).collect::<String>()
                    ).collect::<Vec<_>>().join("_");
                    let index = format!("plain_{}_{}", if *unique { 'u' } else { 'i' }, identity);
                    let sql = format!("CREATE {}INDEX {} ON {} ({})", if *unique { "UNIQUE " } else { "" },
                                      quote(&index), quote(&table),
                                      fields.iter().map(|f| quote(f)).collect::<Vec<_>>().join(", "));
                    entries.push([index, sql]);
                }
                let plan = serde_json::to_string(&(columns, entries)).unwrap();
                let idx = definitions.first().unwrap().1;
                let mut args = place.clone();
                args.push(text(&plan));
                loads.push(Rc::new(Stmt { line: idx.line, file: idx.file.clone(), authored_if: None,
                    k: St::Eval(builtin("db_indexes", args)) }));
            }
            loads.push(at(keep()));
            keeps.push(at(keep()));
        }
        let last = out.iter().rposition(|s| !matches!(s.k, St::Handler { .. }));
        let split = last.map(|i| i + 1).unwrap_or(0);
        let mut res: Vec<S> = out[..split].to_vec();
        res.extend(loads);
        res.extend(out[split..].iter().cloned());
        for s in &res {
            if let St::Handler { body, .. } = &s.k {
                body.borrow_mut().extend(keeps.iter().cloned());
                if protect_unique {
                    // The only kept write is last; preserve the SQLite error and undo live
                    // mutations under the rule lock before another request can observe them.
                    let at = |k: St| Rc::new(Stmt {
                        line: s.line, file: s.file.clone(), authored_if: None, k
                    });
                    let stmts = std::mem::take(&mut *body.borrow_mut());
                    let undo = at(St::Eval(builtin("indexed_undo", vec![])));
                    *body.borrow_mut() = vec![at(St::Try {
                        body: RefCell::new(stmts),
                        handler: RefCell::new(Some(vec![undo])),
                    })];
                }
            }
        }
        Ok(res)
    }
}

/// Typed fields of the visible receiver, with physical UTF-16 replacement coordinates.
pub fn assignment_fields(src: &str, file: &str, line: usize, character: usize)
    -> Option<(usize, Vec<(String, String)>)>
{
    use crate::syntax::split_sentences_with_origins;
    use crate::types::{check, Ty};
    let row = src.split('\n').nth(line)?;
    let units: Vec<_> = row.encode_utf16().collect();
    let head = String::from_utf16(units.get(..character)?).ok()?;
    let tail = String::from_utf16(units.get(character..)?).ok()?;
    let physical = split_sentences_with_origins(&head, file).ok()?;
    let &(_, column) = physical.last()?.1.first()?.as_ref()?;
    let byte = head.char_indices().nth(column as usize - 1)?.0;
    let (before, candidate) = head.split_at(byte);
    let lower = candidate.to_ascii_lowercase();
    let prefix = lower.strip_prefix("set the ")?;
    let field = prefix.strip_suffix(' ').unwrap_or(prefix);
    if (!prefix.is_empty() && field.is_empty()) ||
       (!field.is_empty() && field.split(' ').any(|word| word.is_empty() || !word.bytes().all(|b| b.is_ascii_lowercase()))) {
        return None;
    }
    let lower_tail = tail.to_ascii_lowercase();
    let raw_receiver = lower_tail.strip_prefix(" of ")?;
    let boundary = raw_receiver.bytes().position(|b| !(b.is_ascii_alphanumeric() || b == b'_'))
        .unwrap_or(raw_receiver.len());
    let (receiver, suffix) = raw_receiver.split_at(boundary);
    let suffix = suffix.strip_prefix(" to")?;
    if receiver.is_empty() || !receiver.as_bytes()[0].is_ascii_lowercase()
        || !matches!(suffix.as_bytes().first(), None | Some(b' ' | b'.')) {
        return None;
    }
    let start = before.encode_utf16().count() + "set the ".len();
    let mut probe: String = src.split_inclusive('\n').take(line).collect();
    probe.push_str(&format!("{before}say {receiver}."));
    let fields = (|| {
        let (mut prog, funcs) = parse_program(&probe, file, &mut Lexicon::load(), false).ok()?;
        let types = check(&mut prog, &funcs).ok()?;
        let st = walk(&prog).into_iter().filter(|s| s.file == file && s.line as usize == line + 1 && matches!(s.k, St::Print(_))).last()?;
        let St::Print(parts) = &st.k else { return None; };
        if parts.len() != 1 || !matches!(parts[0].k, Ex::Var(_)) { return None; }
        let Ty::C(ty) = types.of(&parts[0]) else { return None; };
        let kind = types.kinds().get(ty.name.strip_prefix("Kind:")?)?;
        if !kind.members.is_empty() { return None; }
        Some(types.kind_fields(kind).into_iter().filter_map(|(key, ty)| {
            let label = kind.field_display.get(&key)?;
            (label.is_ascii() && label.to_ascii_lowercase().starts_with(prefix))
                .then(|| (label.clone(), types.words(&ty)))
        }).collect())
    })().unwrap_or_default();
    Some((start, fields))
}

/// Exact-type names after "set ... to". The cursor uses zero-based LSP UTF-16 offsets.
/// None means fall back to ordinary completion, unlike an empty typed result.
pub fn assignment_values(src: &str, file: &str, line: usize, character: usize) -> Option<Vec<(String, String)>> {
    use crate::types::{check, Ty};
    fn same(a: &Ty, b: &Ty) -> bool {
        match (a, b) {
            (Ty::C(x), Ty::C(y)) => x.name == y.name && x.args.len() == y.args.len()
                && x.args.iter().zip(&y.args).all(|(a, b)| same(a, b)),
            _ => false,
        }
    }
    let row = src.split('\n').nth(line)?;
    let head = String::from_utf16(&row.encode_utf16().take(character).collect::<Vec<_>>()).ok()?;
    let mut lx = Lexicon::load();
    let toks = canonical(&head, (line + 1) as u32, file, &lx).ok()?;
    if toks.len() < 3 || toks[0].kind != "SET" || toks.last()?.kind != "TO" {
        return None;
    }
    // A field target that fails on this line is not a newly declared name.
    let field_target = toks.len() >= 5 && toks[toks.len()-3].is_word(&["of"])
        && toks[toks.len()-2].kind == "WORD" && toks[1..toks.len()-3].iter().all(|t| t.kind == "WORD");
    let fallback = |error: crate::syntax::EngError| {
        (field_target && error.file == file && error.line as usize == line + 1).then(Vec::new)
    };
    // Read the target back into itself. Only check the prefix, never run it.
    let mut probe: String = src.split_inclusive('\n').take(line).collect();
    probe.push_str(&format!("{} {}.", head, show(&toks[1..toks.len()-1])));
    let (mut prog, funcs) = match parse_program(&probe, file, &mut lx, false) {
        Ok(parsed) => parsed,
        Err(error) => return fallback(error),
    };
    let types = match check(&mut prog, &funcs) {
        Ok(types) => types,
        Err(error) => return fallback(error),
    };
    let stmt = walk(&prog).into_iter().find(|s| s.line as usize == line + 1 && s.file == file && matches!(s.k, St::Assign { .. }))?;
    let St::Assign { expr, .. } = &stmt.k else { return None };
    if !matches!(expr.k, Ex::Field { .. } | Ex::Var(_) | Ex::Lookup { .. }) {
        return None;
    }
    let expected = types.of(expr);
    let owner = prog.iter().find_map(|s| match &s.k {
        St::FuncDef(sig) if walk(&sig.body.borrow()).iter().any(|t| Rc::ptr_eq(t, &stmt)) => Some(&sig.name),
        _ => None,
    });
    let mut visible: IndexMap<String, Ty> = types.variables("global").into_iter()
        .filter(|(n, _, _)| !n.starts_with(USER)).map(|(n, _, t)| (n, t)).collect();
    if let Some(owner) = owner {
        for (n, f, t) in types.variables("local") {
            if &f == owner {
                visible.insert(n, t);
            }
        }
    }
    Some(visible.into_iter().filter(|(_, t)| same(&expected, t))
        .map(|(n, t)| (n.replace('.', "'s "), types.words(&t))).collect())
}

#[cfg(test)]
mod authored_if_tests {
    use super::*;

    #[test]
    fn prefix_and_postfix_conditions_keep_distinct_physical_spans() {
        let lx = Lexicon::load();
        let funcs = Funcs::default();
        let kinds = Kinds::default();
        let mut parser = Parser::new(&lx, &funcs, &kinds, false, false);
        let src = "say 2 if 10 is greater than 5. say 1 if 9 is greater than 5.\n\
                   if “Қ” is “Қ” or\n  “ә” is “ә”, say “ok”.\n";
        let expected = [
            AuthoredSpan { start: (1, 7), end: (1, 30) },
            AuthoredSpan { start: (1, 38), end: (1, 60) },
            AuthoredSpan { start: (2, 1), end: (3, 13) },
        ];
        let mapped = split_sentences_with_origins(src, "branch.eng").unwrap();
        assert_eq!(mapped.len(), expected.len());
        for ((sentence, physical), expected) in mapped.into_iter().zip(expected) {
            parser.line = sentence.line;
            parser.file.clone_from(&sentence.file);
            let (tokens, offsets): (Vec<_>, Vec<_>) =
                canonical_with_offsets(&sentence.text, sentence.line, &sentence.file, &lx)
                .unwrap().into_iter().unzip();
            let origins = SentenceOrigins { offsets: &offsets, physical: &physical, legacy: true };
            let Node::Stmt(stmt) = parser.sentence_with_origins(&tokens, Some(&origins)).unwrap() else { panic!("expected If") };
            assert_eq!(stmt.file, "branch.eng");
            assert_eq!(stmt.authored_if.as_deref(), Some(&expected));
            assert_eq!(clone_body(&[stmt], "a", "b")[0].authored_if.as_deref(), Some(&expected));
            let Node::Stmt(plain) = parser.sentence(&tokens).unwrap() else { panic!("expected If") };
            assert!(plain.authored_if.is_none());
        }
    }
}


#[cfg(test)]
mod program_lexicon_boundary_tests {
    use super::*;

    #[test]
    fn reused_vocabulary_starts_each_program_without_old_field_words() {
        let mut lx = Lexicon::load();
        for _ in 0..2 {
            assert!(parse_program("a marker has a text.\n", "first.eng", &mut lx, false).is_ok());
            assert!(lx.protected.contains("text"));
            assert!(parse_test_program(
                "use the text \"helper.eng\".\n", "second.eng", &mut lx, "helper.eng", "say 42.\n",
            ).is_ok());
            assert!(!lx.protected.contains("text"));
        }
    }
}
