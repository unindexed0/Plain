//! Run tests against the same native rules as a normal build, in a fresh process for each case.
use std::collections::{BTreeMap, HashMap};
use std::fmt::Write as _;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{Ipv4Addr, SocketAddr, TcpStream};
use std::process::{Command, Stdio};
use std::time::Duration;

use serde_json::Value;

use crate::core::{Ex, St};
use crate::parser::{app_slug, is_screen_header};
use crate::pyfmt::json_str;
use crate::syntax::{split_sentences, tokenize, EngError, Sentence, Tok};
use crate::{compile_source, llvm};

mod unit;
mod fixtures;
mod snapshots;
mod properties;
mod mocks;

enum Action {
    Open(String),
    Fill(String, String),
    Tap(String, Option<(String, String)>),
    Popup(String),
    Screen(String),
    Snapshot(String, bool),
    JsonSnapshot(String, String),
    Equal(String, String),
    Raise(String, String),
}

pub struct Step {
    pub line: u32,
    action: Action,
}

pub struct Case {
    name: String,
    file: String,
    pub line: u32,
    pub steps: Vec<Step>,
    pub end: u32,
}

fn words(tokens: &[Tok], values: &[&str]) -> bool {
    tokens.len() == values.len() && tokens.iter().zip(values).all(|(t, v)| t.is_word(&[v]))
}

pub(crate) fn test_header(text: &str) -> bool {
    let Some((word, rest)) = text.split_once(char::is_whitespace) else { return false };
    word.eq_ignore_ascii_case("test") && rest.trim_start().starts_with(['\'', '"'])
}

pub fn split_tests(sentences: Vec<Sentence>) -> Result<(Vec<Sentence>, Vec<Case>), EngError> {
    let mut rest = Vec::new();
    let mut cases = Vec::new();
    let mut active: Option<Case> = None;
    let mut same_line = false;
    let mut all = sentences.into_iter().peekable();
    while let Some(sentence) = all.next() {
        if active.as_ref().is_some_and(|c| same_line && sentence.line != c.line) {
            cases.push(active.take().unwrap());
        }
        if let Some(case) = active.as_mut() {
            if matches!(sentence.text.to_lowercase().as_str(), "that's all" | "that is all") {
                case.end = sentence.line;
                cases.push(active.take().unwrap());
            } else {
                let tokens = tokenize(&sentence.text, sentence.line, &sentence.file)?;
                if let Some(index) = tokens.windows(2).position(|t| words(t, &["and", "expect"])) {
                    case.steps.push(read_step(&tokens[..index], &sentence)?);
                    case.steps.push(read_step(&tokens[index + 1..], &sentence)?);
                } else {
                    case.steps.push(read_step(&tokens, &sentence)?);
                }
            }
            continue;
        }
        let follows = all.peek().is_some_and(|s| {
            let first = s.text.split(|c: char| !c.is_alphanumeric() && c != '_').next().unwrap_or("").to_lowercase();
            matches!(first.as_str(), "open" | "fill" | "tap" | "expect")
        });
        if !test_header(&sentence.text) || !(sentence.header_colon || follows) {
            rest.push(sentence);
            continue;
        }
        let tokens = tokenize(&sentence.text, sentence.line, &sentence.file)?;
        if tokens.len() != 2 || tokens[1].kind != "STR" || tokens[1].value.trim().is_empty() {
            return Err(EngError::new("Write a test name like: test \"A visitor can save\".", sentence.line, &sentence.file));
        }
        active = Some(Case { name: tokens[1].value.clone(), file: sentence.file.clone(),
                             line: sentence.line, steps: Vec::new(), end: 0 });
        same_line = sentence.header_colon;
        if !same_line && all.peek().is_none() {
            return Err(EngError::new("Close the test with \"that's all\".", sentence.line, &sentence.file));
        }
    }
    if let Some(case) = active {
        if !same_line {
            return Err(EngError::new("Close the test with \"that's all\".", case.line, &case.file));
        }
        cases.push(case);
    }
    Ok((rest, cases))
}

fn read_step(t: &[Tok], s: &Sentence) -> Result<Step, EngError> {
    let values = |tokens: &[Tok]| tokens.iter().map(|x| x.value.as_str()).collect::<Vec<_>>().join(" ");
    let step = |action| Ok(Step { line: s.line, action });
    if t.len() == 4 && words(&t[..2], &["open", "the"]) && t[2].kind == "STR" && words(&t[3..], &["screen"]) {
        return step(Action::Open(t[2].value.clone()));
    }
    let n = t.len();
    if n >= 5 && words(&t[..2], &["fill", "their"]) && words(&t[n - 2..n - 1], &["with"])
        && t[n - 1].kind == "STR" && t[2..n - 2].iter().all(|x| x.kind == "WORD")
    {
        return step(Action::Fill(values(&t[2..n - 2]), t[n - 1].value.clone()));
    }
    if n >= 2 && words(&t[..1], &["tap"]) && t[1].kind == "STR" {
        if n == 2 {
            return step(Action::Tap(t[1].value.clone(), None));
        }
        if n >= 6 && words(&t[2..4], &["with", "their"]) && t[n - 1].kind == "STR"
            && t[4..n - 1].iter().all(|x| x.kind == "WORD")
        {
            return step(Action::Tap(t[1].value.clone(), Some((values(&t[4..n - 1]), t[n - 1].value.clone()))));
        }
    }
    if n == 4 && words(&t[..3], &["expect", "the", "popup"]) && t[3].kind == "STR" {
        return step(Action::Popup(t[3].value.clone()));
    }
    if n == 6 && words(&t[..5], &["expect", "the", "screen", "to", "show"]) && t[5].kind == "STR" {
        return step(Action::Screen(t[5].value.clone()));
    }
    let text_snapshot = n == 7 && words(&t[..6], &["expect", "the", "screen", "to", "match", "snapshot"]);
    let html_snapshot = n == 8 && words(&t[..7], &["expect", "the", "screen", "html", "to", "match", "snapshot"]);
    if (text_snapshot || html_snapshot) && t[n - 1].kind == "STR" {
        let name = &t[n - 1].value;
        if !snapshots::valid(name) {
            return Err(EngError::new("Use a simple snapshot name (ASCII letters, digits, underscores or hyphens).", s.line, &s.file));
        }
        return step(Action::Snapshot(name.clone(), html_snapshot));
    }
    if n == 9 && words(&t[..3], &["expect", "json", "at"]) && t[3].kind == "STR"
        && words(&t[4..8], &["to", "match", "the", "snapshot"]) && t[8].kind == "STR"
    {
        if !snapshots::valid(&t[8].value) {
            return Err(EngError::new("Use a simple snapshot name (ASCII letters, digits, underscores or hyphens).", s.line, &s.file));
        }
        return step(Action::JsonSnapshot(t[8].value.clone(), t[3].value.clone()));
    }
    if t.first().is_some_and(|x| x.is_word(&["expect"])) {
        let mut depth = 0;
        let text = |ts: &[Tok]| ts.iter().map(|x| x.text.as_str()).collect::<Vec<_>>().join(" ");
        for i in 1..n.saturating_sub(2) {
            if i > 1 && depth == 0 && words(&t[i..i + 2], &["to", "be"]) {
                return step(Action::Equal(text(&t[1..i]), text(&t[i + 2..])));
            }
            if i > 1 && depth == 0 && i + 3 == n && words(&t[i..i + 2], &["to", "raise"]) && t[n-1].kind == "STR" {
                return step(Action::Raise(text(&t[1..i]), t[n-1].text.clone()));
            }
            depth += i32::from(t[i].kind == "LP") - i32::from(t[i].kind == "RP");
        }
    }
    Err(EngError::new(concat!("Write a test action like: open the \"Home\" screen, fill their name with \"Ana\", ",
                            "tap \"Save\", or expect the popup \"Saved\"."), s.line, &s.file))
}

fn executable_source(source: &str, cases: &[Case]) -> (String, HashMap<u32, u32>) {
    let mut output = format!("{source}\n");
    let mut locations = HashMap::new();
    let mut line = source.bytes().filter(|&b| b == b'\n').count() as u32 + 2;
    for (i, case) in cases.iter().enumerate() {
        for (j, step) in case.steps.iter().enumerate() {
            if let Action::Equal(actual, expected) = &step.action {
                let _ = writeln!(output, "when someone opens \"/__plain_test/{i}/{j}\"");
                let _ = writeln!(output, "  reply ({expected}) as json.\n  reply ({actual}) as json.\nthat's all.");
                for n in line..line + 4 {
                    locations.insert(n, step.line);
                }
                line += 4;
            }
        }
    }
    (output, locations)
}

fn decode_html(s: &str) -> String {
    s.replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", "\"").replace("&#39;", "'").replace("&amp;", "&")
}

fn attr(tag: &str, key: &str) -> String {
    let marker = format!(" {key}=\"");
    tag.split_once(&marker).and_then(|(_, suffix)| suffix.split_once('"')).map_or(String::new(), |(v, _)| decode_html(v))
}

fn tags<'a>(page: &'a str, name: &str) -> Vec<(&'a str, &'a str)> {
    let pattern = format!("<{name}");
    page.match_indices(&pattern).filter_map(|(i, _)| {
        let rest = &page[i + pattern.len()..];
        if !rest.starts_with(|c: char| c.is_whitespace() || c == '>') { return None; }
        let end = i + pattern.len() + rest.find('>')? + 1;
        Some((&page[i..end], &page[end..]))
    }).collect()
}

fn form_values(page: &str) -> BTreeMap<String, String> {
    let mut fields = BTreeMap::new();
    for (tag, _) in tags(page, "input") {
        let name = attr(tag, "name");
        let kind = attr(tag, "type");
        if name.starts_with("f-") && kind != "file" && (kind != "checkbox" || tag.contains(" checked")) {
            fields.insert(name, attr(tag, "value"));
        }
    }
    for (tag, rest) in tags(page, "select") {
        let Some((content, _)) = rest.split_once("</select>") else { continue };
        let options = tags(content, "option");
        if let Some((option, _)) = options.iter().find(|(t, _)| t.contains(" selected")).or_else(|| options.first()) {
            fields.insert(attr(tag, "name"), attr(option, "value"));
        }
    }
    for (tag, rest) in tags(page, "textarea") {
        if let Some((content, _)) = rest.split_once("</textarea>") {
            fields.insert(attr(tag, "name"), decode_html(content));
        }
    }
    fields
}

fn form_part(s: &str) -> String {
    let mut output = String::new();
    for b in s.bytes() {
        if b.is_ascii_alphanumeric() || b"_.~-".contains(&b) {
            output.push(b as char);
        } else if b == b' ' {
            output.push('+');
        } else {
            let _ = write!(output, "%{b:02X}");
        }
    }
    output
}

struct Visitor {
    port: u16,
    cookie: String,
    token: String,
    path: String,
    page: String,
}

impl Visitor {
    fn request(&mut self, start: &str, mut form: Option<BTreeMap<String, String>>) -> Result<(String, String), String> {
        let mut path = start.to_string();
        for _ in 0..12 {
            if !path.starts_with('/') || path.starts_with("//") || path.contains(['\r', '\n', ' ']) {
                return Err("The app tried to open an address outside the test site.".into());
            }
            let timeout = Duration::from_secs(10);
            let addr = SocketAddr::from((Ipv4Addr::LOCALHOST, self.port));
            let mut socket = TcpStream::connect_timeout(&addr, timeout).map_err(|e| e.to_string())?;
            socket.set_read_timeout(Some(timeout)).map_err(|e| e.to_string())?;
            socket.set_write_timeout(Some(timeout)).map_err(|e| e.to_string())?;
            let method = if form.is_some() { "POST" } else { "GET" };
            let body = form.take().map_or(String::new(), |items| items.into_iter()
                .map(|(key, value)| format!("{}={}", form_part(&key), form_part(&value))).collect::<Vec<_>>().join("&"));
            let request = format!("{method} {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\nCookie: {}\r\n",
                                  self.cookie);
            let tail = format!("X-Plain-CSRF: {}\r\nContent-Type: application/x-www-form-urlencoded\r\nContent-Length: {}\r\n\r\n{body}",
                               self.token, body.len());
            socket.write_all(request.as_bytes()).and_then(|_| socket.write_all(tail.as_bytes())).map_err(|e| e.to_string())?;
            let mut response = String::new();
            socket.read_to_string(&mut response).map_err(|e| e.to_string())?;
            let (headers, body) = response.split_once("\r\n\r\n").ok_or("The app sent an invalid response.")?;
            let mut lines = headers.split("\r\n");
            let status = lines.next().and_then(|line| line.split_whitespace().nth(1)).ok_or("The app sent an invalid status.")?;
            let mut location = "";
            for (name, value) in lines.filter_map(|line| line.split_once(':')) {
                if name.eq_ignore_ascii_case("Set-Cookie") { self.cookie = value.trim().split(';').next().unwrap_or("").into(); }
                if name.eq_ignore_ascii_case("X-Plain-CSRF") { self.token = value.trim().into(); }
                if name.eq_ignore_ascii_case("Location") { location = value.trim(); }
            }
            match status {
                "200" => return Ok((path, body.into())),
                "303" => path = location.into(),
                _ => return Err(format!("The app answered HTTP {status} at {path}.")),
            }
        }
        Err("The app redirected too many times.".into())
    }

    fn open(&mut self, path: &str, fields: Option<BTreeMap<String, String>>) -> Result<(), String> {
        (self.path, self.page) = self.request(path, fields)?;
        Ok(())
    }
}

fn visible(page: &str) -> String {
    let main = page.split_once("<main>").and_then(|(_, tail)| tail.split_once("</main>")).map_or("", |(main, _)| main);
    let mut plain = String::new();
    let mut in_tag = false;
    for c in main.chars() {
        if in_tag {
            if c == '>' { in_tag = false; }
        } else if c == '<' {
            in_tag = true;
            plain.push(' ');
        } else {
            plain.push(c);
        }
    }
    decode_html(&plain).split_whitespace().collect::<Vec<_>>().join(" ")
}

fn equal_values(a: &Value, b: &Value) -> bool {
    match (a, b) {
        (Value::Array(a), Value::Array(b)) => a.len() == b.len() && a.iter().zip(b).all(|(a, b)| equal_values(a, b)),
        (Value::Object(a), Value::Object(b)) => a.len() == b.len()
            && a.iter().all(|(k, a)| b.get(k).is_some_and(|b| equal_values(a, b))),
        (Value::Number(a), Value::Number(b)) if a.is_f64() || b.is_f64() => a.as_f64() == b.as_f64(),
        _ => a == b,
    }
}

fn perform(visitor: &mut Visitor, case: &Case, index: usize, snapshots: &mut snapshots::Snapshots<'_>) -> Result<(), String> {
    let mut pending = BTreeMap::new();
    for (j, step) in case.steps.iter().enumerate() {
        let result = (|| {
            match &step.action {
                Action::Open(name) => {
                    visitor.open(&format!("/{}", app_slug(name)), None)?;
                    pending.clear();
                }
                Action::Fill(field, value) => {
                    pending.insert(format!("f-{}", app_slug(field)), value.clone());
                }
                Action::Tap(name, field) => {
                    let tap = format!("/tap/{}", app_slug(name));
                    if !visitor.page.contains(&format!("formaction=\"{tap}\"")) {
                        return Err(format!("There is no {} button on this screen.", json_str(name)));
                    }
                    let mut fields = form_values(&visitor.page);
                    fields.append(&mut pending);
                    if let Some((key, value)) = field {
                        fields.insert(format!("f-{}", app_slug(key)), value.clone());
                    }
                    fields.insert("_back".into(), visitor.path.clone());
                    visitor.open(&tap, Some(fields))?;
                }
                Action::Popup(expected) => {
                    let got = visitor.page.split_once("<div class=\"popup\" role=\"status\">")
                        .and_then(|(_, tail)| tail.split_once("</div>")).map(|(p, _)| decode_html(p));
                    if got.as_ref() != Some(expected) {
                        let actual = got.as_ref().map_or("no popup".into(), |s| json_str(s));
                        return Err(format!("Expected popup {}, got {actual}.", json_str(expected)));
                    }
                }
                Action::Screen(expected) => {
                    let actual = visible(&visitor.page);
                    if !actual.contains(expected) {
                        return Err(format!("Expected the screen to show {}, got {}.", json_str(expected), json_str(&actual)));
                    }
                }
                Action::JsonSnapshot(name, path) => {
                    let (_, body) = visitor.request(path, None)?;
                    snapshots.check(name, body, "json")?;
                }
                Action::Snapshot(name, html) => {
                    if *html {
                        let main = visitor.page.split_once("<main>").and_then(|(_, tail)| tail.split_once("</main>"))
                            .map(|(main, _)| main).filter(|main| !main.is_empty())
                            .ok_or("The screen did not send a main HTML element.")?;
                        let content = if visitor.token.is_empty() {
                            main.to_string()
                        } else {
                            main.replacen(&format!(r#"name="_csrf" value="{}""#, visitor.token),
                                          r#"name="_csrf" value="[csrf]""#, 1)
                        };
                        snapshots.check(name, format!("<main>{content}</main>\n"), "html")?;
                    } else {
                        snapshots.check(name, format!("{}\n", visible(&visitor.page)), "txt")?;
                    }
                }
                Action::Raise(_, _) => return Err("Expected errors require a test without screens.".into()),
                Action::Equal(_, _) => {
                    let (_, body) = visitor.request(&format!("/__plain_test/{index}/{j}"), None)?;
                    let (expected, actual) = body.split_once('\n').ok_or("The test did not return both values.")?;
                    let parse = |s| serde_json::from_str::<Value>(s).map_err(|_| "The test did not return JSON values.");
                    let (expected, actual) = (parse(expected)?, parse(actual)?);
                    if !equal_values(&expected, &actual) {
                        return Err(format!("Expected {expected}, got {actual}."));
                    }
                }
            }
            Ok(())
        })();
        result.map_err(|err| format!("line {}: {err}", step.line))?;
    }
    Ok(())
}

type AppTracePoints = BTreeMap<llvm::TracePoint, bool>;
type AppTrace = Vec<(String, Option<AppTracePoints>)>;

// Preserve the readiness protocol. In opt-in mode the pipe is also a
// process-independent transport: after stopping the child, drain it through EOF.
fn read_app_stderr(
    stderr: impl Read,
    ready: std::sync::mpsc::Sender<String>,
    marker: Option<String>,
) -> Option<std::collections::BTreeSet<usize>> {
    let mut stderr = BufReader::new(stderr);
    let mut line = String::new();
    if marker.is_none() {
        loop {
            line.clear();
            let Ok(n) = stderr.read_line(&mut line) else { break };
            if n == 0 || line.starts_with("The site is running at ") { break; }
        }
        let _ = ready.send(line);
        let _ = std::io::copy(&mut stderr, &mut std::io::sink());
        return None;
    }

    let prefix = format!("{}coverage", marker.unwrap());
    let mut ready = Some(ready);
    let mut hits = std::collections::BTreeSet::new();
    loop {
        line.clear();
        let n = stderr.read_line(&mut line).ok()?;
        if n == 0 { break }
        if line.starts_with("The site is running at ") {
            if let Some(send) = ready.take() { let _ = send.send(line.clone()); }
        } else if let Some(id) = line.strip_prefix(&prefix) {
            let id = id.strip_suffix('\n')?.parse().ok()?;
            if !hits.insert(id) { return None }
        }
    }
    if let Some(send) = ready.take() { let _ = send.send(String::new()); }
    Some(hits)
}

fn controlled_app_stop(status: &std::io::Result<std::process::ExitStatus>) -> bool {
    #[cfg(target_os = "linux")]
    {
        use std::os::unix::process::ExitStatusExt;
        status.as_ref().is_ok_and(|status| status.signal() == Some(9))
    }
    #[cfg(not(target_os = "linux"))]
    {
        let _ = status;
        false
    }
}

pub fn run_tests(source: &str, file: &str, args: &[String]) -> Result<bool, EngError> {
    let preview = match args {
        [flag] if flag == "--source-coverage-preview" =>
            Some((llvm::CoveragePreview::Source, "Source", "points", "plain-source-coverage-preview")),
        [flag] if flag == "--statement-coverage-preview" =>
            Some((llvm::CoveragePreview::Statement, "Statement", "statements", "plain-statement-coverage-preview")),
        [flag] if flag == "--return-coverage-preview" =>
            Some((llvm::CoveragePreview::Return, "Return", "returns", "plain-return-coverage-preview")),
        _ => None,
    };
    if let Some((preview, title, label, format)) = preview {
        let (code, cases) = split_tests(split_sentences(source, file)?)?;
        if cases.is_empty() || code.iter().any(|s| is_screen_header(&s.text)) {
            return Err(EngError::new(format!("{title} coverage requires screenless tests."), 0, file));
        }
        let mut capture = None;
        let passed = crate::core::return_sites::scoped(|| {
            unit::run_statement_preview(source, file, &cases, &vec![], None, None, Some(&mut capture), preview)
        })?;
        let complete = capture.is_some();
        let mut points = Vec::new();
        if let Some(rows) = capture {
            println!("{title} coverage preview: {}/{} authored {label}.", rows.values().filter(|&&hit| hit).count(), rows.len());
            for ((file, (l1,c1), (l2,c2), arm), hit) in rows {
                if !hit { println!("  not covered: {file}:{l1}:{c1} ({})", arm.label()); }
                let point = if arm.is_branch() {
                    serde_json::json!({"file": file, "span": [l1,c1,l2,c2],
                        "kind": "branch", "arm": arm.label(), "hit": hit})
                } else {
                    serde_json::json!({"file": file, "span": [l1,c1,l2,c2],
                        "kind": "statement", "statement": arm.label(), "hit": hit})
                };
                points.push(point);
            }
        } else {
            println!("{title} coverage preview incomplete: a test worker did not finish.");
        }
        eprintln!("{}", serde_json::json!({"version":2,"format":format,"complete":complete,"points":points}));
        return Ok(passed && complete);
    }
    if args == ["--app-coverage"] {
        if !cfg!(target_os = "linux") || std::env::var_os("PLAIN_UNIT_COVERAGE").is_some_and(|p| !p.is_empty()) {
            return Err(EngError::new("App coverage requires Linux with PLAIN_UNIT_COVERAGE unset.", 0, file));
        }
        let mut trace = Vec::new();
        let passed = run_tests_with_trace(source, file, &[], Some(&mut trace))?;
        let complete = trace.iter().all(|(_, rows)| rows.is_some());
        let cases: Vec<_> = trace.into_iter().map(|(name, points)| {
            let points = points.map(|rows| rows.into_iter().map(|((file, (l1, c1), (l2, c2), arm), hit)| {
                serde_json::json!({"file": file, "span": [l1, c1, l2, c2],
                                  "arm": arm.label(), "hit": hit})
            }).collect::<Vec<_>>());
            serde_json::json!({"name": name, "points": points})
        }).collect();
        eprintln!("{}", serde_json::json!({"format":"plain-app-branches-preview","complete":complete,"cases":cases}));
        return Ok(passed && complete);
    }
    run_tests_with_trace(source, file, args, None)
}

// Keep the whole-source allowlist in lockstep with plainc.app_tests.literal_pair.
fn literal_source(source: &str) -> bool {
    source.replace("\r\n", "\n").replace('\r', "\n").split('\n').all(|line| {
        let line = line.trim_matches([' ', '\t']);
        if line.is_empty() || line == "that's all." { return true; }
        let Some((prefix, rest)) = line.split_once('"') else { return false };
        let Some((value, suffix)) = rest.split_once('"') else { return false };
        !value.is_empty()
            && value.bytes().all(|b| b.is_ascii_alphanumeric() || b" _-".contains(&b))
            && matches!((prefix, suffix),
                ("on the ", " screen") | ("show a heading ", ".") | ("test ", "")
                | ("open the ", " screen.") | ("expect the screen to show ", ".")
                | ("show a button ", ".") | ("when someone taps ", "")
                | ("go to the ", " screen.") | ("tap ", ".")
                | ("show a popup ", ".") | ("expect the popup ", "."))
    })
}

fn requested_literal_workers(value: &str) -> usize {
    match value {
        "2" => 2,
        "4" => 4,
        _ => 1,
    }
}

#[cfg(test)]
type LiteralObserver = std::sync::Arc<dyn Fn(usize, u16, &std::path::Path) -> Result<(), String> + Send + Sync>;

#[cfg(test)]
thread_local! {
    static LITERAL_TEST: std::cell::RefCell<Option<(usize, LiteralObserver)>> = const { std::cell::RefCell::new(None) };
}

fn run_tests_with_trace(source: &str, file: &str, args: &[String], mut trace: Option<&mut AppTrace>) -> Result<bool, EngError> {
    if trace.is_some() && (!cfg!(target_os = "linux") || args.iter().any(|arg| matches!(arg.as_str(), "--property" | "--update-snapshot" | "--mock"))) {
        return Err(EngError::new("Internal app tracing needs Linux and does not support property runs, snapshot updates, or mocks.", 0, file));
    }
    if args.first().map(String::as_str) == Some("--property") {
        return properties::run(source, file, &args[1..]);
    }
    let (flags, mock_cases) = if args.first().map(String::as_str) == Some("--mock") {
        if std::env::var_os("PLAIN_UNIT_COVERAGE").is_some_and(|path| !path.is_empty()) {
            return Err(EngError::new("Unset PLAIN_UNIT_COVERAGE before using --mock.", 0, file));
        }
        (&[][..], mocks::parse(&args[1..], file)?)
    } else {
        (args, mocks::Mocks::new())
    };
    let args = flags;
    let (flags, update) = if args.len() >= 2 && args[args.len() - 2] == "--update-snapshot" {
        (&args[..args.len() - 2], args.last().map(String::as_str))
    } else {
        (args, None)
    };
    let files = fixtures::parse(flags, file)?;
    let (code, cases) = split_tests(split_sentences(source, file)?)?;
    if !mock_cases.is_empty() {
        if code.iter().any(|s| is_screen_header(&s.text)) {
            return Err(EngError::new("Mocks require screenless tests.", 0, file));
        }
        mocks::validate(&mock_cases, &cases, file)?;
    }
    let names: Vec<_> = cases.iter().flat_map(|c| &c.steps).filter_map(|s| match &s.action {
        Action::Snapshot(name, _) | Action::JsonSnapshot(name, _) => Some(name.as_str()),
        _ => None,
    }).collect();
    let mut snapshots = snapshots::Snapshots::new(file, update, &names)
        .map_err(|e| EngError::new(e, 0, file))?;
    if trace.is_some() && (cases.is_empty() || !code.iter().any(|s| is_screen_header(&s.text))) {
        return Err(EngError::new("App coverage requires screens and tests.", 0, file));
    }
    if cases.is_empty() {
        println!("No tests found.");
        return Ok(true);
    }
    if !code.iter().any(|s| is_screen_header(&s.text)) {
        if !names.is_empty() {
            return Err(EngError::new("Screen snapshots require an app with screens.", 0, file));
        }
        return unit::run(source, file, &cases, &files, None, Some(&mock_cases));
    }
    for step in cases.iter().flat_map(|case| &case.steps) {
        if matches!(step.action, Action::Raise(_, _)) {
            return Err(EngError::new("Expected errors require a test without screens.", step.line, file));
        }
    }
    let requested = requested_literal_workers(&std::env::var("PLAIN_LITERAL_SCREEN_WORKERS").unwrap_or_default());
    #[cfg(test)]
    let (requested, observer) = LITERAL_TEST.with_borrow(|test| {
        test.as_ref().map_or((requested, None), |(width, observer)| (*width, Some(observer.clone())))
    });
    let parallel = trace.is_none() && requested > 1 && cases.len() >= 2
            && files.is_empty() && update.is_none()
            && cases.iter().flat_map(|c| &c.steps).all(|s| matches!(s.action, Action::Open(_) | Action::Screen(_) | Action::Tap(_, None) | Action::Popup(_)))
            && literal_source(source);
    let width = if parallel { requested } else { 1 };
    let authored_through = trace.as_ref().map(|_| source.lines().count() as u32);
    let (source, locations) = executable_source(source, &cases);
    let mut program = if let Some(last_line) = authored_through {
        crate::compile_with_authored_ifs(&source, file, crate::syntax::LEXICON_JSON, false, Some(last_line))
    } else {
        compile_source(&source, file)
    }.map_err(|mut e| {
        if e.file == file { e.line = *locations.get(&e.line).unwrap_or(&e.line); }
        for issue in &mut e.more {
            if issue.file == file { issue.line = *locations.get(&issue.line).unwrap_or(&issue.line); }
        }
        e
    })?;
    program.prog.retain(|s| !matches!(&s.k, St::Eval(e) if matches!(&e.k, Ex::Builtin(n, _) if n == "https")));
    let dir = llvm::temp_dir("tests");
    let binary = dir.join("test-app");
    let result = (|| {
        let marker = trace.as_ref().map(|_| {
            let mut name = String::from("plainapptrace");
            let lower = source.to_lowercase();
            while lower.contains(&name) { name.push('z'); }
            name
        });
        let points = if let Some(marker) = &marker {
            llvm::build_coverage(&program.prog, &program.types, &program.file, &binary, marker)?
        } else {
            llvm::build(&program.prog, &program.types, &program.file, &binary)?;
            Vec::new()
        };
        let root = marker.as_ref().and_then(|_| std::fs::canonicalize(file).ok())
            .and_then(|file| file.parent().map(std::path::Path::to_path_buf));
        let mut failed = 0;
        let execute = |i: usize, case: &Case, state: &mut snapshots::Snapshots<'_>, trace: Option<&mut AppTrace>| -> Result<_, EngError> {
            let working = dir.join(i.to_string());
            let io_error = |e: std::io::Error| EngError::new(e.to_string(), case.line, file);
            std::fs::create_dir(&working).map_err(io_error)?;
            fixtures::seed(&working, &files, case.line, file)?;
            let mut child = match Command::new(&binary).current_dir(&working).stdout(Stdio::null()).stderr(Stdio::piped())
                .env("PORT", "0").env("PLAIN_WEB_EXIT_AFTER", "1000000").env("PLAIN_LOG_LEVEL", "off").spawn() {
                    Ok(child) => child,
                    Err(err) if parallel => return Ok(Err(format!("line {}: {err}", case.line))),
                    Err(err) => return Err(io_error(err)),
                };
            let stderr = child.stderr.take().unwrap();
            let (send, ready) = std::sync::mpsc::channel();
            let trace_marker = marker.clone();
            let reader = std::thread::Builder::new()
                .spawn(move || read_app_stderr(stderr, send, trace_marker))
                .map_err(|err| {
                    let _ = child.kill();
                    let _ = child.wait();
                    io_error(err)
                })?;
            let startup = ready.recv_timeout(Duration::from_secs(15)).unwrap_or_default();
            let outcome = if let Some(port) = startup.trim().strip_prefix("The site is running at http://localhost:")
                .and_then(|s| s.parse().ok())
            {
                let mut visitor = Visitor { port, cookie: String::new(), token: String::new(), path: String::new(), page: String::new() };
                visitor.open("/", None).map_err(|e| format!("line {}: {e}", case.line))
                    .and_then(|_| {
                        #[cfg(test)]
                        if let Some(observe) = &observer { observe(i, port, &working)?; }
                        perform(&mut visitor, case, i, state)
                    })
            } else {
                Err(format!("line {}: I couldn't start the test app over HTTP.", case.line))
            };
            let stopped_live = trace.is_some() && matches!(child.try_wait(), Ok(None));
            let stopped = child.kill().is_ok();
            let status = child.wait();
            let hits = reader.join().ok().flatten();
            if let Some(cases) = trace {
                let recorded = hits.filter(|hits| outcome.is_ok() && stopped_live && stopped
                    && controlled_app_stop(&status) && hits.iter().all(|&id| id < points.len()));
                let covered = recorded.map(|hits| {
                    let mut rows = AppTracePoints::new();
                    for (i, (path, start, end, arm)) in points.iter().enumerate() {
                        let Ok(physical) = std::fs::canonicalize(path) else { continue };
                        let Some(relative) = root.as_ref().and_then(|root| physical.strip_prefix(root).ok()) else { continue };
                        *rows.entry((relative.to_string_lossy().into_owned(), *start, *end, *arm)).or_default() |= hits.contains(&i);
                    }
                    rows
                });
                cases.push((case.name.clone(), covered));
            }
            Ok(outcome)
        };
        let mut report = |case: &Case, outcome: Result<(), String>| {
            if let Err(problem) = outcome {
                failed += 1;
                println!("FAIL {}\n  {problem}", case.name);
            } else {
                println!("PASS {}", case.name);
            }
        };
        for (batch, chunk) in cases.chunks(width).enumerate() {
            let i = batch * width;
            if chunk.len() == 1 {
                report(&chunk[0], execute(i, &chunk[0], &mut snapshots, trace.as_deref_mut())?);
                continue;
            }
            let group = if width == 2 { "paired" } else { "parallel literal-screen" };
            let outcomes = std::thread::scope(|scope| -> Result<Vec<_>, EngError> {
                let mut workers = Vec::with_capacity(chunk.len());
                let mut submit_failure = None;
                for (offset, case) in chunk.iter().enumerate() {
                    let run = &execute;
                    match std::thread::Builder::new().spawn_scoped(scope, move || {
                        let mut empty = snapshots::Snapshots::new(file, None, &[])
                            .map_err(|e| EngError::new(e, case.line, file))?;
                        run(i + offset, case, &mut empty, None)
                    }) {
                        Ok(worker) => workers.push((case, worker)),
                        Err(err) => {
                            submit_failure = Some(EngError::new(
                                format!("Could not submit a {group} app test: {err}"), case.line, file));
                            break;
                        }
                    }
                }
                // Always join already-started children; never replay an attempted batch.
                let outcomes: Vec<_> = workers.into_iter().map(|(case, worker)| {
                    worker.join().map_err(|_| EngError::new(
                        format!("The {group} app test worker panicked."), case.line, file))
                }).collect();
                if let Some(error) = submit_failure { return Err(error); }
                outcomes.into_iter().map(|outcome| outcome?).collect()
            })?;
            for (case, outcome) in chunk.iter().zip(outcomes) {
                report(case, outcome);
            }
        }
        if failed == 0 {
            snapshots.save().map_err(|e| EngError::new(e, 0, file))?;
        }
        println!("{} tests, {} passed, {failed} failed.", cases.len(), cases.len() - failed);
        Ok(failed == 0)
    })();
    let _ = std::fs::remove_dir_all(dir);
    result
}

#[cfg(all(test, target_os = "linux"))]
mod durable_app_trace_tests {
    use super::*;

    // Same scenario and source coordinates as the Python durable-trace seam.
    const APP: &str = "to find score of a number\n  if the number is greater than 0, give back \"marked\".\n  give back \"not marked\".\nthat's all.\non the \"Home\" screen\n  say \"Home\".\n  show a button \"Mark\".\nthat's all.\nwhen someone taps \"Mark\", show a popup (score of 1).\ntest \"Never tapped\": expect the screen to show \"Home\".\ntest \"Tapped\":\n  tap \"Mark\" and expect the popup \"marked\".\n  tap \"Mark\" and expect the popup \"marked\".\nthat's all.\n";

    fn scenario(source: &str) -> (bool, AppTrace) {
        let dir = llvm::temp_dir("durable-app-trace");
        let file = dir.join("app.eng");
        std::fs::write(&file, source).unwrap();
        let mut trace = Vec::new();
        let result = run_tests_with_trace(source, file.to_str().unwrap(), &[], Some(&mut trace));
        std::fs::remove_dir_all(dir).unwrap();
        (result.unwrap(), trace)
    }

    fn has_clang() -> bool {
        Command::new("clang").arg("--version").output().is_ok_and(|process| process.status.success())
    }

    #[test]
    fn native_first_hit_survives_controlled_teardown() {
        if !has_clang() { return }
        let point = |arm| ("app.eng".to_string(), (2, 3), (2, 34), arm);
        let (passed, trace) = scenario(APP);
        assert!(passed);
        assert_eq!(trace, [
            ("Never tapped".to_string(), Some(BTreeMap::from([(point(llvm::TraceArm::Else), false), (point(llvm::TraceArm::Then), false)]))),
            ("Tapped".to_string(), Some(BTreeMap::from([(point(llvm::TraceArm::Else), false), (point(llvm::TraceArm::Then), true)]))),
        ]);
    }

    #[test]
    fn native_early_exit_does_not_publish_complete_points() {
        if !has_clang() { return }
        let (passed, trace) = scenario(&format!("fail with \"early\".\n{APP}"));
        assert!(!passed);
        assert_eq!(trace, [("Never tapped".to_string(), None), ("Tapped".to_string(), None)]);
    }

    /// Cross-backend harness bridge, deliberately absent from the public CLI.
    #[test]
    #[ignore = "driven by the Python parity harness with a local fixture path"]
    fn write_fixture_trace() {
        let source_file = std::env::var("PLAIN_APP_TRACE_FIXTURE").unwrap();
        let output = std::env::var_os("PLAIN_APP_TRACE_OUTPUT").unwrap();
        let source = std::fs::read_to_string(&source_file).unwrap();
        let mut trace = Vec::new();
        let passed = run_tests_with_trace(&source, &source_file, &[], Some(&mut trace)).unwrap();
        let cases: Vec<_> = trace.into_iter().map(|(name, points)| {
            let points = points.map(|rows| rows.into_iter().map(|((file, (l1, c1), (l2, c2), arm), hit)| {
                serde_json::json!({"file": file, "span": [l1, c1, l2, c2],
                                  "arm": arm.label(), "hit": hit})
            }).collect::<Vec<_>>());
            serde_json::json!({"name": name, "points": points})
        }).collect();
        std::fs::write(output, serde_json::to_vec(&serde_json::json!({"passed": passed, "cases": cases})).unwrap())
            .unwrap();
    }

}

#[cfg(test)]
mod literal_worker_tests {
    use super::literal_source;

    #[test]
    fn literal_gate_checks_authored_tail() {
        let source = "on the \"Home\" screen\n  show a heading \"Fresh\".\nthat's all.\n";
        assert!(literal_source(source));
        assert!(literal_source(&source.replace('\n', "\r\n")));
        for tail in [
            "# an ignored comment",
            "use \"other.eng\".",
            "  show a heading \"{secret}\".",
            "  show a heading \"Fresh\". say \"side effect\".",
            "when someone opens \"/api\"",
            "set db to \"/tmp/shared.db\".",
            "expect the screen to match snapshot \"fresh\".",
        ] {
            assert!(!literal_source(&format!("{source}{tail}\n")), "{tail}");
        }
    }

    #[test]
    fn literal_worker_setting_only_accepts_exact_two_and_four() {
        use super::requested_literal_workers;
        for (setting, width) in [("", 1), ("1", 1), ("2", 2), ("3", 1), ("4", 4),
                                  ("04", 1), ("4 ", 1), (" 4", 1), ("8", 1)] {
            assert_eq!(requested_literal_workers(setting), width, "{setting:?}");
        }
    }

    #[test]
    fn literal_gate_rejects_effects_before_and_after_allowed_action() {
        let allowed = "  go to the \"Other\" screen.";
        let action = format!("when someone taps \"Next\"\n{allowed}\nthat's all.\n");
        assert!(literal_source(&action));
        for line in [
            "say the contents of the file \"state.txt\".",
            "write \"changed\" to the file \"state.txt\".",
            "write \"changed\" to the file \"/tmp/state.txt\".",
            "write \"changed\" to the file \"../state.txt\".",
            "write \"changed\" to the file \"alias.txt\".",
            "do the work.",
            "set rows to database rows.",
            "if yes",
            "otherwise",
        ] {
            for branch in [format!("  {line}\n{allowed}"), format!("{allowed}\n  {line}")] {
                assert!(!literal_source(&action.replace(allowed, &branch)), "{line}");
            }
        }
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn literal_four_has_real_simultaneous_loopback_and_separate_workdirs() {
        use super::*;
        use std::collections::BTreeSet;
        use std::sync::{Arc, Condvar, Mutex};
        use std::sync::atomic::{AtomicBool, Ordering};
        if !Command::new("clang").arg("--version").output().is_ok_and(|p| p.status.success()) { return; }
        let source = concat!(include_str!("../../tests/fixtures/nav-pair.eng"), r#"
test "Third"
  tap "Next".
  expect the screen to show "Destination".
that's all.
test "Fourth"
  tap "Next".
  expect the screen to show "Missing".
that's all.
test "Tail"
  tap "Next".
  expect the screen to show "Destination".
that's all.
"#);
        assert!(literal_source(source));
        for width in [1, 4] {
            let observations = Arc::new((Mutex::new(Vec::new()), Condvar::new(), AtomicBool::new(false)));
            let capture = observations.clone();
            LITERAL_TEST.with_borrow_mut(|test| {
                *test = Some((width, Arc::new(move |i, port, cwd| {
                    let (slots, ready, missed) = &*capture;
                    let mut slots = slots.lock().unwrap();
                    slots.push((i, port, cwd.to_owned()));
                    ready.notify_all();
                    if width == 4 && i < 4 {
                        let (_slots, wait) = ready.wait_timeout_while(slots, Duration::from_secs(12),
                            |slots| slots.len() < 4).unwrap();
                        if wait.timed_out() {
                            missed.store(true, Ordering::Relaxed);
                            return Err("Four real loopback workers did not overlap.".into());
                        }
                    }
                    Ok(())
                })));
            });
            let run = run_tests(source, "nav.eng", &[]);
            LITERAL_TEST.with_borrow_mut(|test| *test = None);
            assert!(!run.unwrap());
            assert!(!observations.2.load(Ordering::Relaxed));
            let observed = observations.0.lock().unwrap();
            assert_eq!(observed.len(), 5);
            assert_eq!(observed.iter().map(|(_, _, path)| path).collect::<BTreeSet<_>>().len(), 5);
            assert!(observed.iter().all(|(_, _, path)| !path.exists()));
            if width == 4 {
                assert_eq!(observed[..4].iter().map(|(_, port, _)| *port).collect::<BTreeSet<_>>().len(), 4);
                assert_eq!(observed[4].0, 4);
            } else {
                assert!(observed.iter().enumerate().all(|(n, (i, _, _))| n == *i));
            }
        }
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn literal_popup_four_has_real_simultaneous_loopback() {
        use super::*;
        use std::collections::BTreeSet;
        use std::sync::{Arc, Condvar, Mutex};
        use std::sync::atomic::{AtomicBool, Ordering};
        if !Command::new("clang").arg("--version").output().is_ok_and(|p| p.status.success()) { return; }
        let source = include_str!("../../tests/fixtures/popup-pair.eng");
        assert!(literal_source(source));
        for width in [1, 4] {
            let observations = Arc::new((Mutex::new(Vec::new()), Condvar::new(), AtomicBool::new(false)));
            let capture = observations.clone();
            LITERAL_TEST.with_borrow_mut(|test| {
                *test = Some((width, Arc::new(move |i, port, cwd| {
                    let (slots, ready, missed) = &*capture;
                    let mut slots = slots.lock().unwrap();
                    slots.push((i, port, cwd.to_owned()));
                    ready.notify_all();
                    if width == 4 && i < 4 {
                        let (_slots, wait) = ready.wait_timeout_while(slots, Duration::from_secs(12),
                            |slots| slots.len() < 4).unwrap();
                        if wait.timed_out() {
                            missed.store(true, Ordering::Relaxed);
                            return Err("Four real loopback workers did not overlap.".into());
                        }
                    }
                    Ok(())
                })));
            });
            let run = run_tests(source, "nav.eng", &[]);
            LITERAL_TEST.with_borrow_mut(|test| *test = None);
            assert!(!run.unwrap());
            assert!(!observations.2.load(Ordering::Relaxed));
            let observed = observations.0.lock().unwrap();
            assert_eq!(observed.len(), 4);
            assert_eq!(observed.iter().map(|(_, _, path)| path).collect::<BTreeSet<_>>().len(), 4);
            assert!(observed.iter().all(|(_, _, path)| !path.exists()));
            if width == 4 {
                assert_eq!(observed[..4].iter().map(|(_, port, _)| *port).collect::<BTreeSet<_>>().len(), 4);
            } else {
                assert!(observed.iter().enumerate().all(|(n, (i, _, _))| n == *i));
            }
        }
    }

}
