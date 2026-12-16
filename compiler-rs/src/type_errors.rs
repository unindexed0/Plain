//! Recover only independently reproducible straight-line type conflicts.
use crate::{core::{E, Ex, S, St, Stmt}, parser, syntax::{self, EngError, Lexicon, SourceOrigin}, types};
use std::{collections::HashSet, rc::Rc};

const MAX_SOURCE: usize = 64 * 1024;
const MAX_STATEMENTS: usize = 128;
const MAX_PROBES: usize = 8;

fn variables(e: &E, out: &mut HashSet<String>) -> bool {
    match &e.k {
        Ex::Var(v) if v.scope == "global" => { out.insert(v.name.clone()); true }
        Ex::Num(_) | Ex::Dec(_) | Ex::Text(_) | Ex::BoolLit(_) | Ex::Nothing | Ex::Truth => true,
        Ex::Bin(_, a, b) | Ex::Cmp { left: a, right: b, .. } => variables(a, out) && variables(b, out),
        Ex::Concat(xs) | Ex::ListLit(xs) | Ex::Logic(_, xs) => xs.iter().all(|x| variables(x, out)),
        _ => false,
    }
}

fn names(stmt: &S) -> Option<HashSet<String>> {
    let mut names = HashSet::new();
    let valid = match &stmt.k {
        St::Assign { target, expr } => matches!(target.k, Ex::Var(_)) &&
            variables(target, &mut names) && variables(expr, &mut names),
        St::Print(parts) => parts.iter().all(|part| variables(part, &mut names)),
        _ => false,
    };
    valid.then_some(names)
}

fn components(prog: &[S]) -> Option<Vec<Vec<usize>>> {
    let mut groups: Vec<(HashSet<String>, Vec<usize>)> = Vec::new();
    for (i, stmt) in prog.iter().enumerate() {
        let mut used = names(stmt)?;
        let mut group = vec![i];
        let mut rest = Vec::new();
        for (old, indices) in groups {
            if used.is_disjoint(&old) {
                rest.push((old, indices));
            } else {
                used.extend(old);
                group.extend(indices);
            }
        }
        group.sort_unstable();
        rest.push((used, group));
        groups = rest;
    }
    Some(groups.into_iter().map(|(_, nodes)| nodes).collect())
}

fn physical_range(mapping: &[SourceOrigin], lines: &[&str]) -> Option<[u32; 4]> {
    let (sl, sc) = mapping.iter().flatten().next().copied()?;
    let (el, ec) = mapping.iter().flatten().last().copied()?;
    let start = lines.get((sl - 1) as usize)?.chars().take((sc - 1) as usize).map(char::len_utf16).sum::<usize>();
    let end = lines.get((el - 1) as usize)?.chars().take(ec as usize).map(char::len_utf16).sum::<usize>();
    Some([sl - 1, start as u32, el - 1, end as u32])
}

pub fn range_json([sl, sc, el, ec]: [u32; 4]) -> String {
    format!("{{\"start\": {{\"line\": {sl}, \"character\": {sc}}}, \"end\": {{\"line\": {el}, \"character\": {ec}}}}}")
}

pub fn recover(src: &str, file: &str, vocabulary: &str, strict: bool, first: &mut EngError) {
    if !first.more.is_empty() || first.file != file || first.line == 0 || src.len() > MAX_SOURCE { return }
    let Ok(physical) = syntax::split_sentences_with_origins(src, file) else { return };
    if physical.is_empty() || physical.len() > MAX_STATEMENTS { return }
    let parse = || parser::parse_program(src, file, &mut Lexicon::from_json(vocabulary), strict);
    let Ok((prog, funcs)) = parse() else { return };
    if !funcs.sigs.is_empty() || !funcs.constants.borrow().is_empty() ||
        !funcs.modules.edges.is_empty() || prog.len() != physical.len() ||
        prog.iter().zip(physical.iter()).any(|(s, (p, _))| s.file != file || s.line != p.line) {
        return;
    }
    let Some(mut groups) = components(&prog) else { return };
    groups.sort_by_key(|g| (!g.iter().any(|i| physical[*i].0.line == first.line), g[0]));
    let lines: Vec<&str> = src.split('\n').collect();
    let mut found = Vec::new();
    for indices in groups.iter().take(MAX_PROBES) {
        let Ok((fresh, defs)) = parse() else { return };
        let mut trial = Vec::new();
        for &i in indices {
            let kind = match &fresh[i].k {
                St::Assign { target, expr } => St::Assign { target: target.clone(), expr: expr.clone() },
                St::Print(parts) => St::Print(parts.clone()),
                _ => return,
            };
            trial.push(Rc::new(Stmt {line: i as u32 + 1, file: file.to_owned(), authored_if: None, k: kind}));
        }
        if let Err(mut e) = types::check(&mut trial, &defs) {
            let Some(index) = e.line.checked_sub(1).map(|i| i as usize) else { continue };
            if e.file != file || !e.more.is_empty() || !indices.contains(&index) { continue }
            e.line = physical[index].0.line;
            e.range = physical_range(&physical[index].1, &lines);
            found.push((index, e));
        }
    }
    found.sort_by_key(|(index, _)| *index);
    if let Some(primary) = found.iter().position(|(_, e)| e.line == first.line && e.message == first.message) {
        first.range = found.remove(primary).1.range;
        first.more = found.into_iter().map(|(_, error)| error).collect();
    }
}
