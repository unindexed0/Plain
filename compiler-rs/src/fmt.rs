//! plain fmt: one layout for every program. plainc/fmt.py does exactly the same.
//! The words stay as they are; the indentation follows the program's real structure.

use std::collections::{HashMap, HashSet};

use crate::core::*;
use crate::syntax::{continues, is_comment, normalize_quotes, LEXICON_JSON};

fn first_words(line: &str, contractions: &HashMap<String, String>) -> Vec<String> {
    let low = line.trim().to_lowercase().replace([',', '.', ':'], " ");
    let mut out = Vec::new();
    for w in low.split_whitespace() {
        match contractions.get(w) {
            Some(c) => out.extend(c.split_whitespace().map(String::from)),
            None => out.push(w.to_string()),
        }
    }
    out
}

fn starts_with(words: &[String], forms: &[Vec<String>]) -> bool {
    forms.iter().any(|f| words.len() >= f.len() && words[..f.len()] == f[..])
}

struct Walk<'a> {
    file: &'a str,
    chained: &'a dyn Fn(u32) -> bool,
    found: HashMap<u32, usize>,
    links: HashSet<u32>,
}

impl Walk<'_> {
    fn put(&mut self, line: u32, d: usize, f: &str) {
        if line > 0 && (if f.is_empty() { self.file } else { f }) == self.file {
            let e = self.found.entry(line).or_insert(d);
            *e = (*e).min(d);
        }
    }

    fn walk(&mut self, body: &[S], d: usize) {
        for s in body {
            if let St::FuncDef(sig) = &s.k {
                self.put(sig.line, d, &sig.file);
                self.walk(&sig.body.borrow(), d + 1);
                continue;
            }
            self.put(s.line, d, &s.file);
            if let St::If { then, else_, .. } = &s.k {
                self.walk(&then.borrow(), d + 1);
                if let Some(e) = else_.borrow().as_ref() {
                    let link = e.len() == 1 && matches!(e[0].k, St::If { .. }) && e[0].line != s.line && (self.chained)(e[0].line);
                    if link {
                        self.links.insert(e[0].line);
                    }
                    self.walk(e, if link { d } else { d + 1 });
                }
                continue;
            }
            for b in s.bodies() {
                self.walk(&b, d + 1);
            }
        }
    }
}

pub fn layout(src: &str, prog: &[S], file: &str) -> String {
    let data: serde_json::Value = serde_json::from_str(LEXICON_JSON).expect("lexicon.json");
    let words_of = |kw: &str| -> Vec<Vec<String>> {
        let mut v: Vec<Vec<String>> = data["words"][kw]
            .as_array()
            .unwrap()
            .iter()
            .map(|f| f.as_str().unwrap().split_whitespace().map(String::from).collect())
            .collect();
        v.sort_by_key(|f: &Vec<String>| std::cmp::Reverse(f.len()));
        v
    };
    let (ends, elses, errors) = (words_of("END"), words_of("OTHERWISE"), words_of("ON_ERROR"));
    let contractions: HashMap<String, String> =
        data["contractions"].as_object().unwrap().iter().map(|(a, b)| (a.clone(), b.as_str().unwrap().to_string())).collect();
    let raw: Vec<String> = normalize_quotes(src).split('\n').map(|l| l.replace('\t', "    ").trim_end().to_string()).collect();
    let chained = |n: u32| n > 0 && (n as usize) <= raw.len() && starts_with(&first_words(&raw[n as usize - 1], &contractions), &elses);
    let mut w = Walk { file, chained: &chained, found: HashMap::new(), links: HashSet::new() };
    w.walk(prog, 0);
    if let Ok(cases) = crate::syntax::split_sentences(src, file).and_then(crate::app_tests::split_tests) {
        for case in cases.1 {
            for step in case.steps { w.found.insert(step.line, 1); }
            w.found.insert(case.line, 0);
            if case.end > 0 { w.found.insert(case.end, 0); }
        }
    }
    let (found, links) = (w.found, w.links);
    let mut stmt_lines: Vec<u32> = found.keys().cloned().collect();
    stmt_lines.sort();
    let mut depth: HashMap<usize, usize> = HashMap::new();
    let (mut last_code, mut last_depth, mut start_depth): (Option<String>, i64, i64) = (None, 0, 0);
    for (k, text) in raw.iter().enumerate() {
        let n = k + 1;
        if text.trim().is_empty() || is_comment(text) {
            continue;
        }
        let low = text.trim().to_lowercase();
        if let Some(lc) = &last_code {
            if continues(lc) || low.starts_with("and then ") || low.starts_with("followed by ") {
                depth.insert(n, (start_depth + 1) as usize);
                last_code = Some(format!("{} {}", lc, text.trim()));
                continue;
            }
        }
        let wds = first_words(text, &contractions);
        let marks = starts_with(&wds, &elses) || starts_with(&wds, &errors);
        let d: i64 = if let Some(&f) = found.get(&(n as u32)) {
            f as i64 - if marks && !links.contains(&(n as u32)) { 1 } else { 0 }
        } else if ends.contains(&wds) {
            last_depth - 1
        } else if marks {
            let later = stmt_lines.iter().find(|&&l| l as usize > n).map(|l| found[l] as i64);
            later.unwrap_or(last_depth) - 1
        } else {
            0
        };
        let d = d.max(0);
        depth.insert(n, d as usize);
        start_depth = d;
        last_depth = d;
        last_code = Some(text.trim().to_string());
    }
    let mut entries: Vec<Option<usize>> = Vec::new();
    for (k, text) in raw.iter().enumerate() {
        if !text.trim().is_empty() {
            entries.push(Some(k + 1));
        } else if matches!(entries.last(), Some(Some(_))) {
            entries.push(None);
        }
    }
    while matches!(entries.last(), Some(None)) {
        entries.pop();
    }
    let mut out = Vec::new();
    for (k, e) in entries.iter().enumerate() {
        let n = match e {
            None => {
                out.push(String::new());
                continue;
            }
            Some(n) => *n,
        };
        let d = match depth.get(&n) {
            Some(d) => *d,
            None => entries[k + 1..].iter().flatten().find_map(|m| depth.get(m).cloned()).unwrap_or(0),
        };
        out.push(format!("{}{}", "  ".repeat(d), raw[n - 1].trim()));
    }
    out.join("\n") + "\n"
}
