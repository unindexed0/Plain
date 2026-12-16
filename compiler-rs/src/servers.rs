//! plain mcp and plain lsp: the servers for AI agents and for editors (plainc/mcp.py and plainc/lsp.py do the same).
//!
//! plain mcp is a Model Context Protocol server (stdio, one JSON message per line) with the tools plain_check,
//! plain_explain, plain_run and plain_guide. plain lsp is a Language Server (stdio, Content-Length framing): it
//! checks the program on every change, shows every problem at its line, shows on hover how a sentence was read and
//! completes names and phrases.

use std::io::{BufRead, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

use serde_json::{json, Value};

use crate::syntax::EngError;
use crate::{compile_source, explain, llvm, pyfmt, syntax, Program};

/// The guide for AI agents, built into plain so that it needs no other file.
const GUIDE: &str = include_str!("../../AGENTS.md");
const VERSION: &str = "2026.1";

// ───────────── plain mcp ─────────────

fn tools() -> Value {
    let source = json!({"type": "string", "description": "The Plain program (English sentences)."});
    let path = json!({"type": "string", "description": "Or: the path of a .eng file on disk (its folder is used for files and \"use\")."});
    json!([
        {"name": "plain_check",
         "description": "Check a Plain program without running it. Gives the first problem (file, line, message; ambiguous sentences list every reading) or, when there is none, each sentence as the compiler read it, with brackets showing what goes with what. Use it after every change.",
         "inputSchema": {"type": "object", "properties": {"source": source, "path": path}}},
        {"name": "plain_explain",
         "description": "Show how the compiler read each sentence of a Plain program, line by line, with brackets.",
         "inputSchema": {"type": "object", "properties": {"source": source, "path": path}}},
        {"name": "plain_run",
         "description": "Run a Plain program and give back what it printed, its errors and its exit code.",
         "inputSchema": {"type": "object", "properties": {
             "source": source, "path": path,
             "input": {"type": "string", "description": "Text the program reads with \"ask\"."},
             "arguments": {"type": "array", "items": {"type": "string"}, "description": "The program's arguments."},
             "seconds": {"type": "number", "description": "Time limit, 10 by default."}}}},
        {"name": "plain_guide",
         "description": "How to write Plain: the rules, the sentences and the common mistakes (AGENTS.md).",
         "inputSchema": {"type": "object", "properties": {}}}
    ])
}

/// The program of a tool call: (its text, its path, its folder). A program given as text is written to a
/// temporary folder, which is removed after the call.
struct Given {
    src: String,
    path: String,
    folder: PathBuf,
    temporary: bool,
}

impl Drop for Given {
    fn drop(&mut self) {
        if self.temporary {
            let _ = std::fs::remove_dir_all(&self.folder);
        }
    }
}

fn given(args: &Value) -> Result<Given, String> {
    if let Some(p) = args["path"].as_str().filter(|p| !p.is_empty()) {
        let path = crate::parser::abspath(p);
        let src = std::fs::read_to_string(&path).map_err(|_| format!("I can't find the file {}.", path))?;
        let folder = Path::new(&path).parent().map(|d| d.to_path_buf()).unwrap_or_else(|| PathBuf::from("."));
        return Ok(Given { src, path, folder, temporary: false });
    }
    let Some(src) = args["source"].as_str() else {
        return Err("Give the program as \"source\" (its text) or \"path\" (a .eng file).".into());
    };
    let folder = llvm::temp_dir("mcp");
    let path = folder.join("program.eng").to_string_lossy().to_string();
    std::fs::write(&path, src).map_err(|e| e.to_string())?;
    Ok(Given { src: src.to_string(), path, folder, temporary: true })
}

/// The program compiled in its own folder (for "use" and files), or the problem as a tool answers it.
fn compiled(g: &Given) -> Result<Program, (String, bool)> {
    compile_source_in(g).map_err(|e| {
        let file = if e.file.is_empty() { pyfmt::basename(&g.path) } else { pyfmt::basename(&e.file) };
        let at = if e.line > 0 { format!("{}, line {}", file, e.line) } else { file };
        (format!("Problem in {}:\n{}", at, e.message), true)
    })
}

/// Seconds as a person writes them: 10, 2.5.
fn seconds_text(s: f64) -> String {
    if s.fract() == 0.0 && s.abs() < 1e15 {
        format!("{}", s as i64)
    } else {
        format!("{}", s)
    }
}

fn run_tool(g: &Given, args: &Value) -> (String, bool) {
    let seconds = args["seconds"].as_f64().filter(|s| *s > 0.0).unwrap_or(10.0);
    let program = match compile_source_in(g) {
        Ok(p) => p,
        Err(e) => {
            let report = e.report(&pyfmt::basename(&g.path));
            return (format!("exit code: 1\n--- output ---\n--- errors ---\n{}\n", report), true);
        }
    };
    let dir = llvm::temp_dir("mcp-run");
    let exe = dir.join("program");
    if let Err(e) = llvm::build(&program.prog, &program.types, &program.file, &exe) {
        let _ = std::fs::remove_dir_all(&dir);
        return (format!("exit code: 1\n--- output ---\n--- errors ---\n{}\n", e.report(&pyfmt::basename(&g.path))), true);
    }
    let arguments: Vec<String> =
        args["arguments"].as_array().map(|a| a.iter().filter_map(|x| x.as_str().map(String::from)).collect()).unwrap_or_default();
    let input = args["input"].as_str().unwrap_or("").to_string();
    let got = run_with_limit(&exe, &arguments, &input, &g.folder, seconds);
    let _ = std::fs::remove_dir_all(&dir);
    match got {
        None => (format!("The program was stopped after {} seconds.", seconds_text(seconds)), true),
        Some((code, out, err)) => {
            let mut text = format!("exit code: {}\n--- output ---\n{}", code, out);
            if !err.is_empty() {
                text += &format!("--- errors ---\n{}", err);
            }
            (text, code != 0)
        }
    }
}

fn compile_source_in(g: &Given) -> Result<Program, EngError> {
    let here = std::env::current_dir().ok();
    let _ = std::env::set_current_dir(&g.folder);
    let got = compile_source(&g.src, &g.path);
    if let Some(h) = here {
        let _ = std::env::set_current_dir(h);
    }
    got
}

/// Run a program with its input and a time limit: Some((exit code, output, errors)), or None if it was stopped.
fn run_with_limit(exe: &Path, args: &[String], input: &str, folder: &Path, seconds: f64) -> Option<(i32, String, String)> {
    let mut child = Command::new(exe)
        .args(args)
        .current_dir(folder)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .ok()?;
    let mut stdin = child.stdin.take()?;
    let input = input.to_string();
    std::thread::spawn(move || {
        let _ = stdin.write_all(input.as_bytes());
    });
    let reader = |mut r: Box<dyn Read + Send>| {
        std::thread::spawn(move || {
            let mut b = Vec::new();
            let _ = r.read_to_end(&mut b);
            String::from_utf8_lossy(&b).to_string()
        })
    };
    let out = reader(Box::new(child.stdout.take()?));
    let err = reader(Box::new(child.stderr.take()?));
    let end = Instant::now() + Duration::from_secs_f64(seconds);
    loop {
        match child.try_wait() {
            Ok(Some(status)) => {
                let code = status.code().unwrap_or(1);
                return Some((code, out.join().unwrap_or_default(), err.join().unwrap_or_default()));
            }
            Ok(None) if Instant::now() < end => std::thread::sleep(Duration::from_millis(10)),
            _ => {
                let _ = child.kill();
                let _ = child.wait();
                return None;
            }
        }
    }
}

fn call_tool(name: &str, args: &Value) -> (String, bool) {
    if name == "plain_guide" {
        return (GUIDE.to_string(), false);
    }
    if !["plain_check", "plain_explain", "plain_run"].contains(&name) {
        return (format!("There is no tool called {}.", name), true);
    }
    let g = match given(args) {
        Ok(g) => g,
        Err(e) => return (e, true),
    };
    if name == "plain_run" {
        return run_tool(&g, args);
    }
    match compiled(&g) {
        Err(problem) => problem,
        Ok(p) => {
            let read = explain::explain(&p.prog, &p.types, &p.file);
            if name == "plain_check" {
                (format!("No problems found. This is how each sentence was read:\n{}\n", read), false)
            } else {
                (format!("{}\n", read), false)
            }
        }
    }
}

fn mcp_answer(msg: &Value) -> Option<Value> {
    let id = msg.get("id").filter(|i| !i.is_null())?.clone();
    let method = msg["method"].as_str().unwrap_or("");
    let result = match method {
        "initialize" => {
            let version = msg["params"]["protocolVersion"].as_str().unwrap_or("2025-06-18");
            json!({"protocolVersion": version, "capabilities": {"tools": {}},
                   "serverInfo": {"name": "plain", "version": VERSION},
                   "instructions": "Plain is a programming language written as plain English sentences. Call plain_guide once to learn it, then plain_check after every change."})
        }
        "ping" => json!({}),
        "tools/list" => json!({"tools": tools()}),
        "tools/call" => {
            let params = &msg["params"];
            let args = if params["arguments"].is_object() { params["arguments"].clone() } else { json!({}) };
            let (text, bad) = call_tool(params["name"].as_str().unwrap_or(""), &args);
            json!({"content": [{"type": "text", "text": text}], "isError": bad})
        }
        _ => return Some(json!({"jsonrpc": "2.0", "id": id, "error": {"code": -32601, "message": format!("Unknown method {}", method)}})),
    };
    Some(json!({"jsonrpc": "2.0", "id": id, "result": result}))
}

pub fn mcp() {
    let stdin = std::io::stdin();
    let mut out = std::io::stdout();
    for line in stdin.lock().lines() {
        let Ok(line) = line else { return };
        if line.trim().is_empty() {
            continue;
        }
        let reply = match serde_json::from_str::<Value>(&line) {
            Ok(msg) => mcp_answer(&msg),
            Err(_) => Some(json!({"jsonrpc": "2.0", "id": null, "error": {"code": -32700, "message": "Parse error"}})),
        };
        if let Some(r) = reply {
            let _ = writeln!(out, "{}", r);
            let _ = out.flush();
        }
    }
}

// ───────────── plain lsp ─────────────

const FUNCTION: u32 = 3;
const VARIABLE: u32 = 6;
const CLASS: u32 = 7;
const KEYWORD: u32 = 14;

fn read_message(inp: &mut impl BufRead) -> Option<Value> {
    let mut length = None;
    loop {
        let mut line = String::new();
        if inp.read_line(&mut line).ok()? == 0 {
            return None;
        }
        let line = line.trim();
        if line.is_empty() {
            break;
        }
        if let Some((name, value)) = line.split_once(':') {
            if name.trim().eq_ignore_ascii_case("content-length") {
                length = value.trim().parse::<usize>().ok();
            }
        }
    }
    let mut body = vec![0u8; length?];
    inp.read_exact(&mut body).ok()?;
    serde_json::from_slice(&body).ok()
}

fn write_message(out: &mut impl Write, msg: &Value) {
    let body = msg.to_string();
    let _ = write!(out, "Content-Length: {}\r\n\r\n{}", body.len(), body);
    let _ = out.flush();
}

/// The path of a file:// address (with %xx undone), or the address itself.
pub(crate) fn path_of(uri: &str) -> String {
    let Some(rest) = uri.strip_prefix("file://") else { return uri.to_string() };
    let rest = rest.find('/').map(|i| &rest[i..]).unwrap_or(rest); // file://host/path
    let b = rest.as_bytes();
    let mut out = Vec::new();
    let mut i = 0;
    while i < b.len() {
        if b[i] == b'%' && i + 2 < b.len() {
            if let (Some(a), Some(b)) = ((b[i + 1] as char).to_digit(16), (b[i + 2] as char).to_digit(16)) {
                out.push(((a << 4) | b) as u8);
                i += 3;
                continue;
            }
        }
        out.push(b[i]);
        i += 1;
    }
    let path = String::from_utf8_lossy(&out);
    #[cfg(windows)]
    if out.len() > 2 && out[0] == b'/' && out[1].is_ascii_alphabetic() && out[2] == b':' {
        return path[1..].replace('/', "\\");
    }
    path.into_owned()
}

/// Every phrase of the language, once, sorted (lexicon.json).
fn phrases() -> Vec<String> {
    let lexicon: Value = serde_json::from_str(syntax::LEXICON_JSON).unwrap_or_default();
    let mut all: Vec<String> = lexicon["words"]
        .as_object()
        .map(|o| o.values().filter_map(|v| v.as_array()).flatten().filter_map(|p| p.as_str().map(String::from)).collect())
        .unwrap_or_default();
    all.sort();
    all.dedup();
    all
}

struct Editor {
    docs: indexmap::IndexMap<String, String>,
    phrases: Vec<String>,
    versions: std::collections::HashMap<String, i64>,
}

impl Editor {
    fn compile(&self, uri: &str) -> Result<Program, EngError> {
        compile_source(&self.docs[uri], &path_of(uri))
    }

    // Only edit an unambiguous sentence head that fixes the current document.
    fn quickfix(&self, uri: &str, selection: &Value) -> Option<Value> {
        let path = path_of(uri);
        let error = self.compile(uri).err()?;
        if !error.more.is_empty() || (!error.file.is_empty() && crate::parser::abspath(&error.file) != crate::parser::abspath(&path)) {
            return None;
        }
        let line = error.line.checked_sub(1)? as usize;
        let parts: Vec<_> = error.message.split('"').collect();
        let ["I don't know the word ", old, ". Did you mean ", new, "?"] = parts.as_slice() else { return None };
        let (old, new) = (*old, *new);
        if ![old, new].iter().all(|word| !word.is_empty() && word.bytes().all(|c| c.is_ascii_alphabetic())) {
            return None;
        }
        let mut lines: Vec<_> = self.docs[uri].split('\n').collect();
        let raw = *lines.get(line)?;
        let mut heads = syntax::split_sentences(raw, &path).ok()?.into_iter().filter(|s| s.text.split_whitespace().next() == Some(old));
        let head = heads.next()?.text;
        let i = raw.find(&head)?;
        if heads.next().is_some() || raw.rfind(&head)? != i {
            return None;
        }
        let start = raw[..i].encode_utf16().count();
        let end = start + old.len();
        let position = |key: &str, l: usize, c: usize| {
            (selection[key]["line"].as_u64().map_or(l, |v| v as usize), selection[key]["character"].as_u64().map_or(c, |v| v as usize))
        };
        if (line, end) < position("start", 0, 0) || (line, start) > position("end", line, end) {
            return None;
        }
        let fixed = format!("{}{}{}", &raw[..i], new, &raw[i + old.len()..]);
        lines[line] = &fixed;
        compile_source(&lines.join("\n"), &path).ok()?;
        let edit = json!({"range": {"start": {"line": line, "character": start}, "end": {"line": line, "character": end}},
                          "newText": new});
        Some(json!({"title": format!("Replace \"{}\" with \"{}\"", old, new), "kind": "quickfix", "edit": {"changes": {(uri): [edit]}}}))
    }

    fn field_fix(&self, uri: &str, selection: &Value) -> Option<Value> {
        let version = *self.versions.get(uri)?;
        if !(1..=i32::MAX as i64).contains(&version) { return None; }
        let path = path_of(uri);
        let error = self.compile(uri).err()?;
        if !error.more.is_empty() || (!error.file.is_empty() && crate::parser::abspath(&error.file) != crate::parser::abspath(&path)) {
            return None;
        }
        let (_, hint) = error.message.rsplit_once(" There is no field \"")?;
        let (old, rest) = hint.split_once("\". Did you mean \"")?;
        let new = rest.strip_suffix("\"?")?;
        if ![old, new].iter().all(|s| !s.is_empty() && s.bytes().all(|c| c.is_ascii_alphabetic())) { return None; }
        let line = error.line.checked_sub(1)? as usize;
        let mut lines: Vec<_> = self.docs[uri].split('\n').collect();
        let raw = *lines.get(line)?;
        let word = |c: char| c.is_alphanumeric() || c == '_';
        let mut matches = raw.match_indices(old).filter(|(i, text)| {
            !raw[..*i].chars().next_back().is_some_and(word) && !raw[*i+text.len()..].chars().next().is_some_and(word)
        });
        let (i, _) = matches.next()?;
        if matches.next().is_some() { return None; }
        let j = i + old.len();
        let tail = raw[j..].trim_start_matches([' ', '\t']);
        if tail.len() == raw[j..].len() || !tail.get(..2).is_some_and(|s| s.eq_ignore_ascii_case("of"))
            || tail[2..].chars().next().is_some_and(word) { return None; }
        let (start, end) = (raw[..i].encode_utf16().count(), raw[..j].encode_utf16().count());
        let position = |key: &str, l: usize, c: usize| {
            (selection[key]["line"].as_u64().map_or(l, |v| v as usize), selection[key]["character"].as_u64().map_or(c, |v| v as usize))
        };
        if (line, end) < position("start", 0, 0) || (line, start) > position("end", line, end) { return None; }
        let fixed = format!("{}{}{}", &raw[..i], new, &raw[j..]);
        lines[line] = &fixed;
        compile_source(&lines.join("\n"), &path).ok()?;
        let edit = json!({"range": {"start": {"line": line, "character": start}, "end": {"line": line, "character": end}}, "newText": new});
        Some(json!({"title": format!("Replace field \"{}\" with \"{}\"", old, new), "kind": "quickfix",
            "edit": {"documentChanges": [{"textDocument": {"uri": uri, "version": version}, "edits": [edit]}]}}))
    }

    fn diagnose(&self, uri: &str, out: &mut impl Write) {
        let mut found = Vec::new();
        let text = &self.docs[uri];
        let path = path_of(uri);
        let checked = crate::compile_with_options(text, &path, syntax::LEXICON_JSON, false, None, None, true);
        if let Err(mut first) = checked {
            if first.range.is_none() {
                if let Err(authored) = crate::compile_with_authored_ifs(text, &path, syntax::LEXICON_JSON, false, Some(u32::MAX)) {
                    if first.message == authored.message && first.file == authored.file && first.more.len() == authored.more.len()
                        && first.more.iter().zip(&authored.more).all(|(a, b)| a.message == b.message && a.file == b.file) {
                        first.token_span = authored.token_span;
                        for (e, known) in first.more.iter_mut().zip(&authored.more) { e.token_span = known.token_span; }
                    }
                }
            }
            let lines: Vec<&str> = self.docs[uri].split('\n').collect();
            let here = crate::parser::abspath(&path_of(uri));
            for e in std::iter::once(&first).chain(first.more.iter()) {
                let (line, msg) = if !e.file.is_empty() && crate::parser::abspath(&e.file) != here {
                    let name = pyfmt::basename(&e.file);
                    let at = if e.line > 0 { format!("{}, line {}: ", name, e.line) } else { format!("{}: ", name) };
                    (0usize, at + &e.message)
                } else {
                    ((e.line.max(1) - 1) as usize, e.message.clone())
                };
                let mut line = line;
                let mut start = 0;
                let mut end = lines.get(line).map(|l| l.trim_end_matches('\r').encode_utf16().count()).unwrap_or(0);
                if let Some(((source_line, lo), (_, hi))) = e.token_span {
                    if (e.file.is_empty() || crate::parser::abspath(&e.file) == here) && source_line > 0 {
                        if let Some(raw) = lines.get(source_line as usize - 1).map(|l| l.trim_end_matches('\r')) {
                            if lo >= 1 && hi > lo && hi as usize <= raw.chars().count() + 1 {
                                line = source_line as usize - 1;
                                start = raw.chars().take(lo as usize - 1).map(char::len_utf16).sum();
                                end = raw.chars().take(hi as usize - 1).map(char::len_utf16).sum();
                            }
                        }
                    }
                }
                let local = e.file.is_empty() || crate::parser::abspath(&e.file) == here;
                let range = match (local, e.range) {
                    (true, Some([sl, sc, el, ec])) => json!({"start":{"line":sl,"character":sc},"end":{"line":el,"character":ec}}),
                    _ => json!({"start":{"line":line,"character":start},"end":{"line":line,"character":end}}),
                };
                found.push(json!({"range": range,
                                  "severity": 1, "source": "plain", "message": msg}));
            }
        }
        write_message(out, &json!({"jsonrpc": "2.0", "method": "textDocument/publishDiagnostics",
                                   "params": {"uri": uri, "diagnostics": found}}));
    }

    fn hover(&self, uri: &str, line: u64) -> Value {
        let Ok(program) = self.compile(uri) else { return Value::Null };
        let mut rows = Vec::new();
        let mut here = true;
        let name = pyfmt::basename(&program.file);
        for r in explain::explain(&program.prog, &program.types, &program.file).split('\n') {
            match r.split_once(" | ") {
                None => {
                    // the heading of a file ("lsp.eng:"): its rows are this file's
                    let mut c = r.chars();
                    c.next_back();
                    here = c.as_str() == name;
                }
                Some((n, rest)) if here && n.trim() == (line + 1).to_string() => rows.push(rest.to_string()),
                _ => {}
            }
        }
        if rows.is_empty() {
            return Value::Null;
        }
        json!({"contents": {"kind": "markdown", "value": format!("Read as:\n```\n{}\n```", rows.join("\n"))}})
    }

    /// Names of this program first (its own words), then the language's phrases.
    fn complete(&self, uri: &str, position: &Value) -> Vec<Value> {
        if let (Some(line), Some(col)) = (position["line"].as_u64(), position["character"].as_u64()) {
            if let Some((start, fields)) = crate::parser::assignment_fields(&self.docs[uri], &path_of(uri), line as usize, col as usize) {
                return fields.into_iter().map(|(label, detail)| json!({
                    "label": label, "kind": 5, "detail": detail,
                    "textEdit": {"range": {"start": {"line": line, "character": start},
                                          "end": {"line": line, "character": col}}, "newText": label},
                })).collect();
            }
            if let Some(names) = crate::parser::assignment_values(&self.docs[uri], &path_of(uri), line as usize, col as usize) {
                return names.into_iter().map(|(label, detail)| json!({"label": label, "kind": VARIABLE, "detail": detail})).collect();
            }
        }
        let mut items = Vec::new();
        let mut seen = std::collections::HashSet::new();
        let mut add = |label: String, kind: u32, detail: &str| {
            if !label.is_empty() && seen.insert(label.clone()) {
                items.push(json!({"label": label, "kind": kind, "detail": detail}));
            }
        };
        match self.compile(uri) {
            Ok(p) => {
                for (name, _, _) in p.types.variables("global") {
                    if !name.starts_with("their.") {
                        add(name.replace('.', "'s "), VARIABLE, "a name");
                    }
                }
                for (name, _, _) in p.types.variables("user") {
                    add(format!("their {}", name.strip_prefix("their.").unwrap_or(&name)), VARIABLE, "memory of each visitor");
                }
                for s in &p.funcs.sigs {
                    add(s.display.clone(), FUNCTION, "your command or function");
                }
                for k in p.types.kinds().values() {
                    if k.line > 0 {
                        add(k.name.clone(), CLASS, "your kind");
                    }
                }
            }
            Err(_) => {
                // the program doesn't compile: the names its sentences set and the commands they define
                for line in self.docs[uri].lines() {
                    let words: Vec<&str> = line.split_whitespace().collect();
                    let low: Vec<String> = words.iter().map(|w| w.to_lowercase()).collect();
                    if low.first().is_some_and(|w| w == "set" || w == "let") {
                        let start = if low.get(1).is_some_and(|w| w == "the") { 2 } else { 1 };
                        if let Some(end) = (start..low.len()).find(|&i| low[i] == "to" || low[i] == "be") {
                            if end > start {
                                add(words[start..end].join(" "), VARIABLE, "a name");
                            }
                        }
                    } else if low.first().is_some_and(|w| w == "to") && words.len() > 1 {
                        let rest = words[1..].join(" ");
                        let head = rest.trim_end_matches([',', ':']).split(',').next().unwrap_or("").trim().to_string();
                        add(head, FUNCTION, "your command or function");
                    }
                }
            }
        }
        for p in &self.phrases {
            add(p.clone(), KEYWORD, "Plain");
        }
        items
    }
}

pub fn lsp() {
    let stdin = std::io::stdin();
    let mut inp = stdin.lock();
    let mut out = std::io::stdout();
    let mut ed = Editor { docs: indexmap::IndexMap::new(), phrases: phrases(), versions: Default::default() };
    let mut definition_links = false;
    let mut reference_root = None;
    while let Some(msg) = read_message(&mut inp) {
        let method = msg["method"].as_str().unwrap_or("").to_string();
        let params = &msg["params"];
        let mut result = Value::Null;
        match method.as_str() {
            "initialize" => {
                reference_root = params["rootUri"].as_str().filter(|u| u.starts_with("file:///")).map(path_of);
                definition_links = params["capabilities"]["textDocument"]["definition"]["linkSupport"].as_bool() == Some(true);
                result = json!({"capabilities": {"positionEncoding": "utf-16", "textDocumentSync": 1, "codeActionProvider": true, "hoverProvider": true, "definitionProvider": true, "referencesProvider": true, "renameProvider": true, "completionProvider": {}},
                                "serverInfo": {"name": "plain"}});
            }
            "textDocument/didOpen" | "textDocument/didChange" => {
                let uri = params["textDocument"]["uri"].as_str().unwrap_or("").to_string();
                let text = if method == "textDocument/didOpen" {
                    params["textDocument"]["text"].as_str()
                } else {
                    params["contentChanges"].as_array().and_then(|c| c.last()).and_then(|c| c["text"].as_str())
                };
                ed.docs.insert(uri.clone(), text.unwrap_or("").to_string());
                ed.versions.remove(&uri);
                if let Some(version) = params["textDocument"]["version"].as_i64() { ed.versions.insert(uri.clone(), version); }
                ed.diagnose(&uri, &mut out);
            }
            "textDocument/didClose" => {
                let uri = params["textDocument"]["uri"].as_str().unwrap_or("").to_string();
                ed.docs.shift_remove(&uri);
                ed.versions.remove(&uri);
                write_message(&mut out, &json!({"jsonrpc": "2.0", "method": "textDocument/publishDiagnostics",
                                               "params": {"uri": uri, "diagnostics": []}}));
            }
            "textDocument/codeAction" => {
                let uri = params["textDocument"]["uri"].as_str().unwrap_or("");
                result = json!([]);
                if ed.docs.contains_key(uri) && params["context"]["only"].as_array().map_or(true, |a| a.iter().any(|v| v == "quickfix")) {
                    let mut fixes: Vec<_> = ed.quickfix(uri, &params["range"]).or_else(|| ed.field_fix(uri, &params["range"])).into_iter().collect();
                    fixes.extend(crate::auto_imports::suggestions(&ed.docs[uri], &path_of(uri), uri,
                        &params["range"], ed.versions.get(uri).copied(), &ed.docs));
                    result = Value::Array(fixes);
                }
            }
            "textDocument/completion" => {
                let uri = params["textDocument"]["uri"].as_str().unwrap_or("");
                if ed.docs.contains_key(uri) {
                    result = json!({"isIncomplete": false, "items": ed.complete(uri, &params["position"])});
                }
            }
            "textDocument/rename" => {
                let uri = params["textDocument"]["uri"].as_str().unwrap_or("");
                let p = &params["position"];
                let edit = if let (Some(root), Some(line), Some(col)) = (&reference_root, p["line"].as_u64(), p["character"].as_u64()) {
                    if ed.docs.contains_key(uri) {
                        let docs = ed.docs.iter().filter(|(u,_)| u.starts_with("file:///"))
                            .map(|(u,s)| (crate::parser::abspath(&path_of(u)), s.clone())).collect();
                        crate::rename::rename(root, &crate::parser::abspath(&path_of(uri)), (line as usize,col as usize),
                            params["newName"].as_str().unwrap_or(""), docs)
                    } else { Err("Rename refused: open a checked project source file first.".into()) }
                } else { Err("Rename refused: open a checked project source file first.".into()) };
                match edit {
                    Ok(value) => result = value,
                    Err(message) => {
                        write_message(&mut out, &json!({"jsonrpc":"2.0","id":msg["id"],"error":{"code":-32803,"message":message}}));
                        continue;
                    }
                }
            }
            "textDocument/references" => {
                let uri = params["textDocument"]["uri"].as_str().unwrap_or("");
                let p = &params["position"];
                result = json!([]);
                if let (Some(root), Some(line), Some(col)) = (&reference_root, p["line"].as_u64(), p["character"].as_u64()) {
                    if ed.docs.contains_key(uri) {
                        let docs = ed.docs.iter().filter(|(u,_)| u.starts_with("file:///"))
                            .map(|(u,s)| (crate::parser::abspath(&path_of(u)), s.clone())).collect();
                        result = crate::definition::references(root, &crate::parser::abspath(&path_of(uri)),
                            (line as usize,col as usize), std::rc::Rc::new(docs), params["context"]["includeDeclaration"].as_bool() == Some(true), false)
                            .unwrap_or_else(|| json!([]));
                    }
                }
            }
            "textDocument/definition" => {
                let uri = params["textDocument"]["uri"].as_str().unwrap_or("");
                let position = &params["position"];
                if let (Some(src), Some(line), Some(col)) = (ed.docs.get(uri).filter(|_| uri.starts_with("file://")),
                    position["line"].as_u64(), position["character"].as_u64()) {
                    result = crate::definition::definition(src, &path_of(uri), (line as usize, col as usize), definition_links, &ed.docs)
                        .unwrap_or(Value::Null);
                }
            }
            "textDocument/hover" => {
                let uri = params["textDocument"]["uri"].as_str().unwrap_or("");
                if ed.docs.contains_key(uri) {
                    result = ed.hover(uri, params["position"]["line"].as_u64().unwrap_or(0));
                }
            }
            "exit" => return,
            _ => {}
        }
        if let Some(id) = msg.get("id").filter(|i| !i.is_null()) {
            if !method.is_empty() {
                write_message(&mut out, &json!({"jsonrpc": "2.0", "id": id, "result": result}));
            }
        }
    }
}
