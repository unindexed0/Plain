//! Proof of the bounded WASI scratch-region subset, over checked Core IR.
use crate::{core::*, syntax::{EngError, Res}, types::{Ty, Types}};

fn is_int(t: Ty) -> bool {
    matches!(t, Ty::C(c) if c.name == "Int")
}

fn scalar(x: &E, ts: &Types, stack: &mut Vec<String>) -> (bool, bool) {
    if !is_int(ts.of(x)) {
        return (false, false);
    }
    // Return (safe, allocates). Only inspected operations can execute between
    // region begin/end; neither references nor effects can escape.
    let mut group = |args: &[E]| {
        let mut result = (true, false);
        for a in args {
            let (ok, alloc) = scalar(a, ts, stack);
            result = (result.0 && ok, result.1 || alloc);
        }
        result
    };
    match &x.k {
        Ex::Num(_) => (true, false),
        Ex::Var(v) => (v.scope == "global" || v.scope == "local", false),
        Ex::Bin(op, a, b) if ["+", "-", "*"].contains(&op.as_str()) => group(&[a.clone(), b.clone()]),
        Ex::Builtin(name, args) if ["sum", "length"].contains(&name.as_str()) && args.len() == 1 => {
            match &args[0].k {
                Ex::ListLit(items) => (group(items).0, true),
                _ => (false, false),
            }
        }
        Ex::Call { func, args } => {
            let sig = func.borrow();
            if stack.contains(&sig.name) || stack.len() >= 32 || !sig.returns || sig.dispatch.is_some()
                || !sig.member_of.borrow().is_empty() || sig.part || sig.uses_bot.get()
            {
                return (false, false);
            }
            let body = sig.body.borrow();
            let [s] = body.as_slice() else { return (false, false) };
            let St::Return(Some(expr)) = &s.k else { return (false, false) };
            stack.push(sig.name.clone());
            let mut result = scalar(expr, ts, stack);
            for arg in args {
                let (ok, alloc) = scalar(arg, ts, stack);
                result = (result.0 && ok, result.1 || alloc);
            }
            stack.pop();
            result
        }
        _ => (false, false),
    }
}

fn statements(body: &[S], ts: &Types, observed: &mut bool, file: &str) -> Res<()> {
    for s in body {
        match &s.k {
            St::FuncDef(_) => continue, // Reachable functions are checked transitively at each call.
            St::Repeat { count, body } if scalar(count, ts, &mut vec![]) == (true, false) => {
                statements(&body.borrow(), ts, observed, file)?;
                continue;
            }
            St::Print(parts) if !parts.is_empty() => {
                let checked: Vec<_> = parts.iter().map(|p| scalar(p, ts, &mut vec![])).collect();
                if checked.iter().all(|p| p.0) {
                    *observed |= checked.iter().any(|p| p.1);
                    continue;
                }
            }
            St::Assign { target, expr } | St::AddTo { target, expr, .. }
                if target.var().is_some_and(|v| v.scope == "global") && is_int(ts.of(target))
                    && scalar(expr, ts, &mut vec![]) == (true, false) =>
            {
                if !matches!(&s.k, St::AddTo { kind, .. } if kind.borrow().as_str() != "num") {
                    continue;
                }
            }
            _ => {}
        }
        return Err(EngError::new(
            "WASI region memory needs closed whole-number calculations; only repeat, scalar set/add, and say with temporary number lists are supported.",
            s.line, if s.file.is_empty() { file } else { &s.file },
        ));
    }
    Ok(())
}

pub(super) fn enabled(prog: &[S], types: &Types, file: &str) -> Res<bool> {
    match std::env::var("PLAIN_WASI_MEMORY").as_deref() {
        Err(std::env::VarError::NotPresent) | Ok("stock") => return Ok(false),
        Ok("regions") => {}
        _ => return Err(EngError::new("Set PLAIN_WASI_MEMORY to stock or regions.", 0, file)),
    }
    let mut observed = false;
    statements(prog, types, &mut observed, file)?;
    if !observed {
        return Err(EngError::new("WASI region memory needs a printed whole-number result using a temporary number list.", 0, file));
    }
    Ok(true)
}
