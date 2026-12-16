//! plain explain: how the compiler read each sentence, written back in one plain way.
//! Brackets show what goes with what. plainc/explain.py prints exactly the same.

use crate::core::*;
use crate::pyfmt::basename;
use crate::types::Types;

fn parts(xs: &[E]) -> String {
    xs.iter().map(|x| english(x, xs.len() == 1)).collect::<Vec<_>>().join(" and then ")
}

fn handler_head(cond: &E) -> String {
    if let Ex::Truth = &cond.k {
        return "when someone sends anything:".into();
    }
    if let Ex::Builtin(name, _) = &cond.k {
        if name == "every" {
            return format!("{}:", job_words(cond));
        }
    }
    if let Ex::Builtin(name, args) = &cond.k {
        if name == "web_is" && args.iter().all(|a| matches!(a.k, Ex::Text(_))) {
            let Ex::Text(method) = &args[0].k else { unreachable!() };
            if matches!(args.as_slice(), [_, _, marker] if matches!(&marker.k, Ex::Text(m) if m=="rest-header-token")) {
                let how = if method=="*" { "uses another method at".into() } else { format!("sends {method} to") };
                return format!("when someone {how} {}:", en(&args[1]));
            }
            let how = if method == "GET" { "opens" } else { "posts to" };
            return format!("when someone {} {}:", how, en(&args[1]));
        }
    }
    format!("when someone sends a message where {}:", en(cond))
}

type Subs = Vec<(String, Vec<S>)>;

fn describe(s: &Stmt) -> (String, Subs) {
    let one = |b: &Body| vec![(String::new(), b.borrow().clone())];
    match &s.k {
        St::Assign { target, expr } => {
            if let Ex::Builtin(n, args) = &expr.k {
                if n == "catch_record" {
                    let Ex::Text(name) = &args[0].k else { unreachable!() };
                    return (format!("catch {} as {}, otherwise propagate the error.", name, en(target)), vec![]);
                }
            }
            (format!("set {} to {}.", en(target), en(expr)), vec![])
        }
        St::AddTo { target, expr, .. } => (format!("add {} to {}.", en(expr), en(target)), vec![]),
        St::Print(p) => (format!("say {}.", parts(p)), vec![]),
        St::WriteFile { path, parts: p, append } => {
            (format!("{} {} to the file {}.", if *append { "add" } else { "write" }, parts(p), en(path)), vec![])
        }
        St::Reply { parts: p, buttons } => {
            let b = if buttons.is_empty() {
                String::new()
            } else {
                format!(" with the buttons {}", buttons.iter().map(|x| en(x)).collect::<Vec<_>>().join(", "))
            };
            (format!("reply {}{}.", parts(p), b), vec![])
        }
        St::Repeat { count, body } => (format!("repeat {} times:", en(count)), one(body)),
        St::While { cond, body } => (format!("while {}:", en(cond)), one(body)),
        St::ForEach { var, items, body, .. } => (format!("for every {} in {}:", en(var), en(items)), one(body)),
        St::ForRange { var, start, end, body, down } => (
            format!("for every {} from {} {}to {}:", en(var), en(start), if *down { "down " } else { "" }, en(end)),
            one(body),
        ),
        St::If { cond, then, else_ } => {
            let mut subs = one(then);
            if let Some(e) = else_.borrow().as_ref() {
                subs.push(("otherwise:".into(), e.clone()));
            }
            (format!("if {}:", en(cond)), subs)
        }
        St::Break => ("stop the loop.".into(), vec![]),
        St::Continue => ("go on to the next one.".into(), vec![]),
        St::Exit => ("stop the program.".into(), vec![]),
        St::Return(e) => (e.as_ref().map(|x| format!("give back {}.", en(x))).unwrap_or_else(|| "stop here.".into()), vec![]),
        St::RemoveValue { items, value } => (format!("remove {} from {}.", en(value), en(items)), vec![]),
        St::RemoveAt { items, index } => (format!("remove item {} from {}.", en(index), en(items)), vec![]),
        St::RemoveKey { table, key } => (format!("remove {} from {}.", en(key), en(table)), vec![]),
        St::CopyFile(xs) => {
            let suffix = xs.get(3).map(|x| format!(" up to {} bytes", en(x))).unwrap_or_default();
            (format!("copy file {} to new file {} in blocks of {} bytes{}.", en(&xs[0]), en(&xs[1]), en(&xs[2]), suffix), vec![])
        }
        St::DeleteFile(p) => (format!("delete the file {}.", en(p)), vec![]),
        St::Sort { items, var, key, descending } => {
            let by = match (key, var) {
                (Some(k), Some(v)) => format!(" by {} for every {}", en(k), en(v)),
                _ => String::new(),
            };
            (format!("sort {}{}{}.", en(items), by, if *descending { " from largest to smallest" } else { "" }), vec![])
        }
        St::Eval(e) if matches!(e.k, Ex::Await(_)) => match &e.k {
            Ex::Await(j) => (format!("wait for {}.", en(j)), vec![]),
            _ => unreachable!(),
        },
        St::Eval(e) => {
            if let Ex::Builtin(n, args) = &e.k {
                if n == "cancel_pending" {
                    return (format!("cancel pending {}.", en(&args[0])), vec![]);
                }
                if n == "raise_record" {
                    return (format!("fail with {} carrying {}.", en(&args[0]), en(&args[1])), vec![]);
                }
            }
            let run = if matches!(&e.k, Ex::Builtin(n, _) if n == "db_query") { "run " } else { "" };
            (format!("{}{}.", run, en(e)), vec![])
        }
        St::CallStmt(e) => (format!("{}.", en(e)), vec![]),
        St::Try { body, .. } if is_as_one(s) => ("as one change:".into(), one(body)),
        St::Try { body, handler } => match handler.borrow().as_ref() {
            None => ("try, and if that fails, go on:".into(), one(body)),
            Some(h) => ("try:".into(), vec![(String::new(), body.borrow().clone()), ("if that fails:".into(), h.clone())]),
        },
        St::Fail(p, kind) => {
            let k = if kind.is_empty() { String::new() } else { format!(" as \"{}\"", kind) };
            (format!("fail with {}{}.", parts(p), k), vec![])
        }
        St::Reverse(x) => (format!("reverse {}.", en(x)), vec![]),
        St::Ask { prompt, target } => (format!("ask {} and remember the answer as {}.", en(prompt), en(target)), vec![]),
        St::Persist(p) => (format!("keep the memory in the file {}.", en(p)), vec![]),
        St::Handler { cond, body } => (handler_head(cond), one(body)),
        St::FuncDef(_) => (String::new(), vec![]),
    }
}

fn lines_of(stmts: &[S], depth: usize, out: &mut Vec<(u32, String)>) {
    for s in stmts {
        let (head, subs) = describe(s);
        out.push((s.line, format!("{}{}", "  ".repeat(depth), head)));
        for (label, body) in subs {
            if !label.is_empty() {
                out.push((s.line, format!("{}{}", "  ".repeat(depth), label)));
            }
            lines_of(&body, depth + 1, out);
        }
    }
}

/// Each sentence as the compiler read it, in the order of the source, with its line.
type Item = (String, u32, usize, Vec<(u32, String)>);

pub fn readings(prog: &[S], types: &Types, file: &str) -> (Vec<Item>, usize) {
    let or_main = |f: &str| if f.is_empty() { file.to_string() } else { f.to_string() };
    let mut items: Vec<Item> = Vec::new();
    for k in types.kinds().values() {
        if k.line == 0 || (k.fields.is_empty() && k.parent.is_empty()) {
            continue; // kinds of the standard library
        }
        let fields: Vec<String> = types
            .kind_fields(k)
            .iter()
            .map(|(f, t)| format!("{} ({})", k.field_display.get(f).cloned().unwrap_or_else(|| f.clone()), types.words(t)))
            .collect();
        let parent = if k.parent.is_empty() { String::new() } else { format!(", a kind of {}", k.parent) };
        let fields = if fields.is_empty() { "no fields".to_string() } else { fields.join(", ") };
        let n = items.len();
        items.push((or_main(&k.file), k.line, n, vec![(k.line, format!("the kind {}{}: {}.", k.name, parent, fields))]));
    }
    let mut seen = std::collections::HashSet::new();
    for s in prog {
        let mut out = Vec::new();
        let n = items.len();
        if let St::FuncDef(sig) = &s.k {
            let made = sig.dispatch.is_some() || sig.origin.as_ref().is_some_and(|o| o.dispatch.is_some());
            if made || !seen.insert((sig.file.clone(), sig.line)) {
                continue; // made by the compiler: a family's function, or a copy for other types
            }
            out.push((sig.line, format!("to {}:", sig.display)));
            lines_of(&sig.body.borrow(), 1, &mut out);
            items.push((or_main(&sig.file), sig.line, n, out));
        } else {
            lines_of(std::slice::from_ref(s), 0, &mut out);
            items.push((or_main(&s.file), s.line, n, out));
        }
    }
    let mut files: Vec<String> = Vec::new();
    for it in &items {
        if !files.contains(&it.0) {
            files.push(it.0.clone());
        }
    }
    let place = |f: &str| if f == file { -1 } else { files.iter().position(|x| x == f).unwrap() as i64 };
    items.sort_by_key(|it| (place(&it.0), it.1, it.2));
    (items, files.len())
}

pub fn explain(prog: &[S], types: &Types, file: &str) -> String {
    let (items, file_count) = readings(prog, types, file);
    let mut text = Vec::new();
    let mut last: Option<String> = None;
    for (f, _, _, out) in &items {
        if file_count > 1 && last.as_deref() != Some(f.as_str()) {
            text.push(format!("{}:", basename(f)));
            last = Some(f.clone());
        }
        for (line, w) in out {
            text.push(format!("{:4} | {}", line, w));
        }
    }
    if !types.settings.is_empty() {
        text.push(format!("Settings required: {}.", types.settings.join(", ")));
    }
    text.join("\n")
}
