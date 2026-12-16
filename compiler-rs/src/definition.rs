//! Definition links resolve checked expressions, never a search for a matching name.
use serde_json::{json, Value};

use crate::{core::*, parser, syntax::{self, Lexicon, SourceOrigin}, types::{self, Types}};

type Point = (usize, usize);
type Target = (String, u32, &'static str, String);

fn position(src: &str, (line, col): (u32, u32)) -> Option<Point> {
    let line = line.checked_sub(1)? as usize;
    let raw = src.split('\n').nth(line)?;
    Some((line, raw.chars().take(col.checked_sub(1)? as usize).map(char::len_utf16).sum()))
}

fn range(src: &str, span: AuthoredSpan) -> Option<Value> {
    let (start, end) = (position(src, span.start)?, position(src, span.end)?);
    Some(json!({"start": {"line": start.0, "character": start.1},
                "end": {"line": end.0, "character": end.1}}))
}

fn span(points: &[SourceOrigin], lo: usize, hi: usize) -> Option<AuthoredSpan> {
    let a = (*points.get(lo)?)?;
    let b = (*points.get(hi.checked_sub(1)?)?)?;
    Some(AuthoredSpan { start: a, end: (b.0, b.1 + 1) })
}

fn same_var(a: &VarRef, b: &VarRef) -> bool {
    a.scope == b.scope && a.func == b.func && a.name == b.name
}

fn target(e: &Expr, statements: &[S], types: &Types) -> Option<Target> {
    match &e.k {
        Ex::Call { func, .. } => {
            let mut sig = func.borrow().clone();
            if sig.dispatch.is_some() {
                return None;
            }
            while let Some(origin) = &sig.origin {
                sig = origin.clone();
            }
            Some((sig.file.clone(), sig.line, "header", String::new()))
        }
        Ex::Field { field, kind, .. } => {
            let mut k = kind.borrow().clone()?;
            while !k.own.contains(field) {
                k = types.kinds().get(&k.parent)?.clone();
            }
            Some((k.file.clone(), k.line, "field", field.replace('_', " ")))
        }
        Ex::Var(v) => {
            if v.scope == "local" {
                if let Some(sig) = statements.iter().find_map(|s| match &s.k {
                    St::FuncDef(sig) if sig.name == v.func && sig.params.contains(&v.name) => Some(sig),
                    _ => None,
                }) {
                    return Some((sig.file.clone(), sig.line, "parameter", v.name.clone()));
                }
            }
            statements.iter().find_map(|s| match &s.k {
                St::Assign { target, .. } if matches!(target.navigation.as_deref(), Some(Navigation::Binding)) && target.var().is_some_and(|other| same_var(v, other)) =>
                    Some((s.file.clone(), s.line, "assignment", v.name.clone())),
                _ => None,
            })
        }
        _ => None,
    }
}

fn locate(src: &str, file: &str, line: u32, role: &str, name: &str) -> Option<(AuthoredSpan, AuthoredSpan)> {
    let mut found = Vec::new();
    for (sentence, points) in syntax::split_sentences_with_origins(src, file).ok()? {
        if sentence.line != line {
            continue;
        }
        let raw = syntax::tokenize_with_offsets(&sentence.text, line, file).ok()?;
        if raw.is_empty() {
            continue;
        }
        let words: Vec<String> = raw.iter().map(|(t, _)| t.text.to_lowercase()).collect();
        let cut = raw.iter().position(|(t, _)| t.kind == "COMMA").unwrap_or(raw.len());
        let extent;
        let (lo, hi) = match role {
            "header" | "parameter" => {
                if words[0] != "to" || cut <= 1 {
                    continue;
                }
                extent = span(&points, raw[0].1.start, raw[cut - 1].1.end)?;
                if role == "header" {
                    found.push((extent, span(&points, raw[1].1.start, raw[cut - 1].1.end)?));
                    continue;
                }
                (1, cut)
            }
            "assignment" => {
                if !["set", "let"].contains(&words[0].as_str()) {
                    continue;
                }
                let lo = if words.get(1).is_some_and(|s| s == "the") { 2 } else { 1 };
                let hi = (lo..words.len()).find(|&i| ["to", "be"].contains(&words[i].as_str())).unwrap_or(lo);
                if !words.get(lo..hi).is_some_and(|ws| ws.iter().map(String::as_str).eq(name.split(' '))) {
                    continue;
                }
                extent = span(&points, raw[0].1.start, raw.last()?.1.end)?;
                (lo, hi)
            }
            _ => {
                extent = span(&points, raw[0].1.start, raw.last()?.1.end)?;
                let lo = words.iter().position(|w| ["has", "have", "with"].contains(&w.as_str())).map_or(words.len(), |i| i + 1);
                (lo, words.len())
            }
        };
        let parts: Vec<&str> = name.split(' ').collect();
        if hi.saturating_sub(lo) < parts.len() {
            continue;
        }
        for i in lo..=hi - parts.len() {
            let end = i + parts.len();
            if !words[i..end].iter().map(String::as_str).eq(parts.iter().copied())
                || raw[i..end].iter().any(|(t, _)| t.kind != "WORD")
            {
                continue;
            }
            if role == "field" {
                let mut prev = words[i - 1].as_str();
                if ["a", "an", "the", "some"].contains(&prev) && i > lo {
                    prev = words[i - 2].as_str();
                }
                if !["has", "have", "with", ",", "and"].contains(&prev)
                    || end < hi && !["(", ",", "and"].contains(&words[end].as_str())
                {
                    continue;
                }
            }
            found.push((extent, span(&points, raw[i].1.start, raw[end - 1].1.end)?));
        }
    }
    if found.len() == 1 { found.pop() } else { None }
}

pub(crate) fn uri(file: &str) -> String {
    let mut out = String::from("file://");
    let path = parser::abspath(file);
    #[cfg(windows)]
    let path = format!("/{}", path.replace('\\', "/"));
    for b in path.bytes() {
        if b.is_ascii_alphanumeric() || b"/-._~".contains(&b) || cfg!(windows) && b == b':' {
            out.push(b as char);
        } else {
            out.push_str(&format!("%{b:02X}"));
        }
    }
    out
}

pub(crate) fn definition(
    src: &str, file: &str, cursor: Point, links: bool, docs: &indexmap::IndexMap<String, String>,
) -> Option<Value> {
    let (mut prog, funcs) = parser::parse_navigation(src, file, &mut Lexicon::load()).ok()?;
    let sources = funcs.modules.navigation_sources.as_ref()?;
    if sources.iter().any(|(path, loaded)| docs.get(&uri(path)).is_some_and(|open| open != loaded && open.replace("\r\n", "\n") != loaded.replace("\r\n", "\n"))) {
        return None; // An unsaved import is not what the compiler resolved.
    }
    let types = types::check(&mut prog, &funcs).ok()?;
    let statements = walk(&prog);
    let mut matches: Vec<(Target, AuthoredSpan)> = Vec::new();
    for s in statements.iter().filter(|s| s.file == file) {
        let mut all = Vec::new();
        for top in stmt_exprs(s) {
            walk_expr(&top, &mut all);
        }
        for e in all {
            let Some(Navigation::Reference(authored)) = e.navigation.as_deref() else { continue };
            let authored = *authored;
            if !(position(src, authored.start)? <= cursor && cursor < position(src, authored.end)?) {
                continue;
            }
            if let Some(target) = target(&e, &statements, &types) {
                if !matches.iter().any(|m| m.0 == target) {
                    matches.push((target, authored));
                }
            }
        }
    }
    if matches.len() != 1 {
        return None;
    }
    let ((target, line, role, name), origin) = matches.pop()?;
    if line == 0 || target.is_empty() {
        return None;
    }
    let target_src = sources.get(&target)?;
    let (extent, selection) = locate(target_src, &target, line, role, &name)?;
    let target_uri = uri(&target);
    let selection = range(target_src, selection)?;
    if !links {
        return Some(json!([{"uri": target_uri, "range": selection}]));
    }
    Some(json!([{"originSelectionRange": range(src, origin)?, "targetUri": target_uri,
                 "targetRange": range(target_src, extent)?, "targetSelectionRange": selection}]))
}

pub(crate) fn project_paths(root: &std::path::Path) -> Option<Vec<std::path::PathBuf>> {
    let mut queue = vec![root.to_path_buf()];
    let mut paths = Vec::new();
    let mut visited = 0;
    while let Some(dir) = queue.pop() {
        visited += 1;
        if visited > 512 { return None; }
        for item in std::fs::read_dir(dir).ok()?.flatten() {
            let path = item.path();
            let ty = item.file_type().ok()?;
            if ty.is_dir() && !item.file_name().to_string_lossy().starts_with('.')
                && !["target", "plain-packages", "node_modules"].contains(&item.file_name().to_string_lossy().as_ref())
            { queue.push(path); }
            else if ty.is_file() && path.extension().is_some_and(|e| e == "eng") {
                paths.push(path);
                if paths.len() > 256 { return None; }
            }
        }
    }
    paths.sort();
    Some(paths)
}

pub(crate) fn references(
    root: &str, file: &str, cursor: Point, docs: std::rc::Rc<indexmap::IndexMap<String, String>>,
    include: bool, rename: bool,
) -> Option<Value> {
    use std::{collections::{BTreeMap, BTreeSet}, path::Path};
    let root = Path::new(root);
    if !Path::new(file).starts_with(root) || root.canonicalize().ok()?.as_path() != root { return None; }
    let paths = project_paths(root)?;
    type Key = (String, (u32,u32), (u32,u32), &'static str);
    let mut declarations = BTreeMap::new();
    let mut uses = Vec::new();
    let mut selected = BTreeSet::<Key>::new();
    for path in paths {
        let Some(entry) = path.to_str() else { continue };
        if path.metadata().ok()?.len() > 1024 * 1024 { continue; }
        let src = docs.get(entry).cloned().or_else(|| std::fs::read_to_string(&path).ok());
        let Some(src) = src.filter(|s| s.len() <= 1024 * 1024) else { continue; };
        let Ok((mut prog, funcs)) = parser::parse_references(&src, entry, &mut Lexicon::load(), docs.clone()) else { continue; };
        let Ok(types) = types::check(&mut prog, &funcs) else { continue; };
        let sources = funcs.modules.navigation_sources.as_ref()?;
        let statements = walk(&prog);
        for s in statements.iter().filter(|s| s.file == entry) {
            let mut all = Vec::new();
            for top in stmt_exprs(s) { walk_expr(&top, &mut all); }
            for e in all {
                let Some(Navigation::Reference(origin)) = e.navigation.as_deref() else { continue; };
                let Some((dest,line,role,name)) = target(&e,&statements,&types) else { continue; };
                if line == 0 || !Path::new(&parser::abspath(&dest)).starts_with(root) { continue; }
                let Some(dest_src) = sources.get(&dest) else { continue; };
                let Some((_, selection)) = locate(dest_src,&dest,line,role,&name) else { continue; };
                let key = (parser::abspath(&dest),selection.start,selection.end,role);
                let Some((start,end)) = position(&src,origin.start).zip(position(&src,origin.end)) else { continue; };
                if entry == file && start <= cursor && cursor < end { selected.insert(key.clone()); }
                declarations.insert(key.clone(), (position(dest_src,selection.start)?, position(dest_src,selection.end)?));
                uses.push((key, entry.to_string(),start,end));
            }
        }
    }
    for (key,(start,end)) in &declarations {
        if key.0 == file && *start <= cursor && cursor < *end { selected.insert(key.clone()); }
    }
    if selected.len() != 1 { return Some(json!([])); }
    let key = selected.pop_first()?;
    if rename && key.3 != "header" { return None; }
    let mut hits = BTreeSet::new();
    for (identity,path,start,end) in uses {
        if identity == key { hits.insert((path,start,end,false)); }
    }
    if include {
        let (start,end) = declarations[&key];
        hits.insert((key.0,start,end,true));
    }
    Some(Value::Array(hits.into_iter().map(|(path,start,end,declaration)| {
        let mut value = json!({"uri":uri(&path), "range":{
            "start":{"line":start.0,"character":start.1},"end":{"line":end.0,"character":end.1}}});
        if rename { value["declaration"] = json!(declaration); }
        value
    }).collect()))
}
