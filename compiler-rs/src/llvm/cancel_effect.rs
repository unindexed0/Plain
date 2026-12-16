use std::collections::{HashMap, HashSet};
use std::rc::Rc;
use crate::core::*;
use crate::syntax::{EngError, Res};

#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
enum Effect { Pure, Unknown, Cancel } // Pure means cancellation-free only.
type Key = (String, String, String);

fn key(e: &E) -> Option<Key> {
    let v = e.var()?;
    Some((v.scope.clone(), v.func.clone(), v.name.clone()))
}

fn bindings(prog: &[S]) -> HashMap<Key, E> {
    let mut candidates = HashMap::new();
    let mut declarations = HashMap::new();
    for s in prog {
        let St::Assign { target, expr } = &s.k else { break };
        let Some(k) = key(target) else { break };
        if k.0 != "global" { break }
        match &expr.k {
            Ex::Lambda { captures, .. } if captures.iter().all(|(_, e)| e.var().is_some()) => {
                candidates.insert(k.clone(), expr.clone());
                declarations.insert(k, (s.clone(), target.clone()));
            }
            Ex::Num(_) => {}
            Ex::Background(work) if matches!(&work.k,
                Ex::Lambda { captures, body, .. } if captures.is_empty() && matches!(&body.k, Ex::Num(_))) => {}
            _ => break,
        }
    }
    let mut unsafe_uses = HashSet::new();
    fn visit(expr: &E, candidates: &HashMap<Key, E>, unsafe_uses: &mut HashSet<Key>) {
        if let Some(k) = key(expr).filter(|k| candidates.contains_key(k)) {
            unsafe_uses.insert(k);
        }
        if let Ex::Apply { func, args } = &expr.k {
            if key(func).is_some_and(|k| candidates.contains_key(&k)) {
                for arg in args { visit(arg, candidates, unsafe_uses); }
                return;
            }
        }
        for child in children(expr) { visit(&child, candidates, unsafe_uses); }
    }
    for s in walk(prog) {
        for expr in stmt_exprs(&s) {
            if key(&expr).and_then(|k| declarations.get(&k))
                .is_some_and(|(decl,target)| Rc::ptr_eq(decl,&s) && Rc::ptr_eq(target,&expr))
            { continue }
            visit(&expr, &candidates, &mut unsafe_uses);
        }
    }
    candidates.retain(|k,_| !unsafe_uses.contains(k));
    candidates
}

struct Analysis<'a>(&'a HashMap<Key, E>);
impl Analysis<'_> {
    fn expressions(&self, es: &[E], active: &mut HashSet<*const FuncSig>) -> Effect {
        es.iter().map(|e| self.expr(e, active)).max().unwrap_or(Effect::Pure)
    }
    fn statements(&self, body: &[S], active: &mut HashSet<*const FuncSig>) -> Effect {
        walk(body).iter().map(|s| self.expressions(&stmt_exprs(s), active)).max().unwrap_or(Effect::Pure)
    }
    fn signature(&self, sig: &Sig, active: &mut HashSet<*const FuncSig>) -> Effect {
        let k = Rc::as_ptr(sig);
        if !active.insert(k) { return Effect::Unknown }
        let mut effect = self.statements(&sig.body.borrow(), active);
        if let Some((_, variants, _)) = &sig.dispatch {
            for (variant, _) in variants { effect = effect.max(self.signature(variant, active)); }
        }
        active.remove(&k);
        effect
    }
    fn expr(&self, e: &E, active: &mut HashSet<*const FuncSig>) -> Effect {
        match &e.k {
            Ex::Builtin(n,_) if n=="cancel_pending" => Effect::Cancel,
            Ex::Call { func, args } => {
                let sig = func.borrow().clone();
                self.signature(&sig, active).max(self.expressions(args, active))
            }
            Ex::Apply { func, args } => {
                let known = if matches!(&func.k, Ex::Lambda { .. }) { Some(func) }
                            else { key(func).and_then(|k| self.0.get(&k)) };
                let effect = match known.map(|f| &f.k) {
                    Some(Ex::Lambda { body, .. }) => self.expr(body, active),
                    _ => Effect::Unknown,
                };
                effect.max(self.expr(func, active)).max(self.expressions(args, active))
            }
            Ex::Lambda { captures, .. } => captures.iter().map(|(_, outer)| self.expr(outer,active))
                .max().unwrap_or(Effect::Pure),
            Ex::Background(work) => match &work.k {
                Ex::Lambda { body,.. } => self.expr(work,active).max(self.expr(body,active)),
                _ => Effect::Unknown,
            },
            Ex::Parallel { .. } => Effect::Unknown,
            _ => self.expressions(&children(e),active),
        }
    }
}

pub(super) fn check(prog: &[S], file: &str) -> Res<()> {
    let stable = bindings(prog);
    let empty = HashMap::new();
    let roots: HashSet<_> = prog.iter().map(Rc::as_ptr).collect();
    for s in walk(prog) {
        let St::Try { body,.. } = &s.k else { continue };
        if !is_as_one(&s) { continue }
        let analysis = Analysis(if roots.contains(&Rc::as_ptr(&s)) { &stable } else { &empty });
        let message = match analysis.statements(&body.borrow(), &mut HashSet::new()) {
            Effect::Pure => continue,
            Effect::Unknown => "Cancellation effects could not be proven for this one change (preview).",
            Effect::Cancel => "Cancellation cannot be undone in one change.",
        };
        return Err(EngError::new(message, s.line, if s.file.is_empty() {file} else {&s.file}));
    }
    Ok(())
}
