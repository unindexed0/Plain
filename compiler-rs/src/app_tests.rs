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

pub fn run_tests(source: &str, file: &str, args: &[String]) -> Result<bool, EngError> {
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
    let (source, locations) = executable_source(source, &cases);
    let mut program = compile_source(&source, file).map_err(|mut e| {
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
        llvm::build(&program.prog, &program.types, &program.file, &binary)?;
        let mut failed = 0;
        for (i, case) in cases.iter().enumerate() {
            let working = dir.join(i.to_string());
            let io_error = |e: std::io::Error| EngError::new(e.to_string(), case.line, file);
            std::fs::create_dir(&working).map_err(io_error)?;
            fixtures::seed(&working, &files, case.line, file)?;
            let mut child = Command::new(&binary).current_dir(&working).stdout(Stdio::null()).stderr(Stdio::piped())
                .env("PORT", "0").env("PLAIN_WEB_EXIT_AFTER", "1000000").env("PLAIN_LOG_LEVEL", "off").spawn().map_err(io_error)?;
            let stderr = child.stderr.take().unwrap();
            let (send, ready) = std::sync::mpsc::channel();
            let reader = std::thread::spawn(move || {
                let mut stderr = BufReader::new(stderr);
                let mut line = String::new();
                loop {
                    line.clear();
                    let Ok(n) = stderr.read_line(&mut line) else { break };
                    if n == 0 || line.starts_with("The site is running at ") { break; }
                }
                let _ = send.send(line);
                let _ = std::io::copy(&mut stderr, &mut std::io::sink());
            });
            let startup = ready.recv_timeout(Duration::from_secs(15)).unwrap_or_default();
            let outcome = if let Some(port) = startup.trim().strip_prefix("The site is running at http://localhost:")
                .and_then(|s| s.parse().ok())
            {
                let mut visitor = Visitor { port, cookie: String::new(), token: String::new(), path: String::new(), page: String::new() };
                visitor.open("/", None).map_err(|e| format!("line {}: {e}", case.line))
                    .and_then(|_| perform(&mut visitor, case, i, &mut snapshots))
            } else {
                Err(format!("line {}: I couldn't start the test app over HTTP.", case.line))
            };
            let _ = child.kill();
            let _ = child.wait();
            let _ = reader.join();
            if let Err(problem) = outcome {
                failed += 1;
                println!("FAIL {}\n  {problem}", case.name);
            } else {
                println!("PASS {}", case.name);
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
