//! Offer, but never apply, an explicit import that the checked navigation resolves.
use std::path::{Path, PathBuf};
use serde_json::{json, Value};
use crate::{definition, modules::{self, Directive}, packages, parser, syntax::{self, Lexicon}, types};

const LIMIT: usize = 64;
const SIZE: u64 = 256 * 1024;

fn simple(word: &str) -> bool {
    !word.is_empty() && word.bytes().all(|b| b.is_ascii_alphanumeric() || b"-_".contains(&b))
}

fn small_file(path: &Path) -> bool {
    std::fs::symlink_metadata(path).is_ok_and(|m| m.is_file() && m.len() <= SIZE)
}

fn exported(text: &str, path: &str, word: &str, lx: &Lexicon) -> bool {
    syntax::split_sentences(text, path).is_ok_and(|sentences| sentences.iter().any(|s| {
        s.text.get(..4).is_some_and(|head| head.eq_ignore_ascii_case("use "))
            && syntax::canonical(&s.text, s.line, &s.file, lx).ok().is_some_and(|tokens|
                matches!(modules::directive(&tokens), Some(Directive::Declare(name, true)) if name == word))
    }))
}

pub(crate) fn suggestions(src: &str, file: &str, uri: &str, selection: &Value, version: Option<i64>,
                         docs: &indexmap::IndexMap<String, String>) -> Vec<Value> {
    suggest(src, file, uri, selection, version, docs).unwrap_or_default()
}

fn suggest(src: &str, file: &str, uri: &str, selection: &Value, version: Option<i64>,
           docs: &indexmap::IndexMap<String, String>) -> Option<Vec<Value>> {
    if !version.is_some_and(|v| v > 0) || !uri.starts_with("file:///") || !file.ends_with(".eng") || src.len() as u64 > SIZE { return None; }
    let line = usize::try_from(selection["start"]["line"].as_u64()?).ok()?;
    let col = usize::try_from(selection["start"]["character"].as_u64()?).ok()?;
    let raw = src.split('\n').nth(line)?;
    let mut offset = 0;
    let mut cursor = None;
    for (i, ch) in raw.char_indices() {
        if offset == col { cursor = Some(i); break; }
        offset += ch.len_utf16();
    }
    let cursor = cursor?;
    let word_char = |c: u8| c.is_ascii_alphanumeric() || c == b'_';
    if !word_char(*raw.as_bytes().get(cursor)?) { return None; }
    let lo = raw.as_bytes()[..cursor].iter().rposition(|&c| !word_char(c)).map_or(0, |i| i + 1);
    let hi = cursor + raw.as_bytes()[cursor..].iter().position(|&c| !word_char(c)).unwrap_or(raw.len() - cursor);
    let raw_word = raw.get(lo..hi)?;
    if !raw_word.as_bytes()[0].is_ascii_alphabetic() { return None; }
    let word = raw_word.to_ascii_lowercase();
    let checked = parser::parse_program(src, file, &mut Lexicon::load(), false)
        .and_then(|(mut prog, funcs)| types::check(&mut prog, &funcs));
    let err = checked.err()?;
    if err.line as usize != line + 1 || (!err.file.is_empty() && parser::abspath(&err.file) != parser::abspath(file)) {
        return None;
    }

    let root = Path::new(file).parent()?;
    let mut local: Vec<_> = std::fs::read_dir(root).ok()?.flatten().filter_map(|entry| {
        let path = entry.path();
        let name = path.file_name()?.to_str()?.to_owned();
        if path == Path::new(file) || !simple(name.strip_suffix(".eng")?) || !small_file(&path) { return None; }
        Some((path, format!("use \"{name}\" only {word}."), name, None))
    }).collect();
    local.sort_by(|a, b| a.2.cmp(&b.2));
    local.truncate(LIMIT);
    let physical_cache = root.canonicalize().ok()?.join("plain-packages");
    let mut candidates: Vec<(PathBuf, String, String, Option<String>)> = local;
    let lock: Value = std::fs::read_to_string(root.join("plain.lock")).ok()
        .and_then(|value| serde_json::from_str(&value).ok()).unwrap_or(Value::Null);
    if let Some(entries) = lock["names"].as_object() {
        let mut entries: Vec<_> = entries.iter().collect();
        entries.sort_by(|a, b| a.0.cmp(b.0));
        for (name, entry) in entries.into_iter().take(LIMIT) {
            let (Some(v), Some(url)) = (entry["version"].as_str(), entry["url"].as_str()) else { continue; };
            if !simple(name) || !v.split('.').all(|w| !w.is_empty() && w.bytes().all(|c| c.is_ascii_digit()))
                || !packages::is_address(url) || packages::check_address(url, 0, file).is_err() { continue; }
            let Some(root) = root.to_str() else { continue; };
            let path = PathBuf::from(packages::cached(root, url));
            if !small_file(&path) || !path.canonicalize().is_ok_and(|p| p.starts_with(&physical_cache)) { continue; }
            if let Ok((_, text)) = packages::open_package(root, file, url, 0, file) {
                candidates.push((path, format!("use the package \"{name}\" version \"{v}\"."),
                                 format!("{name} {v} (installed package)"), Some(text)));
            }
        }
    }
    let lx = Lexicon::load();
    let mut other_docs = docs.clone();
    other_docs.shift_remove(uri); // The current buffer is the proposed in-memory text.
    let mut actions = vec![];
    for (path, statement, label, loaded) in candidates {
        let Some(p) = path.to_str() else { continue; };
        let Some(text) = loaded.or_else(|| std::fs::read_to_string(&path).ok()) else { continue; };
        if !exported(&text, p, &word, &lx) { continue; }
        let insert = statement + if src.contains("\r\n") { "\r\n" } else { "\n" };
        let Some(resolved) = definition::definition(&format!("{insert}{src}"), file,
                (line + 1, col), false, &other_docs) else { continue; };
        if resolved[0]["uri"].as_str() != Some(definition::uri(p).as_str()) { continue; }
        let origin = json!({"line": 0, "character": 0});
        actions.push(json!({"title": format!("Import {word} from {label}"), "kind": "quickfix",
            "edit": {"documentChanges": [{"textDocument": {"uri": uri, "version": version},
                "edits": [{"range": {"start": origin, "end": origin}, "newText": insert}]}]}}));
    }
    Some(actions)
}
