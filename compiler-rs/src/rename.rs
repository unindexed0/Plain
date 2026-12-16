//! Fail-closed rename of one project-local prefix function.
use crate::{definition::{project_paths, references}, parser, servers::path_of, syntax::{self, Lexicon}, types};
use indexmap::IndexMap;
use serde_json::{json, Value};
use std::{collections::BTreeMap, path::Path, rc::Rc};

fn refused(reason: &str) -> String { format!("Rename refused: {reason}") }

fn prefix(tail: &str, declaration: bool) -> Option<(usize, usize)> {
    let mut i = 0;
    if declaration {
        let find = tail.get(..4)?;
        if !find.eq_ignore_ascii_case("find") { return None; }
        i = 4;
        let ws = tail[i..].bytes().take_while(|b| matches!(b, b' ' | b'\t')).count();
        if ws == 0 { return None; }
        i += ws;
        if tail.get(i..i+3).is_some_and(|s| s.eq_ignore_ascii_case("the"))
            && tail.as_bytes().get(i+3).is_some_and(|b| matches!(b, b' ' | b'\t')) {
            i += 3;
            i += tail[i..].bytes().take_while(|b| matches!(b, b' ' | b'\t')).count();
        }
    }
    let n = tail[i..].bytes().take_while(u8::is_ascii_alphabetic).count();
    if n == 0 || tail[i+n..].chars().next().is_some_and(|c| c.is_alphanumeric() || c == '_') { return None; }
    Some((i, i+n))
}

pub(crate) fn rename(root: &str, file: &str, cursor: (usize,usize), name: &str,
                     mut documents: IndexMap<String,String>) -> Result<Value,String> {
    if name.is_empty() || name.len() > 40 || !name.bytes().all(|b| b.is_ascii_lowercase()) {
        return Err(refused("use one lowercase ASCII word for the new prefix."));
    }
    let root_path = Path::new(root);
    let files = project_paths(root_path).ok_or_else(|| refused("the project exceeds the checked workspace limits."))?;
    let readable = || refused("the entire project must consist of readable local source files.");
    let mut words = BTreeMap::<String,usize>::new();
    for p in &files {
        let entry = p.to_str().ok_or_else(readable)?;
        if p.canonicalize().ok().as_deref() != Some(p.as_path())
            || p.metadata().map_err(|_| readable())?.len() > 1024 * 1024 { return Err(readable()); }
        if !documents.contains_key(entry) {
            documents.insert(entry.to_string(), std::fs::read_to_string(p).map_err(|_| readable())?);
        }
        let source = &documents[entry];
        if source.len() > 1024 * 1024 { return Err(readable()); }
        for sentence in syntax::split_sentences(source, entry).map_err(|_| readable())? {
            let ts = syntax::tokenize_with_offsets(&sentence.text,sentence.line,entry).map_err(|_| readable())?;
            if ts.first().is_some_and(|(t,_)| t.kind == "WORD" && t.value.eq_ignore_ascii_case("use")) {
                let valid = ts.len() == 2 && ts[1].0.kind == "STR" && p.parent().unwrap().join(&ts[1].0.value)
                    .canonicalize().is_ok_and(|path| path.starts_with(root_path) && path.is_file());
                if !valid { return Err(refused("selective aliases, packages and imports outside this project are not supported.")); }
            }
            for (t,_) in ts {
                if t.kind == "WORD" {
                    let word = t.value.to_lowercase();
                    if word == name { return Err(refused("the new word already occurs in project code.")); }
                    *words.entry(word).or_default() += 1;
                }
            }
        }
    }
    let verify = |sources: Rc<IndexMap<String,String>>| {
        let fail = || refused("the project would no longer check, or already has an error.");
        for p in &files {
            let f = p.to_str().ok_or_else(fail)?;
            let (mut prog, funcs) = parser::parse_references(&sources[f], f, &mut Lexicon::load(), sources.clone()).map_err(|_| fail())?;
            types::check(&mut prog, &funcs).map_err(|_| fail())?;
        }
        Ok::<_,String>(())
    };
    let docs = Rc::new(documents);
    verify(docs.clone())?;
    let no_selection = || refused("select a checked prefix function with a project reference.");
    let hits = references(root,file,cursor,docs.clone(),true,true).ok_or_else(no_selection)?;
    let items = hits.as_array().filter(|a| a.len() >= 2).ok_or_else(no_selection)?;
    let mut items: Vec<_> = items.iter().collect();
    items.sort_by_key(|v| v["declaration"] != true);
    let mut old = String::new();
    let mut declaration = None;
    let mut edits = BTreeMap::<String, Vec<(usize,usize,usize)>>::new();
    let not_prefix = || refused("this function does not have an editable, unaliased prefix.");
    for hit in &items {
        let uri = hit["uri"].as_str().ok_or_else(not_prefix)?;
        let path = path_of(uri);
        let at = &hit["range"]["start"];
        let line = at["line"].as_u64().ok_or_else(not_prefix)? as usize;
        let col = at["character"].as_u64().ok_or_else(not_prefix)? as usize;
        let raw: Vec<u16> = docs.get(&path).and_then(|s| s.split('\n').nth(line)).ok_or_else(not_prefix)?.encode_utf16().collect();
        let tail = String::from_utf16(raw.get(col..).ok_or_else(not_prefix)?).map_err(|_| not_prefix())?;
        let is_decl = hit["declaration"] == true;
        let (lo,hi) = prefix(&tail,is_decl).ok_or_else(not_prefix)?;
        let word = tail[lo..hi].to_ascii_lowercase();
        if is_decl { old = word.clone(); declaration = Some((path,line,col+lo)); }
        if old != word { return Err(refused("the call uses an alternate spelling or alias.")); }
        edits.entry(uri.to_string()).or_default().push((line,col+lo,col+hi));
    }
    if words.get(&old).copied() != Some(items.len()) {
        return Err(refused("the old word has other uses that cannot be renamed safely."));
    }
    let mut changed = (*docs).clone();
    for (uri,spans) in &mut edits {
        let source = changed.get_mut(&path_of(uri)).ok_or_else(not_prefix)?;
        let mut lines: Vec<Vec<u16>> = source.split('\n').map(|s| s.encode_utf16().collect()).collect();
        spans.sort_unstable();
        for &(line,lo,hi) in spans.iter().rev() {
            lines[line].splice(lo..hi,name.encode_utf16());
        }
        *source = lines.into_iter().map(|s| String::from_utf16(&s).unwrap_or_default()).collect::<Vec<_>>().join("\n");
    }
    let changed = Rc::new(changed);
    verify(changed.clone())?;
    let (path,line,col) = declaration.ok_or_else(no_selection)?;
    let again = references(root,&path,(line,col),changed,true,true);
    if again.as_ref().and_then(Value::as_array).map(Vec::len) != Some(items.len()) {
        return Err(refused("the new phrase would change how references resolve."));
    }
    let changes: serde_json::Map<String,Value> = edits.into_iter().map(|(uri, ev)| (uri,json!(ev.into_iter().map(|(n,a,b)| json!({
        "range":{"start":{"line":n,"character":a},"end":{"line":n,"character":b}}, "newText":name
    })).collect::<Vec<_>>()))).collect();
    Ok(json!({"changes":changes}))
}
