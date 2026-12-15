//! Strict field receiver checks, after type inference. Mirrors plainc/presence.py.
use crate::core::{english, stmt_exprs, walk_expr, Ex, St, E, S};
use crate::syntax::{EngError, Res};
use std::collections::HashSet;

type Facts = HashSet<Vec<String>>;

fn path(e: &E) -> Option<Vec<String>> {
    match &e.k {
        Ex::Var(v) => Some(vec![v.scope.clone(), v.func.clone(), v.name.clone()]),
        Ex::Field { obj, field, .. } => {
            let mut base = path(obj)?;
            base.push(field.clone());
            Some(base)
        }
        _ => None,
    }
}

pub fn check(body: &[S]) -> Res<()> {
    block(body, Facts::new()).map(|_| ())
}

fn block(body: &[S], mut known: Facts) -> Res<Facts> {
    for s in body {
        if let St::FuncDef(sig) = &s.k {
            check(&sig.body.borrow())?;
            continue;
        }
        let mut nodes = Vec::new();
        for expr in stmt_exprs(s) {
            walk_expr(&expr, &mut nodes);
        }
        // Calls, delayed evaluation and repeated conditions may observe a different state.
        if matches!(s.k, St::While { .. } | St::Handler { .. } | St::Sort { .. })
            || nodes.iter().any(|e| !matches!(e.k, Ex::Var(_) | Ex::Field { .. } | Ex::New(..)
                | Ex::Nothing | Ex::Num(_) | Ex::Dec(_) | Ex::Text(_) | Ex::BoolLit(_) | Ex::Bin(..)
                | Ex::Cmp { .. } | Ex::Logic(..) | Ex::Concat(_) | Ex::ListLit(_)))
        {
            known.clear();
        }
        for e in nodes {
            if let Ex::Field { obj, .. } = &e.k {
                if !matches!(obj.k, Ex::New(..)) && !path(obj).is_some_and(|p| known.contains(&p)) {
                    return Err(EngError::new(
                        format!("\"{}\" may be nothing. Check it before reading or writing a field.", english(obj, true)),
                        s.line, &s.file));
                }
            }
        }
        match &s.k {
            St::If { cond, then, else_ } => {
                let (mut yes, mut no) = (known.clone(), known);
                if let Ex::Cmp { op, left, right, .. } = &cond.k {
                    if matches!(right.k, Ex::Nothing) && (op == "!=" || op == "==") {
                        if let Some(key) = path(left) {
                            let branch = if op == "!=" { &mut yes } else { &mut no };
                            branch.insert(key);
                        }
                    }
                }
                let yes = block(&then.borrow(), yes)?;
                let no = block(else_.borrow().as_deref().unwrap_or_default(), no)?;
                known = yes.intersection(&no).cloned().collect();
            }
            St::Assign { target, expr } if matches!(target.k, Ex::Var(_)) => {
                let key = path(target).unwrap();
                let present = matches!(expr.k, Ex::New(..)) || path(expr).is_some_and(|p| known.contains(&p));
                known.retain(|p| !p.starts_with(&key));
                if present {
                    known.insert(key);
                }
            }
            // A write through any alias invalidates all field paths.
            St::Assign { target, .. } if matches!(target.k, Ex::Field { .. }) => known.retain(|p| p.len() == 3),
            St::Print(_) => {}
            _ => {
                for nested in s.bodies() {
                    check(&nested)?;
                }
                known.clear();
            }
        }
    }
    Ok(known)
}
