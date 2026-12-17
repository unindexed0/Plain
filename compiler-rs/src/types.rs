//! Type inference: type variables, unification and a few deferred decisions. Mirrors plainc/types.py.
//!
//! Nobody writes types in Plain. Every value gets a type variable; sentences add equations between
//! them. Some decisions wait until more is known ("add X to Y" depends on whether Y is a number, a
//! list or a text), so they are kept as deferred constraints and solved in rounds.

use std::cell::{Cell, RefCell};
use std::collections::{BTreeSet, HashMap, HashSet};
use std::rc::Rc;

use indexmap::IndexMap;

use crate::core::*;
use crate::parser::Funcs;
use crate::syntax::{EngError, Res};

#[derive(Debug)]
pub struct Con {
    pub name: String,
    pub args: Vec<Ty>,
}

#[derive(Clone, Debug)]
pub enum Ty {
    V(usize),
    C(Rc<Con>),
}

impl Ty {
    /// A known type's constructor; panics on a variable (only for fully known types).
    pub fn c(&self) -> &Con {
        match self {
            Ty::C(c) => c,
            Ty::V(_) => panic!("type variable where a known type was expected"),
        }
    }
    pub fn name(&self) -> &str {
        &self.c().name
    }
    pub fn arg(&self, i: usize) -> &Ty {
        &self.c().args[i]
    }
}

fn mk(name: &str, args: Vec<Ty>) -> Ty {
    Ty::C(Rc::new(Con { name: name.to_string(), args }))
}
pub fn int() -> Ty {
    mk("Int", vec![])
}
pub fn float() -> Ty {
    mk("Float", vec![])
}
/// An exact number: "0.1 exactly".
pub fn ratio_t() -> Ty {
    mk("Ratio", vec![])
}
pub fn text_t() -> Ty {
    mk("Text", vec![])
}
pub fn boolean() -> Ty {
    mk("Bool", vec![])
}
fn nothing_t() -> Ty {
    mk("Nothing", vec![])
}
/// A value or nothing: "a phone (text or nothing)".
pub fn maybe_t(t: Ty) -> Ty {
    mk("Maybe", vec![t])
}

const MAYBE_HINT: &str = " A value that may be nothing is used with \"defaulting to\": the phone of ana defaulting to \"none\".";

/// Messages about a value that may be nothing say how to use it (plainc has the same rule).
fn maybe_hint(msg: String) -> String {
    if msg.contains(" or nothing") && !msg.contains("defaulting to") && !msg.contains("\"... or nothing\"") && !msg.contains("can't become") {
        msg + MAYBE_HINT
    } else {
        msg
    }
}

fn list_t(t: Ty) -> Ty {
    mk("List", vec![t])
}
fn map_t(k: Ty, v: Ty) -> Ty {
    mk("Map", vec![k, v])
}
/// A function value: what it gives back, then the values it takes.
/// Background work that gives result.
fn job_t(result: Ty) -> Ty {
    mk("Job", vec![result])
}

fn fn_t(ret: Ty, params: Vec<Ty>) -> Ty {
    let mut args = vec![ret];
    args.extend(params);
    mk("Function", args)
}
fn money_t(cur: &str) -> Ty {
    mk(&format!("Money:{}", cur), vec![])
}
fn exact_t(cur: &str) -> Ty {
    mk(&format!("Exact:{}", cur), vec![])
}
fn moneyish(c: &Con) -> bool {
    c.name.starts_with("Money:") || c.name.starts_with("Exact:")
}

/// A written decimal as an exact fraction, from its shortest spelling (like Python's Decimal(repr(x))).
pub fn decimal_parts(x: f64) -> (i128, i32) {
    let s = crate::pyfmt::float_repr(x);
    let (mant, exp) = match s.find('e') {
        Some(i) => (&s[..i], s[i + 1..].parse::<i32>().unwrap_or(0)),
        None => (&s[..], 0),
    };
    let (neg, mant) = if let Some(m) = mant.strip_prefix('-') { (true, m) } else { (false, mant) };
    let (int, frac) = match mant.find('.') {
        Some(i) => (&mant[..i], &mant[i + 1..]),
        None => (mant, ""),
    };
    let digits: i128 = format!("{}{}", int, frac).parse().unwrap_or(0);
    (if neg { -digits } else { digits }, frac.len() as i32 - exp)
}

/// The cents in a written amount like 19.99, or None if it has more places than the currency.
fn cents_of(x: f64, digits: u32) -> Option<i64> {
    let (m, scale) = decimal_parts(x);
    let shift = digits as i32 - scale;
    if shift >= 0 {
        return Some((m * 10i128.pow(shift as u32)) as i64);
    }
    let p = 10i128.pow((-shift) as u32);
    if m % p == 0 {
        Some((m / p) as i64)
    } else {
        None
    }
}

const UNROUNDED: &str = "This amount of money still has to be rounded to whole {unit}: add \"rounded\", \"rounded up\" or \"rounded down\" after it, for example: (the price * 0.9) rounded.";

pub fn kind_con(k: &KindInfo) -> Ty {
    mk(&format!("Kind:{}", k.name), vec![])
}

fn numeric_name(n: &str) -> bool {
    n == "Int" || n == "Float"
}

#[derive(Default, Clone)]
struct TVar {
    r: Option<Ty>,
    int: bool, // number kinds that flowed in before the type was known
    float: bool,
    ratio: bool,
    kinds: std::collections::BTreeSet<String>, // kinds of things that flowed in before the type was known
}

struct Clash;

type Msg = Rc<dyn Fn(&Checker) -> String>;
type Msg2 = Rc<dyn Fn(&Checker, &Ty, &Ty) -> String>;
type Step = Box<dyn FnMut(&mut Checker, bool) -> Res<bool>>;

fn m(s: &str) -> Msg {
    let s = s.to_string();
    Rc::new(move |_| s.clone())
}

struct Constraint {
    id: u64,
    step: Option<Step>,
    line: u32,
    file: String,
    weak: bool, // its fallback is only a guess: use it after every other decision
    done: bool, // solved; taken out of the list at the end of the round
}

/// What every checker of one program reads and never changes, shared between the scratch checkers.
#[derive(Clone)]
struct Shared {
    sigs: Rc<Vec<Sig>>,
    kinds: Rc<IndexMap<String, Kind>>,
    parent: Rc<HashMap<String, String>>,
    currencies: Rc<IndexMap<String, (String, u32)>>,
}

impl Shared {
    fn of(funcs: &Funcs) -> Shared {
        let kinds = funcs.kinds.by_name.clone();
        let children: HashSet<String> = kinds.values().filter(|k| !k.parent.is_empty()).map(|k| k.parent.clone()).collect();
        let mut parent = HashMap::new();
        for k in kinds.values() {
            if !k.parent.is_empty() || children.contains(&k.name) {
                parent.insert(k.name.clone(), k.parent.clone());
            }
        }
        Shared { sigs: Rc::new(funcs.sigs.clone()), kinds: Rc::new(kinds), parent: Rc::new(parent), currencies: Rc::new(funcs.currencies.clone()) }
    }
}

#[derive(Clone, Debug, Eq, PartialEq)]
enum RecipeOp { Mirror, Divide(i64) }

#[derive(Clone, Debug, Eq, PartialEq)]
struct Recipe {
    file: String,
    line: u32,
    binder: String,
    op: RecipeOp,
}

type RecipeKey = (String, u32, String);
type IssuedRecipes = HashMap<RecipeKey, (String, Recipe)>;

#[derive(Clone)]
struct RecipeReplay {
    issued: Rc<IssuedRecipes>,
    sources: Rc<IndexMap<String, String>>,
    trace: Rc<std::cell::RefCell<Vec<String>>>,
}

fn recipe_key(sig: &Sig) -> RecipeKey {
    let root = sig.origin.as_ref().unwrap_or(sig);
    (root.file.clone(), root.line, format!("{:?}", root.pattern))
}

fn describe_recipe(sig: &Sig) -> Option<Recipe> {
    if !sig.returns || sig.params.len() != 1 || !sig.param_kinds.is_empty()
        || sig.dispatch.is_some() || !sig.member_of.borrow().is_empty() || sig.adjective || sig.part {
        return None;
    }
    let body = sig.body.borrow();
    let [stmt] = body.as_slice() else { return None };
    let St::Return(Some(expr)) = &stmt.k else { return None };
    let (var, op) = match &expr.k {
        Ex::Var(_) => (expr, RecipeOp::Mirror),
        Ex::Bin(op, a, b) if op == "/" => {
            let Ex::Num(n) = &b.k else { return None };
            (a, RecipeOp::Divide(*n))
        }
        _ => return None,
    };
    let Ex::Var(var) = &var.k else { return None };
    if var.scope != "local" || var.func != sig.name || var.name != sig.params[0] {
        return None;
    }
    Some(Recipe { file: stmt.file.clone(), line: stmt.line, binder: var.name.clone(), op })
}

#[cfg(test)]
fn issue_recipes(funcs: &Funcs) -> Rc<IssuedRecipes> {
    let mut result = HashMap::new();
    let mut ambiguous = HashSet::new();
    if let Some(sources) = &funcs.modules.recipe_sources {
        for sig in &funcs.sigs {
            let key = recipe_key(sig);
            if funcs.modules.declarations.contains_key(&sig.file) {
                if let (Some(source), Some(recipe)) = (sources.get(&sig.file), describe_recipe(sig)) {
                    if result.insert(key.clone(), (source.clone(), recipe)).is_some() {
                        ambiguous.insert(key);
                    }
                }
            }
        }
    }
    result.retain(|k, _| !ambiguous.contains(k));
    Rc::new(result)
}

pub struct Checker {
    recipe_replay: Option<RecipeReplay>,
    sealed: Option<Rc<HashMap<String, Ty>>>,
    requirements: HashMap<String, (String, String, bool)>,
    contracts: HashMap<String, String>,
    sigs: Rc<Vec<Sig>>,
    lazy: bool, // a scratch check of one function: types of kinds and functions are made when first used
    pub kinds: Rc<IndexMap<String, Kind>>,
    tv: Vec<TVar>,
    vars: IndexMap<(String, String, String), Ty>, // (scope, func, name) -> type
    kind_fields: IndexMap<String, IndexMap<String, Ty>>,
    params: HashMap<String, Vec<Ty>>,
    ret: HashMap<String, Ty>,
    generic: HashSet<String>, // functions checked again for every use, with that use's types
    active: HashMap<String, Sig>, // generic function -> the copy being checked (for recursion)
    instances: Vec<Sig>,
    deferred: Vec<Constraint>,
    next_constraint: u64,
    line: u32,
    file: String,
    func: Option<Sig>,
    in_handler: bool,
    site: bool,
    socket_console: bool,
    has_buffers: bool,
    in_job: bool, // every 5 minutes, …: no visitor, no request
    loops: u32,
    direct_bot: HashSet<String>,
    calls: Vec<(Option<String>, Sig, u8, u32, String)>, // where called: 0 outside rules, 1 in a rule, 2 in a job
    persist: Option<S>,
    handlers: bool,
    types: HashMap<usize, Ty>, // expression id -> type
    parent: Rc<HashMap<String, String>>, // kind -> its parent ("" for none), for kinds with a parent or children
    parallel: Vec<(E, u32, String)>,  // work done at the same time, checked once types are known
    pub currencies: Rc<IndexMap<String, (String, u32)>>,
    pub money: HashMap<usize, String>, // arithmetic with money: expression id -> money | exact | ratio
}

/// 'add a new shard with … merkleRoot "0x" and then n to shards' joins the new shard with text; the writer likely
/// meant the text for the last field.
fn joined_in_fields(e: &E) -> String {
    if let Ex::Concat(parts) = &e.k {
        if let Some(Ex::New(kind, inits)) = parts.first().map(|p| &p.k) {
            if let Some((key, value)) = inits.last() {
                let field = kind.field_display.get(key).cloned().unwrap_or_else(|| key.clone());
                return format!(
                    " \"and then\" joins everything before it, the new {} too. To join text for the {}, put brackets around it: {} ({} and then ...).",
                    kind.display,
                    field,
                    field,
                    en(value)
                );
            }
        }
    }
    String::new()
}

impl Checker {
    fn create(funcs: &Funcs, generic: HashSet<String>) -> Checker {
        Checker::make(&Shared::of(funcs), generic, false)
    }

    fn make(shared: &Shared, generic: HashSet<String>, lazy: bool) -> Checker {
        let kinds = shared.kinds.clone();
        let mut c = Checker {
            recipe_replay: None,
            sealed: None,
            requirements: HashMap::new(),
            contracts: HashMap::new(),
            sigs: shared.sigs.clone(),
            lazy,
            kinds: kinds.clone(),
            tv: Vec::new(),
            vars: IndexMap::new(),
            kind_fields: IndexMap::new(),
            params: HashMap::new(),
            ret: HashMap::new(),
            generic,
            active: HashMap::new(),
            instances: Vec::new(),
            deferred: Vec::new(),
            next_constraint: 0,
            line: 0,
            file: String::new(),
            func: None,
            in_handler: false,
            site: true,
            socket_console: true,
            has_buffers: false,
            in_job: false,
            loops: 0,
            direct_bot: HashSet::new(),
            calls: Vec::new(),
            persist: None,
            handlers: false,
            types: HashMap::new(),
            parent: shared.parent.clone(),
            parallel: Vec::new(),
            currencies: shared.currencies.clone(),
            money: HashMap::new(),
        };
        if lazy {
            return c;
        }
        for k in kinds.values() {
            let fields: IndexMap<String, Ty> = k.fields.iter().map(|f| (f.clone(), c.new())).collect();
            c.kind_fields.insert(k.name.clone(), fields);
        }
        if let Some(fields) = c.kind_fields.get("moment").cloned() {
            for (f, t) in fields {
                let _ = c.unify(&t, &if f == "weekday" { text_t() } else { int() });
            }
        }
        for k in kinds.values() {
            for (f, spec) in k.field_specs.borrow().iter() {
                let t = c.kind_fields[&k.name][f].clone();
                let s = c.from_spec(spec);
                let _ = c.unify(&t, &s);
            }
        }
        for k in kinds.values() {
            if !k.parent.is_empty() {
                for f in kinds[&k.parent].fields.clone() {
                    let (a, b) = (c.kind_fields[&k.name][&f].clone(), c.kind_fields[&k.parent][&f].clone());
                    let _ = c.unify(&a, &b);
                }
            }
        }
        for sig in shared.sigs.iter() {
            c.signature(&sig);
        }
        c
    }

    /// In a lazy checker, the types of a kind's fields, made when first needed.
    fn ensure_kind(&mut self, name: &str) {
        if !self.lazy || self.kind_fields.contains_key(name) {
            return;
        }
        let k = self.kinds[name].clone();
        let fields: IndexMap<String, Ty> = k.fields.iter().map(|f| (f.clone(), self.new())).collect();
        self.kind_fields.insert(name.to_string(), fields.clone());
        if name == "moment" {
            for (f, t) in &fields {
                let _ = self.unify(t, &if f == "weekday" { text_t() } else { int() });
            }
        }
        for (f, spec) in k.field_specs.borrow().iter() {
            let sp = self.from_spec(spec);
            let _ = self.unify(&fields[f], &sp);
        }
        if !k.parent.is_empty() {
            self.ensure_kind(&k.parent);
            for f in self.kinds[&k.parent].fields.clone() {
                let b = self.kind_fields[&k.parent][&f].clone();
                let _ = self.unify(&fields[&f], &b);
            }
        }
    }

    /// In a lazy checker, the types of a function's values, made when first needed.
    fn ensure_sig(&mut self, name: &str) {
        if !self.lazy || self.params.contains_key(name) {
            return;
        }
        if let Some(sig) = self.sigs.iter().find(|s| s.name == name).cloned() {
            self.signature(&sig);
        }
    }

    fn signature(&mut self, sig: &Sig) {
        let ps: Vec<Ty> = sig.params.iter().map(|_| self.new()).collect();
        let r = if sig.returns { self.new() } else { nothing_t() };
        for (name, t) in sig.params.iter().zip(ps.iter()) {
            if let Some(k) = sig.param_kinds.get(name) {
                let _ = self.unify(t, &kind_con(k));
            }
        }
        self.params.insert(sig.name.clone(), ps);
        self.ret.insert(sig.name.clone(), r);
    }

    // ── kinds of kinds ──

    /// A kind of thing that has a parent or children: a value of it may stand where its parent is expected.
    fn is_hier(&self, c: &Con) -> bool {
        c.name.strip_prefix("Kind:").is_some_and(|k| self.parent.contains_key(k))
    }

    /// Kind a is kind b or a kind of it.
    fn sub_name(&self, a: &str, b: &str) -> bool {
        let mut a = a.to_string();
        while !a.is_empty() {
            if a == b {
                return true;
            }
            a = self.parent.get(&a).cloned().unwrap_or_default();
        }
        false
    }

    fn sub_kind(&self, s: &Con, d: &Con) -> bool {
        self.is_hier(s) && self.is_hier(d) && self.sub_name(&s.name[5..], &d.name[5..])
    }

    /// The closest kind all of these are kinds of.
    fn common_kind(&self, names: &[String]) -> Option<String> {
        let mut first = names[0].clone();
        while !first.is_empty() {
            if names.iter().all(|n| self.sub_name(n, &first)) {
                return Some(first);
            }
            first = self.parent.get(&first).cloned().unwrap_or_default();
        }
        None
    }

    fn cands_fit(&self, tv: &TVar, c: &Con) -> bool {
        if !tv.kinds.is_empty() {
            return !tv.int && !tv.float && !tv.ratio && c.name.starts_with("Kind:") && tv.kinds.iter().all(|k| self.sub_name(k, &c.name[5..]));
        }
        if c.name == "Ratio" {
            return !tv.float;
        }
        numeric_name(&c.name) && !(tv.float && c.name == "Int") && !tv.ratio
    }

    /// The type a value takes from what flowed into it: Float over Int, the common kind of things.
    fn settle_cands(&self, tv: &TVar) -> Option<Ty> {
        if !tv.kinds.is_empty() {
            if tv.int || tv.float || tv.ratio {
                return None;
            }
            let names: Vec<String> = tv.kinds.iter().cloned().collect();
            return self.common_kind(&names).map(|k| mk(&format!("Kind:{}", k), vec![]));
        }
        if tv.ratio {
            return if tv.float { None } else { Some(ratio_t()) };
        }
        Some(if tv.float { float() } else { int() })
    }

    fn has_cands(tv: &TVar) -> bool {
        tv.int || tv.float || tv.ratio || !tv.kinds.is_empty()
    }

    // ── type variables ──

    fn new(&mut self) -> Ty {
        self.tv.push(TVar::default());
        Ty::V(self.tv.len() - 1)
    }

    fn prune(&self, t: &Ty) -> Ty {
        let mut t = t.clone();
        while let Ty::V(i) = t {
            match &self.tv[i].r {
                Some(r) => t = r.clone(),
                None => break,
            }
        }
        t
    }

    pub fn deep(&self, t: &Ty) -> Ty {
        match self.prune(t) {
            Ty::V(_) => int(),
            Ty::C(c) => {
                if c.args.is_empty() {
                    Ty::C(c)
                } else {
                    mk(&c.name, c.args.iter().map(|a| self.deep(a)).collect())
                }
            }
        }
    }

    fn con(&self, t: &Ty) -> Option<Rc<Con>> {
        match self.prune(t) {
            Ty::C(c) => Some(c),
            Ty::V(_) => None,
        }
    }

    fn is_name(&self, t: &Ty, name: &str) -> bool {
        self.con(t).is_some_and(|c| c.name == name)
    }

    fn has_tvar(&self, t: &Ty) -> bool {
        match self.prune(t) {
            Ty::V(_) => true,
            Ty::C(c) => c.args.iter().any(|a| self.has_tvar(a)),
        }
    }

    fn occurs(&self, v: usize, t: &Ty) -> bool {
        match self.prune(t) {
            Ty::V(i) => i == v,
            Ty::C(c) => c.args.iter().any(|a| self.occurs(v, a)),
        }
    }

    fn unify(&mut self, a: &Ty, b: &Ty) -> Result<(), Clash> {
        let (mut a, mut b) = (self.prune(a), self.prune(b));
        match (&a, &b) {
            (Ty::V(x), Ty::V(y)) if x == y => return Ok(()),
            (Ty::C(x), Ty::C(y)) if Rc::ptr_eq(x, y) => return Ok(()),
            _ => {}
        }
        if matches!(b, Ty::V(_)) && !matches!(a, Ty::V(_)) {
            std::mem::swap(&mut a, &mut b);
        }
        if let Ty::V(av) = a {
            if self.occurs(av, &b) {
                return Err(Clash);
            }
            match &b {
                Ty::V(bv) => {
                    let (i, f, q) = (self.tv[av].int, self.tv[av].float, self.tv[av].ratio);
                    let ks = self.tv[av].kinds.clone();
                    self.tv[*bv].int |= i;
                    self.tv[*bv].float |= f;
                    self.tv[*bv].ratio |= q;
                    self.tv[*bv].kinds.extend(ks);
                }
                Ty::C(c) => {
                    let tv = &self.tv[av];
                    if Self::has_cands(tv) && !self.cands_fit(tv, c) {
                        return Err(Clash);
                    }
                }
            }
            self.tv[av].r = Some(b);
            return Ok(());
        }
        let (ca, cb) = (a.c(), b.c());
        if ca.name != cb.name || ca.args.len() != cb.args.len() {
            return Err(Clash);
        }
        let pairs: Vec<(Ty, Ty)> = ca.args.iter().cloned().zip(cb.args.iter().cloned()).collect();
        for (x, y) in pairs {
            self.unify(&x, &y)?;
        }
        Ok(())
    }

    pub fn words(&self, t: &Ty, plural: bool) -> String {
        let c = match self.prune(t) {
            Ty::V(i) => {
                let tv = &self.tv[i];
                if Self::has_cands(tv) {
                    if let Some(t) = self.settle_cands(tv) {
                        return self.words(&t, plural);
                    }
                }
                return if plural { "things".into() } else { "something".into() };
            }
            Ty::C(c) => c,
        };
        let p = |a: &str, b: &str| if plural { a.to_string() } else { b.to_string() };
        match c.name.as_str() {
            "ByteBuffer" => p("byte buffers", "a byte buffer"),
            "Int" => p("whole numbers", "a whole number"),
            "Float" => p("decimal numbers", "a decimal number"),
            "Ratio" => p("exact numbers", "an exact number"),
            "Text" => p("texts", "text"),
            "Bool" => p("yes/no values", "a yes/no value"),
            "Nothing" => "nothing".into(),
            "Maybe" => format!("{} or nothing", self.words(&c.args[0], plural)),
            n if n.starts_with("Kind:") => {
                if plural {
                    format!("{}s", &n[5..])
                } else {
                    format!("a {}", &n[5..])
                }
            }
            "List" => {
                if plural {
                    "lists".into()
                } else {
                    format!("a list of {}", self.words(&c.args[0], true))
                }
            }
            n if n.starts_with("Money:") => {
                let name = &self.currencies[&n[6..]].0;
                if plural {
                    format!("amounts in {}", name)
                } else {
                    format!("an amount in {}", name)
                }
            }
            n if n.starts_with("Exact:") => {
                let name = &self.currencies[&n[6..]].0;
                if plural {
                    format!("amounts in {} that still have to be rounded", name)
                } else {
                    format!("an amount in {} that still has to be rounded", name)
                }
            }
            "Job" => if plural { "background jobs".into() } else { "background work".into() },
            "Function" => {
                let n = c.args.len() - 1;
                if plural {
                    "functions".into()
                } else if n == 1 {
                    "a function of one value".into()
                } else {
                    format!("a function of {} values", n)
                }
            }
            _ => {
                if plural {
                    "tables".into()
                } else {
                    format!("a table from {} to {}", self.words(&c.args[0], true), self.words(&c.args[1], true))
                }
            }
        }
    }

    fn wc(&self, c: &Con, plural: bool) -> String {
        self.words(&Ty::C(Rc::new(Con { name: c.name.clone(), args: c.args.clone() })), plural)
    }

    // ── helpers ──

    fn fail<T>(&self, msg: impl Into<String>) -> Res<T> {
        Err(EngError::new(maybe_hint(msg.into()), self.line, &self.file))
    }

    fn eq(&mut self, a: &Ty, b: &Ty, msg: Msg) -> Res<()> {
        match self.unify(a, b) {
            Ok(()) => Ok(()),
            Err(Clash) => self.fail(msg(self)),
        }
    }

    fn defer(&mut self, step: Step, weak: bool) {
        self.next_constraint += 1;
        self.deferred.push(Constraint { id: self.next_constraint, step: Some(step), line: self.line, file: self.file.clone(), weak, done: false });
    }

    fn var_type(&mut self, v: &VarRef) -> Ty {
        let key = (v.scope.clone(), v.func.clone(), v.name.clone());
        if let Some(t) = self.vars.get(&key) {
            return t.clone();
        }
        let t = self.new();
        self.vars.insert(key, t.clone());
        t
    }

    /// A value of type src is stored where dst is expected. Int may go into Float.
    fn flow(&mut self, src: Ty, dst: Ty, what: Msg2) -> Res<()> {
        fn step(c: &mut Checker, src: &Ty, dst: &Ty, what: &Msg2, fin: bool) -> Res<bool> {
            let (s, d) = (c.prune(src), c.prune(dst));
            if let Ty::C(sc) = &s {
                if sc.name.starts_with("Exact:") {
                    return c.fail(c.unrounded(sc));
                }
            }
            let msg = |s: Ty, d: Ty, w: Msg2| -> Msg { Rc::new(move |c: &Checker| w(c, &s, &d)) };
            match (&s, &d) {
                (Ty::C(sc), Ty::C(dc)) if dc.name == "Maybe" && sc.name != "Maybe" => {
                    // a value goes where it may also be nothing
                    let (w, d2) = (what.clone(), d.clone());
                    let inner = dc.args[0].clone();
                    c.flow(s.clone(), inner, Rc::new(move |c: &Checker, a: &Ty, _b: &Ty| w(c, a, &d2)))?;
                    Ok(true)
                }
                (Ty::C(sc), Ty::C(dc)) => {
                    if !(sc.name == "Int" && (dc.name == "Float" || dc.name == "Ratio")) && !c.sub_kind(sc, dc) {
                        c.eq(&s, &d, msg(s.clone(), d.clone(), what.clone()))?;
                    }
                    Ok(true)
                }
                (Ty::C(sc), Ty::V(dv)) => {
                    if numeric_name(&sc.name) || sc.name == "Ratio" {
                        let other = if sc.name == "Float" { "Ratio" } else { "Float" };
                        let clash = (sc.name == "Float" && c.tv[*dv].ratio) || (sc.name == "Ratio" && c.tv[*dv].float);
                        if clash {
                            let w = what(c, &s, &mk(other, vec![]));
                            return c.fail(w);
                        }
                        match sc.name.as_str() {
                            "Int" => c.tv[*dv].int = true,
                            "Float" => c.tv[*dv].float = true,
                            _ => c.tv[*dv].ratio = true,
                        }
                    } else if c.is_hier(sc) {
                        c.tv[*dv].kinds.insert(sc.name[5..].to_string());
                    } else {
                        c.eq(&d, &s, msg(s.clone(), d.clone(), what.clone()))?;
                    }
                    Ok(true)
                }
                (Ty::V(_), Ty::C(dc)) => {
                    if (dc.name == "Float" || dc.name == "Ratio" || c.is_hier(dc)) && !fin {
                        return Ok(false);
                    }
                    if dc.name != "Float" && dc.name != "Ratio" {
                        c.eq(&s, &d, msg(s.clone(), d.clone(), what.clone()))?;
                    }
                    Ok(true)
                }
                _ => {
                    if fin {
                        c.eq(&s, &d, msg(s.clone(), d.clone(), what.clone()))?;
                        return Ok(true);
                    }
                    if let (Ty::V(sv), Ty::V(dv)) = (&s, &d) {
                        let ks = c.tv[*sv].kinds.clone(); // numbers and kinds that reach src reach dst too
                        let (i, f, q) = (c.tv[*sv].int, c.tv[*sv].float, c.tv[*sv].ratio);
                        c.tv[*dv].kinds.extend(ks);
                        c.tv[*dv].int |= i;
                        c.tv[*dv].float |= f;
                        c.tv[*dv].ratio |= q;
                    }
                    Ok(false)
                }
            }
        }
        if !step(self, &src, &dst, &what, false)? {
            self.defer(Box::new(move |c, fin| step(c, &src, &dst, &what, fin)), false);
        }
        Ok(())
    }

    fn unrounded(&self, c: &Con) -> String {
        let unit = if self.currencies[&c.name[6..]].1 == 0 { "yen" } else { "cents" };
        UNROUNDED.replace("{unit}", unit)
    }

    /// Money must be rounded before it is printed, compared, glued or kept.
    fn rounded(&mut self, t: Ty) -> Res<()> {
        self.when_known(
            t,
            |c, k| if k.name.starts_with("Exact:") { c.fail(c.unrounded(&k)) } else { Ok(()) },
            Some(Box::new(|_| Ok(()))),
            false,
        )
    }

    fn is_money_t(&self, t: &Ty) -> bool {
        self.con(t).is_some_and(|c| moneyish(&c))
    }

    /// Money keeps whole cents: money plus money, money times a whole number. Anything that can give part of
    /// a cent (times a decimal, divided by a number) is exact money that must be rounded before use.
    fn money_arith(&mut self, e: &E, a: Rc<Con>, b: Rc<Con>, res: &Ty) -> Res<()> {
        let (ma, mb) = (moneyish(&a), moneyish(&b));
        let cur = if ma { a.name[6..].to_string() } else { b.name[6..].to_string() };
        let name = self.currencies[&cur].0.clone();
        let (op, left, right) = match &e.k {
            Ex::Bin(op, l, r) => (op.clone(), l.clone(), r.clone()),
            _ => unreachable!(),
        };
        if ma && mb && a.name[6..] != b.name[6..] {
            return self.fail(format!(
                "\"{}\" mixes {} and {}. Work with one currency.",
                en(e),
                self.wc(&a, true),
                self.wc(&b, true)
            ));
        }
        let exact = a.name.starts_with("Exact:") || b.name.starts_with("Exact:");
        let kind;
        if op == "+" || op == "-" {
            if !(ma && mb) {
                let plain = if ma { &right } else { &left };
                return self.fail(format!(
                    "Only money can be added to money. Write the amount with its currency: {} {}.",
                    english(plain, false),
                    name
                ));
            }
            kind = if exact { "exact" } else { "money" };
        } else if op == "*" {
            if ma && mb {
                return self.fail(format!("\"{}\" multiplies money by money. Multiply money by a number.", en(e)));
            }
            let other = if ma { &b } else { &a };
            if !numeric_name(&other.name) {
                return self.fail(format!("Money can only be multiplied by a number, and \"{}\" uses {}.", en(e), self.wc(other, false)));
            }
            kind = if exact || other.name == "Float" { "exact" } else { "money" };
        } else if op == "/" {
            if mb && !ma {
                return self.fail(format!("A number can't be divided by money, in \"{}\".", en(e)));
            }
            if ma && mb {
                if exact {
                    return self.fail(self.unrounded(&a));
                }
                kind = "ratio";
            } else if numeric_name(&b.name) {
                kind = "exact";
            } else {
                return self.fail(format!("Money can only be divided by a number or by money, and \"{}\" uses {}.", en(e), self.wc(&b, false)));
            }
        } else {
            let word = if op == "%" { "mod" } else { "to the power of" };
            return self.fail(format!("\"{}\" doesn't work with money, in \"{}\".", word, en(e)));
        }
        self.money.insert(e.id, kind.to_string());
        let t = match kind {
            "ratio" => float(),
            "exact" => exact_t(&cur),
            _ => money_t(&cur),
        };
        self.eq(res, &t, m(""))
    }

    fn numeric(&mut self, t: Ty, what: Msg) -> Res<()> {
        self.numeric_ex(t, what, false)
    }

    /// A number; with exact, an exact number may do too.
    fn numeric_ex(&mut self, t: Ty, what: Msg, exact: bool) -> Res<()> {
        fn step(c: &mut Checker, t: &Ty, what: &Msg, exact: bool, fin: bool) -> Res<bool> {
            match c.con(t) {
                None => {
                    if fin {
                        c.eq(t, &int(), what.clone())?;
                        return Ok(true);
                    }
                    Ok(false)
                }
                Some(k) => {
                    if !numeric_name(&k.name) && !(exact && k.name == "Ratio") {
                        return c.fail(what(c));
                    }
                    Ok(true)
                }
            }
        }
        if !step(self, &t, &what, exact, false)? {
            self.defer(Box::new(move |c, fin| step(c, &t, &what, exact, fin)), false);
        }
        Ok(())
    }

    /// A number, or money (for "with thousands separators").
    fn numeric_or_money(&mut self, t: Ty, what: Msg, money: bool) -> Res<()> {
        fn step(c: &mut Checker, t: &Ty, what: &Msg, money: bool, fin: bool) -> Res<bool> {
            match c.con(t) {
                None => {
                    if fin {
                        c.eq(t, &int(), what.clone())?;
                    }
                    Ok(fin)
                }
                Some(k) => {
                    if !(k.name == "Int" || k.name == "Float") && !(money && k.name.starts_with("Money:")) {
                        return c.fail(what(c));
                    }
                    Ok(true)
                }
            }
        }
        if !step(self, &t, &what, money, false)? {
            self.defer(Box::new(move |c, fin| step(c, &t, &what, money, fin)), false);
        }
        Ok(())
    }

    /// Run decide(con) once t is known; at the end use default() if it never becomes known.
    fn when_known(
        &mut self,
        t: Ty,
        decide: impl Fn(&mut Checker, Rc<Con>) -> Res<()> + 'static,
        default: Option<Box<dyn Fn(&mut Checker) -> Res<()>>>,
        weak: bool,
    ) -> Res<()> {
        let decide = Rc::new(decide);
        let default = default.map(Rc::new);
        let step = move |c: &mut Checker, fin: bool| -> Res<bool> {
            if let Some(k) = c.con(&t) {
                decide(c, k)?;
                return Ok(true);
            }
            if fin {
                match &default {
                    None => return Ok(false),
                    Some(d) => {
                        d(c)?;
                        return Ok(true);
                    }
                }
            }
            Ok(false)
        };
        if !step(self, false)? {
            self.defer(Box::new(step), weak);
        }
        Ok(())
    }

    fn bot_word(&mut self, what: &str) -> Res<()> {
        if let Some(f) = &self.func {
            self.direct_bot.insert(f.name.clone());
        } else if !self.in_handler {
            return self.outside_rule(what);
        }
        Ok(())
    }

    fn outside_rule<T>(&mut self, what: &str) -> Res<T> {
        if self.in_job {
            return self.fail(format!(
                "Work on a schedule has no visitor and answers no one, so \"{}\" can't be used in it. It can change what the app keeps for everyone.",
                what
            ));
        }
        self.fail(format!("\"{}\" only exists inside a rule: \"when someone sends ...\" or \"when someone opens ...\".", what))
    }

    pub fn ty(&self, e: &Expr) -> Ty {
        self.types[&e.id].clone()
    }

    // ── expressions ──

    fn expr(&mut self, e: &E) -> Res<Ty> {
        let t = self.expr_type(e)?;
        self.types.insert(e.id, t.clone());
        Ok(t)
    }

    fn expr_type(&mut self, e: &E) -> Res<Ty> {
        match &e.k {
            Ex::Num(_) => Ok(int()),
            Ex::Dec(_) => Ok(float()),
            Ex::Text(_) => match e.strict_error.as_deref() {
                Some(message) => self.fail(message),
                None => Ok(text_t()),
            },
            Ex::Truth | Ex::BoolLit(_) => Ok(boolean()),
            Ex::Var(v) => {
                if v.scope == "user" {
                    if let Some(f) = &self.func {
                        self.direct_bot.insert(f.name.clone());
                    } else if !self.in_handler {
                        return self.outside_rule(&v.display);
                    }
                }
                Ok(self.var_type(v))
            }
            Ex::Msg | Ex::Name => {
                self.bot_word(&en(e))?;
                Ok(text_t())
            }
            Ex::MsgNum => {
                self.bot_word(&en(e))?;
                Ok(int())
            }
            Ex::IsNum => Ok(boolean()),
            Ex::Random(lo, hi) => {
                for x in [lo, hi] {
                    let t = self.expr(x)?;
                    self.eq(&t, &int(), m("A random number needs whole numbers on both ends."))?;
                }
                Ok(int())
            }
            Ex::OneOf(items) => {
                let r = self.new();
                for x in items {
                    let t = self.expr(x)?;
                    let e2 = e.clone();
                    self.flow(t, r.clone(), Rc::new(move |_, _, _| format!("All choices in \"{}\" must be the same kind.", en(&e2))))?;
                }
                Ok(r)
            }
            Ex::RandomItem(items) => {
                let r = self.new();
                let t = self.expr(items)?;
                let i2 = items.clone();
                self.eq(&t, &list_t(r.clone()), Rc::new(move |_| format!("\"{}\" is not a list to pick from.", en(&i2))))?;
                Ok(r)
            }
            Ex::Concat(parts) => {
                for x in parts {
                    let t = self.expr(x)?;
                    self.rounded(t)?;
                }
                Ok(text_t())
            }
            Ex::ToMoney { expr, currency, name, digits, source, cents } => {
                let t = self.expr(expr)?;
                let res = self.new();
                let decide = {
                    let (e2, expr2, cur, name2, digits2, res2) = (e.clone(), expr.clone(), currency.clone(), name.clone(), *digits, res.clone());
                    let _ = (source, cents);
                    Rc::new(move |c: &mut Checker, k: Rc<Con>| -> Res<()> {
                        let (src, cts) = match &e2.k {
                            Ex::ToMoney { source, cents, .. } => (source, cents),
                            _ => unreachable!(),
                        };
                        if k.name == "Int" {
                            *src.borrow_mut() = "int".into();
                            c.eq(&res2, &money_t(&cur), m(""))
                        } else if k.name == "Float" {
                            if let Ex::Dec(x) = &expr2.k {
                                *src.borrow_mut() = "written".into();
                                match cents_of(*x, digits2) {
                                    Some(v) => cts.set(v),
                                    None => {
                                        return c.fail(format!(
                                            "\"{}\" has more places after the point than {} have ({}).",
                                            en(&e2),
                                            name2,
                                            digits2
                                        ))
                                    }
                                }
                                c.eq(&res2, &money_t(&cur), m(""))
                            } else {
                                *src.borrow_mut() = "float".into();
                                c.eq(&res2, &exact_t(&cur), m(""))
                            }
                        } else {
                            c.fail(format!("Only a number can be an amount of money, and \"{}\" is {}.", en(&expr2), c.wc(&k, false)))
                        }
                    })
                };
                let d1 = decide.clone();
                let t2 = t.clone();
                let default: Box<dyn Fn(&mut Checker) -> Res<()>> = Box::new(move |c| {
                    c.eq(&t2, &int(), m(""))?;
                    decide(c, Rc::new(Con { name: "Int".into(), args: vec![] }))
                });
                self.when_known(t, move |c, k| d1(c, k), Some(default), false)?;
                Ok(res)
            }
            Ex::ListLit(items) => {
                let el = self.new();
                for x in items {
                    let t = self.expr(x)?;
                    let e2 = e.clone();
                    self.flow(
                        t,
                        el.clone(),
                        Rc::new(move |c, s, d| {
                            format!(
                                "All items of a list must be the same kind, but \"{}\" mixes {} and {}.",
                                en(&e2),
                                c.words(s, true),
                                c.words(d, true)
                            )
                        }),
                    )?;
                }
                Ok(list_t(el))
            }
            Ex::EmptyMap => {
                let (k, v) = (self.new(), self.new());
                self.when_known(
                    k.clone(),
                    |c, k| {
                        if k.name == "Int" || k.name == "Text" {
                            Ok(())
                        } else {
                            c.fail("A table can only be looked up by text or whole numbers.")
                        }
                    },
                    None,
                    false,
                )?;
                Ok(map_t(k, v))
            }
            Ex::Bin(_, l, r) => {
                let (lt, rt) = (self.expr(l)?, self.expr(r)?);
                let res = self.new();
                self.arith(e.clone(), lt, rt, res.clone())?;
                Ok(res)
            }
            Ex::Cmp { .. } => {
                self.compare(e)?;
                Ok(boolean())
            }
            Ex::Logic(_, args) => {
                for a in args {
                    let t = self.expr(a)?;
                    let a2 = a.clone();
                    self.eq(&t, &boolean(), Rc::new(move |_| format!("\"{}\" is not a yes/no question.", en(&a2))))?;
                }
                Ok(boolean())
            }
            Ex::Index { .. } => self.index(e, false),
            Ex::Slice(cont, a, b) => {
                let c = self.expr(cont)?;
                for x in [a, b] {
                    let t = self.expr(x)?;
                    self.eq(&t, &int(), m("Item positions must be whole numbers."))?;
                }
                let r = self.new();
                let (r2, cont2) = (r.clone(), cont.clone());
                self.when_known(
                    c,
                    move |ch, k| {
                        if k.name == "List" || k.name == "Text" {
                            ch.eq(&r2, &Ty::C(k), m(""))
                        } else {
                            ch.fail(format!(
                                "I can only take items of a list or letters of a text, and \"{}\" is {}.",
                                en(&cont2),
                                ch.wc(&k, false)
                            ))
                        }
                    },
                    None,
                    false,
                )?;
                Ok(r)
            }
            Ex::Lookup { table, key, .. } => {
                let (k, v) = (self.new(), self.new());
                let tt = self.expr(table)?;
                let (t2, e2) = (table.clone(), e.clone());
                self.eq(
                    &tt,
                    &map_t(k.clone(), v.clone()),
                    Rc::new(move |c| {
                        format!(
                            "\"{}\" is {}, not a table, so \"{}\" does not work.",
                            en(&t2),
                            c.words(&c.ty(&t2), false),
                            en(&e2)
                        )
                    }),
                )?;
                let kt = self.expr(key)?;
                let (t3, k3, key3) = (table.clone(), k.clone(), key.clone());
                self.eq(
                    &kt,
                    &k,
                    Rc::new(move |c| {
                        format!(
                            "The table \"{}\" is looked up by {}, not by {}.",
                            en(&t3),
                            c.words(&k3, true),
                            c.words(&c.ty(&key3), true)
                        )
                    }),
                )?;
                Ok(v)
            }
            Ex::Call { .. } => self.call(e),
            Ex::Builtin(..) => self.builtin(e),
            Ex::New(kind, inits) => {
                if !kind.members.is_empty() {
                    return self.fail(format!(
                        "A {} is either {}, so make one of those, for example: a new {}.",
                        kind.name,
                        crate::parser::english_choices(&kind.members),
                        kind.members[0]
                    ));
                }
                self.ensure_kind(&kind.name);
                let fields = self.kind_fields[&kind.name].clone();
                for key in &kind.fields {
                    if kind.required_fields.borrow().contains(key) && !inits.iter().any(|(name, _)| name == key) {
                        return self.fail(format!(
                            "To make a new {}, give the required field \"{}\".", kind.name, kind.field_display[key]
                        ));
                    }
                }
                for (key, x) in inits {
                    let t = self.expr(x)?;
                    let (kind2, key2) = (kind.clone(), key.clone());
                    self.flow(
                        t,
                        fields[key].clone(),
                        Rc::new(move |c, s, d| {
                            format!(
                                "The {} of a {} holds {}, so it can't be {}.",
                                kind2.field_display[&key2],
                                kind2.name,
                                c.words(d, false),
                                c.words(s, false)
                            )
                        }),
                    )?;
                }
                Ok(kind_con(kind))
            }
            Ex::Field { .. } => self.field(e),
            Ex::ErrorText => Ok(text_t()),
            Ex::FromJson(x, spec, cast) => {
                let t = self.expr(x)?;
                cast.set(false);
                let words = spec_words(spec);
                if let Spec::Kind(kind) = spec {
                    // "pet as a dog" for a thing; for text it reads JSON
                    let (e2, x2, t2, kind2, w2) = (e.clone(), x.clone(), t.clone(), kind.clone(), words.clone());
                    let (t3, w3) = (t.clone(), words.clone());
                    self.when_known(
                        t.clone(),
                        move |c, k| {
                            if k.name.starts_with("Kind:") {
                                if let Ex::FromJson(_, _, cast) = &e2.k {
                                    cast.set(true);
                                }
                                let what = format!("\"{}\" can't be seen as a {}", en(&x2), kind2.name);
                                c.thing_of(t2.clone(), &x2, &kind2, what)
                            } else {
                                let w = w2.clone();
                                c.eq(&t2, &text_t(), Rc::new(move |_| format!("Only text can be read as {}.", w)))
                            }
                        },
                        Some(Box::new(move |c| {
                            let w = w3.clone();
                            c.eq(&t3, &text_t(), Rc::new(move |_| format!("Only text can be read as {}.", w)))
                        })),
                        false,
                    )?;
                    return Ok(self.from_spec(spec));
                }
                self.eq(&t, &text_t(), Rc::new(move |_| format!("Only text can be read as {}.", words)))?;
                Ok(self.from_spec(spec))
            }
            Ex::IsKind(x, kind) => {
                let t = self.expr(x)?;
                let what = format!("Only things of a kind can be checked with \"is a {}\"", kind.name);
                self.thing_of(t, x, kind, what)?;
                Ok(boolean())
            }
            Ex::Comprehension { var, items, expr, cond } => {
                let el = self.each_item(var, items)?;
                if let Some(c) = cond {
                    let t = self.expr(c)?;
                    let c2 = c.clone();
                    self.eq(&t, &boolean(), Rc::new(move |_| format!("\"{}\" is not a yes/no question.", en(&c2))))?;
                }
                Ok(list_t(match expr {
                    Some(x) => self.expr(x)?,
                    None => el,
                }))
            }
            Ex::BestBy { var, items, key, .. } => {
                let el = self.each_item(var, items)?;
                let kt = self.expr(key)?;
                self.sortable(kt)?;
                Ok(el)
            }
            Ex::Lambda { name, params, body, captures } => {
                let mut ps = Vec::new();
                for p in params {
                    let t = self.new();
                    self.vars.insert(("local".into(), name.clone(), p.clone()), t.clone());
                    ps.push(t);
                }
                for (inner, outer) in captures {
                    let a = self.expr(inner)?;
                    let b = self.expr(outer)?;
                    self.eq(&a, &b, m(""))?;
                }
                let r = self.expr(body)?;
                Ok(fn_t(r, ps))
            }
            Ex::Foreign { params, ret, .. } => {
                let ps = params.iter().map(|p| self.from_spec(p)).collect();
                Ok(fn_t(self.from_spec(ret), ps))
            }
            Ex::Parallel { items, value, keep } => {
                let el = self.new();
                let it = self.expr(items)?;
                let (items2, it2) = (items.clone(), it.clone());
                self.eq(
                    &it,
                    &list_t(el.clone()),
                    Rc::new(move |c| format!("I can only go through a list here, and \"{}\" is {}.", en(&items2), c.words(&it2, false))),
                )?;
                let mut out = el.clone();
                for (lam, is_keep) in [(value, false), (keep, true)] {
                    let Some(lam) = lam else { continue };
                    let ft = self.expr(lam)?;
                    let (ret, param) = (ft.arg(0).clone(), ft.arg(1).clone());
                    self.eq(&param, &el, m(""))?;
                    if is_keep {
                        let body = match &lam.k {
                            Ex::Lambda { body, .. } => en(body),
                            _ => String::new(),
                        };
                        self.eq(&ret, &boolean(), Rc::new(move |_| format!("\"{}\" is not a yes/no question.", body)))?;
                    } else {
                        out = ret;
                    }
                }
                self.parallel.push((e.clone(), self.line, self.file.clone()));
                Ok(list_t(out))
            }
            Ex::Background(work) => {
                let ft = self.expr(work)?;
                let ret = self.prune(&ft).arg(0).clone();
                self.parallel.push((e.clone(), self.line, self.file.clone()));
                Ok(job_t(ret))
            }
            Ex::Await(job) => {
                let res = self.new();
                let jt = self.expr(job)?;
                let (job2, jt2) = (job.clone(), jt.clone());
                self.eq(
                    &jt,
                    &job_t(res.clone()),
                    Rc::new(move |c| {
                        format!(
                            "\"{}\" is {}, not background work. Start the work with: set job to ..., in the background.",
                            en(&job2),
                            c.words(&jt2, false)
                        )
                    }),
                )?;
                Ok(res)
            }
            Ex::Apply { func, args } => {
                let f = self.expr(func)?;
                let ps: Vec<Ty> = args.iter().map(|_| self.new()).collect();
                let ret = self.new();
                let n = args.len();
                let (func2, f2) = (func.clone(), f.clone());
                let hint = if func.var().is_some() {
                    ""
                } else {
                    " To use a function value right where it is written, put it in brackets: (a function that turns x into x plus 1) applied to 3."
                };
                self.eq(
                    &f,
                    &fn_t(ret.clone(), ps.clone()),
                    Rc::new(move |c| {
                        format!(
                            "\"{}\" is {}, so it can't be applied to {}.{}",
                            en(&func2),
                            c.words(&f2, false),
                            if n == 1 { "one value".to_string() } else { format!("{} values", n) },
                            if c.is_name(&f2, "Function") { "" } else { hint }
                        )
                    }),
                )?;
                for (a, p) in args.iter().zip(ps) {
                    let t = self.expr(a)?;
                    let func3 = func.clone();
                    self.flow(
                        t,
                        p,
                        Rc::new(move |c, s, d| format!("\"{}\" takes {} here, not {}.", en(&func3), c.words(d, false), c.words(s, false))),
                    )?;
                }
                Ok(ret)
            }
            Ex::Nothing => {
                let t = self.new();
                self.when_known(
                    t.clone(),
                    |c, k| {
                        if k.name.starts_with("Kind:") || k.name == "Maybe" {
                            Ok(())
                        } else {
                            c.fail(format!(
                                "Only things of a kind you described (like \"a book has a title\") and values written as \"... or nothing\" (like \"a phone (text or nothing)\") can be nothing, not {}.",
                                c.wc(&k, false)
                            ))
                        }
                    },
                    None,
                    false,
                )?;
                Ok(t)
            }
        }
    }

    /// x (of type t) must be a thing related to kind: the kind itself, a kind of it, or one it is a kind of.
    fn thing_of(&mut self, t: Ty, x: &E, kind: &Kind, what: String) -> Res<()> {
        let (x2, kind2) = (x.clone(), kind.name.clone());
        self.when_known(
            t,
            move |c, k| {
                let ok = k.name.strip_prefix("Kind:").is_some_and(|n| c.sub_name(n, &kind2) || c.sub_name(&kind2, n));
                if !ok {
                    return c.fail(format!("{}, and \"{}\" is {}.", what, en(&x2), c.wc(&k, false)));
                }
                Ok(())
            },
            None,
            false,
        )
    }

    pub fn from_spec(&self, spec: &Spec) -> Ty {
        match spec {
            Spec::List(s) => list_t(self.from_spec(s)),
            Spec::Table(s) => map_t(text_t(), self.from_spec(s)),
            Spec::Kind(k) => kind_con(k),
            Spec::Money(c) => money_t(c),
            Spec::Int => int(),
            Spec::Float => float(),
            Spec::Text => text_t(),
            Spec::Bool => boolean(),
            Spec::Ratio => ratio_t(),
            Spec::Maybe(s) => maybe_t(self.from_spec(s)),
        }
    }

    /// The type of the items of a list that var goes through.
    fn each_item(&mut self, var: &E, items: &E) -> Res<Ty> {
        let el = self.new();
        let it = self.expr(items)?;
        let (items2, it2) = (items.clone(), it.clone());
        self.eq(
            &it,
            &list_t(el.clone()),
            Rc::new(move |c| format!("I can only go through a list here, and \"{}\" is {}.", en(&items2), c.words(&it2, false))),
        )?;
        let vt = self.target_type(var)?;
        let display = var.var().map(|v| v.display.clone()).unwrap_or_default();
        self.eq(&vt, &el, Rc::new(move |_| format!("\"{}\" already holds something else.", display)))?;
        Ok(el)
    }

    fn sortable(&mut self, t: Ty) -> Res<()> {
        self.when_known(
            t,
            |c, k| {
                if ["Int", "Float", "Text", "Bool", "Ratio"].contains(&k.name.as_str()) || k.name.starts_with("Money:") {
                    Ok(())
                } else {
                    c.fail(format!(
                        "I can't put {} in order. Sort by a number or a text instead, for example by a field.",
                        c.wc(&k, true)
                    ))
                }
            },
            None,
            false,
        )
    }

    fn field(&mut self, e: &E) -> Res<Ty> {
        let (obj, fld, display) = match &e.k {
            Ex::Field { obj, field, display, .. } => (obj.clone(), field.clone(), display.clone()),
            _ => unreachable!(),
        };
        let o = self.expr(&obj)?;
        let r = self.new();
        let (e2, r2) = (e.clone(), r.clone());
        self.when_known(
            o,
            move |c, k| {
                if !k.name.starts_with("Kind:") {
                    return c.fail(format!("\"{}\" is {}, so it has no {}.", en(&obj), c.wc(&k, false), display));
                }
                let kname = k.name[5..].to_string();
                c.ensure_kind(&kname);
                let fields = c.kind_fields[&kname].clone();
                if !fields.contains_key(&fld) {
                    let kind = &c.kinds[&kname];
                    let names: Vec<String> = fields.keys().map(|f| kind.field_display[f].clone()).collect();
                    return c.fail(format!("A {} has no {}. It has: {}.", kname, display, names.join(", ")));
                }
                if let Ex::Field { kind, .. } = &e2.k {
                    *kind.borrow_mut() = Some(c.kinds[&kname].clone());
                }
                let ft = fields[&fld].clone();
                let (display2, kname2, ft2, r3) = (display.clone(), kname.clone(), ft.clone(), r2.clone());
                c.eq(
                    &r2,
                    &ft,
                    Rc::new(move |c| {
                        format!("The {} of a {} is {}, not {}.", display2, kname2, c.words(&ft2, false), c.words(&r3, false))
                    }),
                )
            },
            None,
            false,
        )?;
        Ok(r)
    }

    fn arith(&mut self, e: E, l: Ty, r: Ty, res: Ty) -> Res<()> {
        let what: Msg = {
            let (e, l, r) = (e.clone(), l.clone(), r.clone());
            Rc::new(move |c: &Checker| {
                let glue = if c.is_name(&l, "Text") || c.is_name(&r, "Text") { " To glue texts together use \"and then\"." } else { "" };
                format!(
                    "I can only do arithmetic with numbers, but \"{}\" uses {} and {}.{}",
                    en(&e),
                    c.words(&l, false),
                    c.words(&r, false),
                    glue
                )
            })
        };
        fn step(c: &mut Checker, e: &E, l: &Ty, r: &Ty, res: &Ty, what: &Msg, fin: bool) -> Res<bool> {
            let (mut a, mut b) = (c.con(l), c.con(r));
            if a.as_ref().is_some_and(|x| moneyish(x)) || b.as_ref().is_some_and(|x| moneyish(x)) {
                if a.is_none() || b.is_none() {
                    if !fin {
                        return Ok(false);
                    }
                    let t = if a.is_none() { l } else { r };
                    c.eq(t, &int(), what.clone())?;
                    a = c.con(l);
                    b = c.con(r);
                }
                c.money_arith(e, a.unwrap(), b.unwrap(), res)?;
                return Ok(true);
            }
            if a.as_ref().is_some_and(|x| x.name == "Ratio") || b.as_ref().is_some_and(|x| x.name == "Ratio") {
                if a.is_none() || b.is_none() {
                    if !fin {
                        return Ok(false);
                    }
                    let t = if a.is_none() { l } else { r };
                    c.eq(t, &int(), what.clone())?;
                    a = c.con(l);
                    b = c.con(r);
                }
                c.ratio_arith(e, a.unwrap(), b.unwrap(), res)?;
                return Ok(true);
            }
            for k in [&a, &b].into_iter().flatten() {
                if !numeric_name(&k.name) {
                    return c.fail(what(c));
                }
            }
            if let (Some(a), Some(b)) = (&a, &b) {
                let both_int = a.name == "Int" && b.name == "Int";
                c.eq(res, &if both_int { int() } else { float() }, what.clone())?;
                return Ok(true);
            }
            if !fin {
                return Ok(false);
            }
            let known = a.or(b).map(Ty::C);
            for t in [l, r] {
                if c.con(t).is_none() {
                    c.eq(t, &known.clone().unwrap_or_else(int), what.clone())?;
                }
            }
            step(c, e, l, r, res, what, false)
        }
        if !step(self, &e, &l, &r, &res, &what, false)? {
            self.defer(Box::new(move |c, fin| step(c, &e, &l, &r, &res, &what, fin)), false);
        }
        Ok(())
    }

    /// Exact numbers stay exact with exact and whole numbers; a decimal number is never mixed in.
    fn ratio_arith(&mut self, e: &E, a: Rc<Con>, b: Rc<Con>, res: &Ty) -> Res<()> {
        let op = match &e.k {
            Ex::Bin(op, _, _) => op.clone(),
            _ => unreachable!(),
        };
        let other = if a.name == "Ratio" { b.clone() } else { a.clone() };
        if other.name == "Float" {
            return self.fail(format!(
                "\"{}\" mixes an exact number with a decimal number. Make the decimal exact (0.5 exactly) or the exact number a decimal (x as a decimal).",
                en(e)
            ));
        }
        if other.name != "Int" && other.name != "Ratio" {
            let w = self.wc(&other, false);
            return self.fail(format!("I can only do arithmetic with numbers, but \"{}\" uses {}.", en(e), w));
        }
        if op == "^" && b.name != "Int" {
            return self.fail(format!("An exact number can only be raised to a whole number, in \"{}\".", en(e)));
        }
        if op == "%" {
            return self.fail(format!("\"mod\" doesn't work with exact numbers, in \"{}\".", en(e)));
        }
        self.money.insert(e.id, "rational".to_string());
        self.eq(res, &ratio_t(), m(""))
    }

    /// A pattern written in the program is checked when compiling.
    fn check_pattern(&self, p: &E, whole: bool) -> Res<()> {
        if let Ex::Text(s) = &p.k {
            if let Some(why) = crate::pattern::pattern_problem(s, whole) {
                return self.fail(format!("The pattern \"{}\" is not understood: {}.", s, why));
            }
        }
        Ok(())
    }

    fn compare(&mut self, e: &E) -> Res<()> {
        let (op, left, right, kind) = match &e.k {
            Ex::Cmp { op, left, right, .. } => (op.clone(), left.clone(), right.clone(), ()),
            _ => unreachable!(),
        };
        let _ = kind;
        let l = self.expr(&left)?;
        let r = self.expr(&right)?;
        let bad: Msg = {
            let (l, r, e) = (l.clone(), r.clone(), e.clone());
            Rc::new(move |c: &Checker| format!("I can't compare {} with {} in \"{}\".", c.words(&l, false), c.words(&r, false), en(&e)))
        };
        if op == "==" || op == "!=" {
            let secret = |t: &Ty| self.con(t).is_some_and(|t| t.name == "Secret");
            if secret(&l) || secret(&r) {
                if secret(&l) && secret(&r) {
                    return Ok(());
                }
                return self.eq(if secret(&l) { &r } else { &l }, &text_t(), bad);
            }
        }
        if op == "password" {
            let e2 = e.clone();
            self.eq(&l, &text_t(), Rc::new(move |_| format!("Only text can match a password hash, in \"{}\".", en(&e2))))?;
            self.eq(&r, &text_t(), bad)?;
            return Ok(());
        }
        if op == "pattern" || op == "pattern_in" {
            let (e2, e3) = (e.clone(), e.clone());
            self.eq(&l, &text_t(), Rc::new(move |_| format!("Only text can be matched with a pattern, in \"{}\".", en(&e2))))?;
            self.eq(&r, &text_t(), Rc::new(move |_| format!("A pattern is text, in \"{}\".", en(&e3))))?;
            return self.check_pattern(&right, op == "pattern");
        }
        if op == "starts" || op == "~=" {
            let e2 = e.clone();
            self.eq(&l, &text_t(), Rc::new(move |_| format!("Only text can start with something, in \"{}\".", en(&e2))))?;
            self.eq(&r, &text_t(), bad)?;
            return Ok(());
        }
        if op == "contains" {
            let decide = {
                let (e, r, bad, left) = (e.clone(), r.clone(), bad.clone(), left.clone());
                Rc::new(move |c: &mut Checker, k: Rc<Con>| -> Res<()> {
                    let set = |s: &str| {
                        if let Ex::Cmp { kind, .. } = &e.k {
                            *kind.borrow_mut() = s.to_string();
                        }
                    };
                    match k.name.as_str() {
                        "Text" => {
                            set("text");
                            c.eq(&r, &text_t(), bad.clone())
                        }
                        "List" => {
                            set("list");
                            c.same_kind(r.clone(), k.args[0].clone(), bad.clone())
                        }
                        "Map" => {
                            set("map");
                            c.eq(&r, &k.args[0], bad.clone())
                        }
                        _ => c.fail(format!(
                            "\"{}\" is {}; only texts, lists and tables can contain something.",
                            en(&left),
                            c.wc(&k, false)
                        )),
                    }
                })
            };
            let d1 = decide.clone();
            let (l2, bad2) = (l.clone(), bad.clone());
            let default: Box<dyn Fn(&mut Checker) -> Res<()>> = Box::new(move |c| {
                c.eq(&l2, &text_t(), bad2.clone())?;
                decide(c, Rc::new(Con { name: "Text".into(), args: vec![] }))
            });
            self.when_known(l, move |c, k| d1(c, k), Some(default), false)?;
            return Ok(());
        }
        self.rounded(l.clone())?;
        self.rounded(r.clone())?;
        if [">", "<", ">=", "<="].contains(&op.as_str()) {
            let e2 = e.clone();
            self.when_known(
                l.clone(),
                move |c, k| {
                    if ["Int", "Float", "Text", "Ratio"].contains(&k.name.as_str()) || k.name.starts_with("Money:") {
                        Ok(())
                    } else {
                        c.fail(format!("Only numbers and texts can be bigger or smaller, in \"{}\".", en(&e2)))
                    }
                },
                None,
                false,
            )?;
            return self.same_kind(l, r, bad);
        }
        self.same_kind(l, r, bad)
    }

    /// Equal types, except that whole and decimal numbers may be compared.
    fn same_kind(&mut self, a: Ty, b: Ty, msg: Msg) -> Res<()> {
        fn step(c: &mut Checker, a: &Ty, b: &Ty, msg: &Msg, fin: bool) -> Res<bool> {
            let (x, y) = (c.con(a), c.con(b));
            if let (Some(x), Some(y)) = (&x, &y) {
                let exact_pair = ["Int", "Ratio"].contains(&x.name.as_str()) && ["Int", "Ratio"].contains(&y.name.as_str());
                if !(numeric_name(&x.name) && numeric_name(&y.name)) && !exact_pair && !c.sub_kind(x, y) && !c.sub_kind(y, x) {
                    c.eq(&Ty::C(x.clone()), &Ty::C(y.clone()), msg.clone())?;
                }
                return Ok(true);
            }
            if let Some(x) = &x {
                if !numeric_name(&x.name) && x.name != "Ratio" {
                    c.eq(b, &Ty::C(x.clone()), msg.clone())?;
                    return Ok(true);
                }
            }
            if let Some(y) = &y {
                if !numeric_name(&y.name) && y.name != "Ratio" {
                    c.eq(a, &Ty::C(y.clone()), msg.clone())?;
                    return Ok(true);
                }
            }
            if fin {
                c.eq(a, b, msg.clone())?;
                return Ok(true);
            }
            Ok(false)
        }
        if !step(self, &a, &b, &msg, false)? {
            self.defer(Box::new(move |c, fin| step(c, &a, &b, &msg, fin)), false);
        }
        Ok(())
    }

    fn index(&mut self, e: &E, target: bool) -> Res<Ty> {
        let (container, idx) = match &e.k {
            Ex::Index { container, index, .. } => (container.clone(), index.clone()),
            _ => unreachable!(),
        };
        let c = self.expr(&container)?;
        if let Some(i) = &idx {
            let t = self.expr(i)?;
            self.eq(&t, &int(), m("Item positions must be whole numbers."))?;
        }
        let r = self.new();
        let (e2, r2) = (e.clone(), r.clone());
        self.when_known(
            c,
            move |ch, k| {
                let set = |s: &str| {
                    if let Ex::Index { kind, .. } = &e2.k {
                        *kind.borrow_mut() = s.to_string();
                    }
                };
                match k.name.as_str() {
                    "List" => {
                        set("list");
                        ch.eq(&r2, &k.args[0], m(""))
                    }
                    "Text" => {
                        if target {
                            return ch.fail("Texts can't be changed letter by letter. Build a new text with \"and then\" instead.");
                        }
                        set("text");
                        ch.eq(&r2, &text_t(), m(""))
                    }
                    _ => ch.fail(format!(
                        "I can only take items of a list or letters of a text, and \"{}\" is {}.",
                        en(&container),
                        ch.wc(&k, false)
                    )),
                }
            },
            None,
            false,
        )?;
        Ok(r)
    }

    fn require_operation(&mut self, display: String, arg: Ty, (root, verb, items): (String, String, bool)) -> Res<()> {
        let check = move |c: &mut Checker, final_step: bool| -> Res<bool> {
            let mut t = c.prune(&arg);
            if items {
                if let Ty::C(k) = &t {
                    if k.name != "List" {
                        return c.fail(format!("Call to \"{display}\" requires a list whose items support \"{verb}\" on \"{root}\"."));
                    }
                    t = c.prune(&k.args[0]);
                }
            }
            match &t {
                Ty::V(_) if !final_step => Ok(false),
                Ty::V(_) => c.fail(format!("Call to \"{display}\" needs a known type supporting \"{verb}\" on \"{root}\".")),
                Ty::C(k) if k.name.strip_prefix("Kind:").is_some_and(|name| c.sub_name(name, &root)) => Ok(true),
                _ => c.fail(format!("Call to \"{display}\": {} does not support \"{verb}\" on \"{root}\".", c.words(&t, false))),
            }
        };
        if !check(self, false)? {
            self.defer(Box::new(check), false);
        }
        Ok(())
    }

    fn call(&mut self, e: &E) -> Res<Ty> {
        let (func, args) = match &e.k {
            Ex::Call { func, args } => (func, args),
            _ => unreachable!(),
        };
        let mut sig = func.borrow().clone();
        // Queue the call-site check before instantiation adds constraints from the body.
        let mut arg = None;
        if let Some(requirement) = self.requirements.get(&sig.name).cloned() {
            let ty = self.expr(&args[0])?;
            self.require_operation(sig.display.clone(), ty.clone(), requirement)?;
            arg = Some(ty);
        }
        if self.generic.contains(&sig.name) {
            let inst = match self.active.get(&sig.name) {
                Some(i) => i.clone(),
                None => self.instantiate(&sig)?,
            };
            *func.borrow_mut() = inst.clone();
            sig = inst;
        }
        self.ensure_sig(&sig.name);
        let ps = self.params[&sig.name].clone();
        for (a, p) in args.iter().zip(ps) {
            let t = match arg.take() {
                Some(ty) => ty,
                None => self.expr(a)?,
            };
            let display = sig.display.clone();
            self.flow(
                t,
                p,
                Rc::new(move |c, s, d| {
                    format!("\"{}\" got {} for a value that is {} elsewhere.", display, c.words(s, false), c.words(d, false))
                }),
            )?;
        }
        let place = if self.in_job { 2 } else { self.in_handler as u8 };
        self.calls.push((self.func.as_ref().map(|f| f.name.clone()), sig.clone(), place, self.line, self.file.clone()));
        self.ensure_sig(&sig.name);
        Ok(self.ret[&sig.name].clone())
    }

    /// A copy of a generic function for one place where it is used.
    fn instantiate(&mut self, sig: &Sig) -> Res<Sig> {
        let name = format!("{}_v{}", sig.name, self.instances.len());
        let inst = Rc::new(FuncSig {
            name: name.clone(),
            display: sig.display.clone(),
            pattern: sig.pattern.clone(),
            params: sig.params.clone(),
            returns: sig.returns,
            line: sig.line,
            file: sig.file.clone(),
            body: body(clone_body(&sig.body.borrow(), &sig.name, &name)),
            uses_bot: Cell::new(false),
            param_kinds: sig.param_kinds.clone(),
            origin: Some(sig.clone()),
            member_of: RefCell::new(String::new()),
            dispatch: None,
            adjective: sig.adjective,
            part: sig.part,
        });
        self.signature(&inst);
        self.instances.push(inst.clone());
        let saved = (self.func.take(), self.loops, self.line, self.file.clone(), self.in_handler, self.in_job);
        self.active.insert(sig.name.clone(), inst.clone());
        self.in_handler = false;
        self.in_job = false;
        self.function(&inst)?;
        self.active.remove(&sig.name);
        (self.func, self.loops, self.line, self.file, self.in_handler, self.in_job) = saved;
        Ok(inst)
    }

    fn builtin(&mut self, e: &E) -> Res<Ty> {
        let (n, args) = match &e.k {
            Ex::Builtin(n, args) => (n.as_str(), args),
            _ => unreachable!(),
        };
        let mut ts = Vec::new();
        for a in args {
            ts.push(self.expr(a)?);
        }
        let a0 = ts.first().cloned().unwrap_or_else(int);
        let sub = args.first().map(|a| english(a, false)).unwrap_or_default();
        let (e2, sub2, a02) = (e.clone(), sub.clone(), a0.clone());
        let num_msg: Msg = Rc::new(move |c| format!("\"{}\" needs a number, but \"{}\" is {}.", en(&e2), sub2, c.words(&a02, false)));
        let needs_text = || -> Msg {
            let (e, sub, a0) = (e.clone(), sub.clone(), a0.clone());
            Rc::new(move |c| format!("\"{}\" needs text, but \"{}\" is {}.", en(&e), sub, c.words(&a0, false)))
        };
        match n {
            "link_nonce" | "account_link_origin" => Ok(text_t()),
            "link_digest" | "link_stage" => {
                self.eq(&a0, &text_t(), m("An account link token is text."))?;
                Ok(text_t())
            }
            "buffer_read_int" | "buffer_read_float" | "buffer_write_int" | "buffer_write_float" => {
                self.has_buffers = true;
                let buf = mk("ByteBuffer", vec![]);
                let value = if n.ends_with("_float") { float() } else { int() };
                for (t, want) in ts.iter().zip([buf.clone(), int(), int(), text_t(), value.clone()]) {
                    self.eq(t, &want, m("A binary field needs a byte buffer, whole-number width and position, byte order and a matching value."))?;
                }
                Ok(if n.starts_with("buffer_read_") { value } else { buf })
            }

            _ if n.starts_with("sock_") => {
                if !self.socket_console || !cfg!(target_os = "linux") {
                    return self.fail("Loopback sockets need a Linux console program.");
                }
                self.has_buffers = true;
                for (i, t) in ts.iter().enumerate() {
                    let bytes = matches!((n, i), ("sock_send", 1) | ("sock_datagram", 2));
                    let expected = if bytes { mk("ByteBuffer", vec![]) } else { int() };
                    self.eq(t, &expected, m(if bytes { "Socket send needs a byte buffer." } else { "Socket argument must be a whole number." }))?;
                }
                Ok(if n == "sock_receive" { mk("ByteBuffer", vec![]) } else { int() })
            }

            "c_packet" => {
                self.has_buffers = true;
                let buf = mk("ByteBuffer", vec![]);
                for (t, want) in ts.iter().zip([buf.clone(), int(), float(), text_t(), text_t()]) {
                    self.eq(t, &want, m("A C packet needs a whole-number tag, a decimal scale and a byte buffer."))?;
                }
                Ok(buf)
            }
            "buffer_new" | "buffer_get" | "buffer_slice" | "buffer_set" => {
                self.has_buffers = true;
                for (i, t) in ts.iter().enumerate() {
                    if i == 0 && n != "buffer_new" {
                        self.eq(t, &mk("ByteBuffer", vec![]), m("This operation needs a byte buffer."))?;
                    } else {
                        self.eq(t, &int(), m("Byte buffer sizes, positions and values must be whole numbers."))?;
                    }
                }
                Ok(if n == "buffer_get" { int() } else { mk("ByteBuffer", vec![]) })
            }
            "graph_copy" | "graph_snapshot" => Ok(a0),
            "length" => {
                let sub = sub.clone();
                self.when_known(
                    a0,
                    move |c, k| {
                        if ["Text", "List", "Map"].contains(&k.name.as_str()) {
                            Ok(())
                        } else {
                            c.fail(format!("Only texts, lists and tables have a length, and \"{}\" is {}.", sub, c.wc(&k, false)))
                        }
                    },
                    None,
                    false,
                )?;
                Ok(int())
            }
            "sum" | "average" | "largest" | "smallest" => {
                let el = self.new();
                let (e3, sub3, a03) = (e.clone(), sub.clone(), a0.clone());
                self.eq(
                    &a0,
                    &list_t(el.clone()),
                    Rc::new(move |c| format!("\"{}\" needs a list, but \"{}\" is {}.", en(&e3), sub3, c.words(&a03, false))),
                )?;
                if self.is_money_t(&el) {
                    let c = self.con(&el).unwrap();
                    return Ok(if n == "average" { exact_t(&c.name[6..]) } else { el });
                }
                if self.con(&el).is_some_and(|c| c.name == "Ratio") {
                    return Ok(ratio_t());
                }
                let msg: Msg = {
                    let (sub4, el4) = (sub.clone(), el.clone());
                    Rc::new(move |c| format!("I can only add up numbers, and \"{}\" holds {}.", sub4, c.words(&el4, true)))
                };
                if n == "average" && self.con(&el).is_none() {
                    // decimal for numbers, money still to be rounded for money
                    let res = self.new();
                    let decide = {
                        let (res2, msg2) = (res.clone(), msg.clone());
                        Rc::new(move |c: &mut Checker, k: Rc<Con>| -> Res<()> {
                            if let Some(cur) = k.name.strip_prefix("Money:") {
                                c.eq(&res2, &exact_t(cur), m(""))
                            } else if k.name == "Ratio" {
                                c.eq(&res2, &ratio_t(), m(""))
                            } else if numeric_name(&k.name) {
                                c.eq(&res2, &float(), m(""))
                            } else {
                                c.fail(msg2(c))
                            }
                        })
                    };
                    let d1 = decide.clone();
                    let (el2, msg3) = (el.clone(), msg.clone());
                    let default: Box<dyn Fn(&mut Checker) -> Res<()>> = Box::new(move |c| {
                        c.eq(&el2, &int(), msg3.clone())?;
                        decide(c, Rc::new(Con { name: "Int".into(), args: vec![] }))
                    });
                    self.when_known(el.clone(), move |c, k| d1(c, k), Some(default), false)?;
                    return Ok(res);
                }
                if n == "sum" || n == "average" {
                    let (msg2, el2, msg3) = (msg.clone(), el.clone(), msg.clone());
                    self.when_known(
                        el.clone(),
                        move |c, k| {
                            if numeric_name(&k.name) || k.name == "Ratio" || k.name.starts_with("Money:") {
                                Ok(())
                            } else {
                                c.fail(msg2(c))
                            }
                        },
                        Some(Box::new(move |c| c.eq(&el2, &int(), msg3.clone()))),
                        false,
                    )?;
                }
                Ok(if n == "average" { float() } else { el })
            }
            "sqrt" => {
                self.numeric(a0, num_msg)?;
                Ok(float())
            }
            "abs" | "squared" => {
                self.numeric_ex(a0.clone(), num_msg, true)?;
                Ok(a0)
            }
            "to_exact" => {
                let written = matches!(args[0].k, Ex::Dec(_));
                let sub3 = sub.clone();
                self.when_known(
                    a0,
                    move |c, k| {
                        if k.name == "Float" && !written {
                            return c.fail(format!(
                                "Only a written number can become exact: 0.1 exactly. \"{}\" is a decimal number the program worked out, and it is already rounded.",
                                sub3
                            ));
                        }
                        if !["Int", "Float", "Text", "Ratio"].contains(&k.name.as_str()) {
                            let w = c.wc(&k, false);
                            let mut ch = w.chars();
                            let cap = ch.next().map(|f| f.to_uppercase().collect::<String>() + &ch.as_str().to_lowercase()).unwrap_or_default();
                            return c.fail(format!("{} can't become an exact number.", cap));
                        }
                        Ok(())
                    },
                    None,
                    false,
                )?;
                Ok(ratio_t())
            }
            "round" | "round_up" | "round_down" => {
                if self.is_money_t(&a0) {
                    let c = self.con(&a0).unwrap();
                    return Ok(money_t(&c.name[6..]));
                }
                if self.con(&a0).is_some() {
                    self.numeric_ex(a0, num_msg, true)?;
                    return Ok(int());
                }
                // whole cents for money, a whole number for numbers
                let res = self.new();
                let decide = {
                    let (res2, nm) = (res.clone(), num_msg.clone());
                    Rc::new(move |c: &mut Checker, k: Rc<Con>| -> Res<()> {
                        if k.name.starts_with("Money:") || k.name.starts_with("Exact:") {
                            c.eq(&res2, &money_t(&k.name[6..]), m(""))
                        } else if numeric_name(&k.name) || k.name == "Ratio" {
                            c.eq(&res2, &int(), m(""))
                        } else {
                            c.fail(nm(c))
                        }
                    })
                };
                let d1 = decide.clone();
                let (a02, nm2) = (a0.clone(), num_msg.clone());
                let default: Box<dyn Fn(&mut Checker) -> Res<()>> = Box::new(move |c| {
                    c.eq(&a02, &int(), nm2.clone())?;
                    decide(c, Rc::new(Con { name: "Int".into(), args: vec![] }))
                });
                self.when_known(a0, move |c, k| d1(c, k), Some(default), false)?;
                Ok(res)
            }
            "ui_list" => {
                let (e3, sub3, a03) = (e.clone(), sub.clone(), a0.clone());
                let el = self.new();
                self.eq(
                    &a0,
                    &list_t(el),
                    Rc::new(move |c| format!("\"{}\" needs a list, but \"{}\" is {}.", en(&e3), sub3, c.words(&a03, false))),
                )?;
                Ok(text_t())
            }
            "ui_page" | "ui_form" | "ui_heading" | "ui_paragraph" | "ui_button" | "ui_field" | "ui_password" | "ui_link" => {
                for t in &ts {
                    let (e3, sub3, a03) = (e.clone(), sub.clone(), a0.clone());
                    self.eq(
                        t,
                        &text_t(),
                        Rc::new(move |c| format!("\"{}\" needs text, but \"{}\" is {}.", en(&e3), sub3, c.words(&a03, false))),
                    )?;
                }
                Ok(text_t())
            }
            "password_hash" => {
                let (sub3, a03) = (sub.clone(), a0.clone());
                self.eq(
                    &a0,
                    &text_t(),
                    Rc::new(move |c| format!("Only text can be hashed as a password, and \"{}\" is {}.", sub3, c.words(&a03, false))),
                )?;
                Ok(text_t())
            }
            "thousands" | "bytes" | "percent" | "compact" => {
                // a number; money too with thousands separators
                self.numeric_or_money(a0, num_msg, n == "thousands")?;
                Ok(text_t())
            }
            "chart_value" => {
                // a number or money, written with thousands separators
                let (sub3, a03) = (sub.clone(), a0.clone());
                let msg: Msg = Rc::new(move |c| format!("A chart shows numbers, and \"{}\" is {}.", sub3, c.words(&a03, false)));
                self.numeric_or_money(a0, msg, true)?;
                Ok(text_t())
            }
            "unicode_nfc" | "unicode_lower" | "unicode_upper" | "unicode_grapheme_count" => {
                self.eq(&a0, &text_t(), needs_text())?;
                Ok(if n == "unicode_grapheme_count" { int() } else { text_t() })
            }
            "upper" | "lower" | "trim" | "path_part" => {
                self.eq(&a0, &text_t(), needs_text())?;
                Ok(text_t())
            }
            "words" | "lines" | "letters" | "split" => {
                for t in &ts {
                    self.eq(t, &text_t(), needs_text())?;
                }
                Ok(list_t(text_t()))
            }
            "join" => {
                let v = self.new();
                let (sub3, a03) = (sub.clone(), a0.clone());
                self.eq(&a0, &list_t(v), Rc::new(move |c| format!("Only lists can be joined, and \"{}\" is {}.", sub3, c.words(&a03, false))))?;
                self.eq(&ts[1], &text_t(), m("What goes between the items must be text."))?;
                Ok(text_t())
            }
            "or_else" => {
                let inner = self.new();
                let (x0, a00) = (args[0].clone(), a0.clone());
                self.eq(
                    &a0,
                    &maybe_t(inner.clone()),
                    Rc::new(move |c| format!("\"{}\" is {}, which can't be nothing, so it needs no \"defaulting to\".", en(&x0), c.words(&a00, false))),
                )?;
                let e3 = e.clone();
                self.flow(
                    ts[1].clone(),
                    inner.clone(),
                    Rc::new(move |c, s, d| format!("\"{}\" needs {} after \"defaulting to\", not {}.", en(&e3), c.words(d, false), c.words(s, false))),
                )?;
                Ok(inner)
            }
            _ if n.strip_prefix("json_").map_or(false, |w| crate::dates::JSON_WANTS.contains(&w)) => {
                for t in &ts {
                    let e3 = e.clone();
                    self.eq(t, &text_t(), Rc::new(move |_| format!("\"{}\" needs a path and JSON, both text.", en(&e3))))?;
                }
                Ok(match &n[5..] {
                    "int" => int(),
                    "float" => float(),
                    "bool" => boolean(),
                    "items" | "keys" | "texts" => list_t(text_t()),
                    "ints" => list_t(int()),
                    "floats" => list_t(float()),
                    _ => text_t(),
                })
            }
            _ if n == "moment_now" || ["in_zone", "date_format", "date_read"].contains(&n) || date_unit(n).is_some() => {
                let count = n.ends_with("_after") || n.ends_with("_before");
                for (k, t) in ts.iter().enumerate() {
                    let e3 = e.clone();
                    let msg: Msg = if count && k == 1 {
                        Rc::new(move |_| format!("\"{}\" needs a date (text like \"2026-12-01\") and a whole number.", en(&e3)))
                    } else {
                        Rc::new(move |_| format!("\"{}\" works with dates written as text, like \"2026-12-01\".", en(&e3)))
                    };
                    self.eq(t, &if count && k == 1 { int() } else { text_t() }, msg)?;
                }
                // a date written in the program is checked when compiling
                for (k, arg) in args.iter().enumerate() {
                    if let Ex::Text(s) = &arg.k {
                        if (k == 0 || n.ends_with("_between")) && n != "date_read" && !crate::dates::is_moment(s) {
                            return self.fail(format!("The date \"{}\" is not understood. Write it like 2026-12-01 or 2026-12-01T10:30:00.", s));
                        }
                    }
                }
                Ok(if n.ends_with("_between") { int() } else { text_t() })
            }
            "pattern_all" | "pattern_replace" => {
                for t in &ts {
                    let e3 = e.clone();
                    self.eq(t, &text_t(), Rc::new(move |_| format!("\"{}\" works with texts only.", en(&e3))))?;
                }
                self.check_pattern(&args[if n == "pattern_all" { 0 } else { 1 }], false)?;
                Ok(if n == "pattern_all" { list_t(text_t()) } else { text_t() })
            }
            "replace" | "position" => {
                for t in &ts {
                    let e3 = e.clone();
                    self.eq(t, &text_t(), Rc::new(move |_| format!("\"{}\" works with texts only.", en(&e3))))?;
                }
                Ok(if n == "replace" { text_t() } else { int() })
            }
            "to_int" | "to_float" => {
                let to_float = n == "to_float";
                self.when_known(
                    a0,
                    move |c, k| {
                        if (k.name.starts_with("Money:") && to_float) || ["Text", "Int", "Float", "Ratio"].contains(&k.name.as_str()) {
                            Ok(())
                        } else {
                            let w = c.wc(&k, false);
                            let mut ch = w.chars();
                            let cap = ch.next().map(|f| f.to_uppercase().collect::<String>() + &ch.as_str().to_lowercase()).unwrap_or_default();
                            c.fail(format!("{} can't be turned into a number.", cap))
                        }
                    },
                    None,
                    false,
                )?;
                Ok(if n == "to_int" { int() } else { float() })
            }
            "api_resource" | "api_typed" | "api_owned" | "api_workspace" => Ok(text_t()),
            "owned_acl" | "workspace_acl" => {
                for t in &ts[1..] {
                    self.eq(t,&text_t(),m("An owned record route uses text configuration."))?;
                }
                Ok(a0)
            }
            "to_text" | "to_json" | "api_data" => {
                self.rounded(a0)?;
                Ok(text_t())
            }
            "api_schema" => Ok(text_t()),
            "is_number" => {
                let (sub3, a03) = (sub.clone(), a0.clone());
                self.eq(
                    &a0,
                    &text_t(),
                    Rc::new(move |c| format!("Only text can be checked for being a number, and \"{}\" is {}.", sub3, c.words(&a03, false))),
                )?;
                Ok(boolean())
            }
            "file_text" | "file_exists" => {
                self.eq(&a0, &text_t(), m("A file name must be text in quotes."))?;
                Ok(if n == "file_text" { text_t() } else { boolean() })
            }
            "arguments" => Ok(list_t(text_t())),
            "now" => Ok(kind_con(&self.kinds["moment"])),
            "timestamp" | "millis" | "exit_code" => Ok(int()),
            "new_id" => Ok(text_t()),
            "new_id_like" => {
                let (sub3, a03) = (sub.clone(), a0.clone());
                self.eq(
                    &a0,
                    &text_t(),
                    Rc::new(move |c| format!("What comes before a new id is text, like \"ZK-\", but \"{}\" is {}.", sub3, c.words(&a03, false))),
                )?;
                Ok(text_t())
            }
            "sin" | "cos" | "tan" | "log" => {
                self.numeric(a0, num_msg)?;
                Ok(float())
            }
            "random_float" => {
                for t in ts {
                    self.numeric(t, m("A random decimal needs numbers on both ends."))?;
                }
                Ok(float())
            }
            "code" | "env" | "fetch" | "fetch_with" | "run_output" | "run" => {
                self.eq(&a0, &text_t(), needs_text())?;
                Ok(if n == "code" || n == "run" { int() } else { text_t() })
            }
            "setting" => Ok(mk("Secret", vec![])),
            "email" => {
                for t in &ts {
                    self.eq(t, &text_t(), m("An email address, subject and body must be text."))?;
                }
                Ok(int())
            }
            "fetch_header" | "post_header" => {
                let address = if n == "fetch_header" { &ts[0] } else { &ts[1] };
                self.eq(address, &text_t(), m("An address must be text in quotes."))?;
                let value = ts.last().unwrap();
                if !self.con(value).is_some_and(|t| t.name == "Secret") {
                    self.eq(value, &text_t(), m("A request header value must be text or a setting."))?;
                }
                Ok(text_t())
            }
            "char" => {
                self.eq(&a0, &int(), m("A letter code must be a whole number."))?;
                Ok(text_t())
            }
            "post" | "post_with" => {
                self.eq(&ts[1], &text_t(), m("An address must be text in quotes."))?;
                Ok(text_t())
            }
            "pad" | "pad_left" | "repeat_text" | "decimals" => {
                if n == "repeat_text" {
                    let (sub3, a03) = (sub.clone(), a0.clone());
                    self.eq(&a0, &text_t(), Rc::new(move |c| format!("Only text can be repeated, and \"{}\" is {}.", sub3, c.words(&a03, false))))?;
                }
                if n == "decimals" {
                    self.numeric_ex(a0, num_msg, true)?;
                }
                self.eq(&ts[1], &int(), m("The width or number of decimals must be a whole number."))?;
                Ok(text_t())
            }
            "cancel_pending" => {
                let value = self.new();
                self.eq(&a0, &job_t(value), m("Only background work can be cancelled."))?;
                Ok(int())
            }
            "wait" => {
                self.numeric(a0, m("How long to wait must be a number."))?;
                Ok(int())
            }
            "known" => {
                let v = self.new();
                let sub3 = sub.clone();
                self.eq(&a0, &map_t(ts[1].clone(), v), Rc::new(move |_| format!("\"{}\" is not a table.", sub3)))?;
                Ok(boolean())
            }
            "raise_record" => {
                self.when_known(ts[1].clone(), |c, k| {
                    if k.name.starts_with("Kind:") { Ok(()) } else { c.fail("An error payload must be a record.") }
                }, None, false)?;
                Ok(int())
            }
            "catch_record" => {
                let Ex::Text(name) = &args[0].k else { unreachable!() };
                self.ensure_kind(name);
                Ok(kind_con(&self.kinds[name]))
            }
            "kind_name" | "error_kind" => Ok(text_t()),
            "mfa_refresh" => Ok(int()),
            "web_is" | "every" | "web_csrf" | "oidc_current" => Ok(boolean()),
            "enable_uploads" => Ok(int()),
            "https" => {
                if !self.site {
                    return self.fail("HTTPS needs a site or an app with a request rule.");
                }
                Ok(int())
            }
            "signin_allowed" | "signin_result" => {
                self.eq(&a0, &text_t(), m("The sign-in name must be text."))?;
                Ok(if n == "signin_allowed" { boolean() } else { int() })
            }
            "form_token" => {
                if !self.site {
                    return self.fail("\"the form token\" works inside a site or app request.");
                }
                self.bot_word("the form token")?;
                Ok(text_t())
            }
            "visitor_zone" => {
                if !self.site {
                    return self.fail("\"their time zone\" works inside a site or app request.");
                }
                self.bot_word("their time zone")?;
                Ok(text_t())
            }
            "has_upload" => Ok(boolean()),
            "keep_upload" => Ok(text_t()),
            "form_choice" => {
                self.eq(&ts[1], &list_t(text_t()), m("Choice options must be texts."))?;
                Ok(text_t())
            }
            "app_piece" => {
                // a part of an app's screen, drawn as HTML (the app section of parser.rs makes these)
                self.eq(&ts[1], &list_t(text_t()), Rc::new(|_| "internal: the parts of an app piece are texts".to_string()))?;
                Ok(text_t())
            }
            "app_name" => Ok(int()),
            "serve_files" => {
                let e3 = e.clone();
                self.eq(&a0, &text_t(), Rc::new(move |_| format!("The folder in \"{}\" is text, like \"public\".", en(&e3))))?;
                Ok(int())
            }
            "as_one_undo" | "indexed_undo" => Ok(int()),
            "new_visit" => {
                self.bot_word("start a new visit")?;
                Ok(int())
            }
            "request_body" | "request_header" | "web_status" | "web_signature" => {
                let what = match n {
                    "request_body" => "the body of the request",
                    "request_header" => "the header",
                    "web_status" => "reply with status",
                    _ => "verifying the signature",
                };
                if !self.site {
                    return self.fail(format!("\"{}\" works inside a site or app request.", what));
                }
                self.bot_word(what)?;
                if n == "web_signature" {
                    if !self.con(&ts[1]).is_some_and(|t| t.name == "Secret") {
                        self.eq(&ts[1], &text_t(), m("The signature key must be text."))?;
                    }
                    return Ok(boolean());
                }
                Ok(if n == "web_status" { int() } else { text_t() })
            }
            "body_form_valid" | "body_form_has" => Ok(boolean()),
            "body_form_value" => Ok(text_t()),
            "form_value" | "request_path" | "redirect" => {
                self.bot_word(match n {
                    "form_value" => "the form field",
                    "request_path" => "the request path",
                    _ => "go to",
                })?;
                if !args.is_empty() {
                    self.eq(&a0, &text_t(), needs_text())?;
                }
                Ok(if n == "redirect" { int() } else { text_t() })
            }
            "html" => {
                self.rounded(a0)?;
                Ok(text_t())
            }
            "fill" => {
                let (sub3, a03) = (sub.clone(), a0.clone());
                self.eq(&a0, &text_t(), Rc::new(move |c| format!("Only text can be filled in, and \"{}\" is {}.", sub3, c.words(&a03, false))))?;
                let v = self.new();
                let what = en(&args[1]);
                self.eq(&ts[1], &map_t(text_t(), v), Rc::new(move |_| format!("\"{}\" must be a table from texts to values.", what)))?;
                Ok(text_t())
            }
            "db_rows" | "db_keep" | "db_keep_pair" | "db_indexes" => {
                for t in &ts {
                    self.eq(t, &text_t(), m("A database file, its table and the rows are text."))?;
                }
                Ok(if n == "db_rows" { text_t() } else { int() })
            }
            "redis_get" | "redis_set" | "redis_delete" => {
                for (i, t) in ts.iter().enumerate() {
                    if (n == "redis_set" && matches!(i, 3 | 4)) || (n != "redis_set" && i == 2) {
                        self.eq(t, &int(), m("Redis TTL and timeout must be whole milliseconds."))?;
                    } else {
                        self.eq(t, &text_t(), m("Redis endpoint, key, value and password must be text."))?;
                    }
                }
                Ok(if n == "redis_get" { maybe_t(text_t()) } else { int() })
            }
            "db_page" => {
                for t in &ts[..5] {
                    self.eq(t,&text_t(),m("Page names and the filter value must be text."))?;
                }
                if ts.len()==7 {
                    self.when_known(ts[5].clone(), |c,t| {
                        if ["Int","Float","Text"].contains(&t.name.as_str()) { Ok(()) }
                        else { c.fail("A page sort cursor must be a number or text.") }
                    },None,false)?;
                    self.eq(&ts[6],&int(),m("A page key cursor must be a whole number."))?;
                }
                Ok(text_t())
            }
            "db_query" => {
                for t in &ts[..2] {
                    self.eq(t, &text_t(), m("The query and the database file must be text in quotes."))?;
                }
                for t in ts[2..].to_vec() {
                    self.when_known(
                        t,
                        |c, k| {
                            if ["Int", "Float", "Text", "Bool"].contains(&k.name.as_str()) || k.name.starts_with("Money:") {
                                Ok(())
                            } else {
                                c.fail("A value for a query must be a number, text, yes/no or money.")
                            }
                        },
                        None,
                        false,
                    )?;
                }
                Ok(text_t())
            }
            _ => self.fail(format!("internal: unknown builtin {}", n)),
        }
    }

    // ── statements ──

    fn target_type(&mut self, t: &E) -> Res<Ty> {
        if let Ex::Index { .. } = &t.k {
            let ty = self.index(t, true)?;
            self.types.insert(t.id, ty.clone());
            return Ok(ty);
        }
        self.expr(t)
    }

    fn block(&mut self, body: &[S]) -> Res<()> {
        for s in body {
            if s.line > 0 {
                self.line = s.line;
                self.file = s.file.clone();
            }
            self.stmt(s)?;
        }
        Ok(())
    }

    fn lp(&mut self, body: &Body) -> Res<()> {
        self.loops += 1;
        let b = body.borrow().clone();
        self.block(&b)?;
        self.loops -= 1;
        Ok(())
    }

    fn yes_no(&mut self, cond: &E) -> Res<()> {
        let t = self.expr(cond)?;
        let c2 = cond.clone();
        self.eq(&t, &boolean(), Rc::new(move |_| format!("\"{}\" is not a yes/no question.", en(&c2))))
    }

    fn stmt(&mut self, s: &S) -> Res<()> {
        match &s.k {
            St::Assign { target, expr } => {
                let tt = self.target_type(target)?;
                let vt = self.expr(expr)?;
                let t2 = target.clone();
                self.flow(
                    vt,
                    tt,
                    Rc::new(move |c, a, b| {
                        let hint = if c.is_name(a, "Float") && c.is_name(b, "Int") {
                            " Write the first value as a decimal, for example 0.0."
                        } else {
                            ""
                        };
                        format!("\"{}\" holds {}, so it can't become {}.{}", en(&t2), c.words(b, false), c.words(a, false), hint)
                    }),
                )?;
            }
            St::AddTo { .. } => self.add_to(s)?,
            St::Print(parts) => {
                for p in parts {
                    let t = self.expr(p)?;
                    self.rounded(t)?;
                }
            }
            St::WriteFile { path, parts, .. } => {
                let t = self.expr(path)?;
                self.eq(&t, &text_t(), m("A file name must be text in quotes."))?;
                for p in parts {
                    self.expr(p)?;
                }
            }
            St::Reply { parts, buttons } => {
                self.bot_word("reply")?;
                for p in parts {
                    let t = self.expr(p)?;
                    self.rounded(t)?;
                }
                for b in buttons {
                    let t = self.expr(b)?;
                    self.eq(&t, &text_t(), m("Button labels must be text in quotes."))?;
                }
            }
            St::Repeat { count, body } => {
                let t = self.expr(count)?;
                self.eq(&t, &int(), m("The number of times must be a whole number."))?;
                self.lp(body)?;
            }
            St::While { cond, body } => {
                self.yes_no(cond)?;
                self.lp(body)?;
            }
            St::ForEach { var, items, body, .. } => {
                let it = self.expr(items)?;
                let vt = self.target_type(var)?;
                let (s2, items2) = (s.clone(), items.clone());
                let display = var.var().map(|v| v.display.clone()).unwrap_or_default();
                self.when_known(
                    it,
                    move |c, k| {
                        let set = |x: &str| {
                            if let St::ForEach { kind, .. } = &s2.k {
                                *kind.borrow_mut() = x.to_string();
                            }
                        };
                        let (d2, vt2) = (display.clone(), vt.clone());
                        let msg: Msg = Rc::new(move |c| format!("\"{}\" already holds {}.", d2, c.words(&vt2, false)));
                        match k.name.as_str() {
                            "List" => {
                                set("list");
                                c.eq(&vt, &k.args[0], msg)
                            }
                            "Text" => {
                                set("text");
                                c.eq(&vt, &text_t(), msg)
                            }
                            "Map" => {
                                set("map");
                                c.eq(&vt, &k.args[0], msg)
                            }
                            _ => c.fail(format!(
                                "I can only go through a list, a text or a table, and \"{}\" is {}.",
                                en(&items2),
                                c.wc(&k, false)
                            )),
                        }
                    },
                    None,
                    false,
                )?;
                self.lp(body)?;
            }
            St::ForRange { var, start, end, body, .. } => {
                let vt = self.target_type(var)?;
                let display = var.var().map(|v| v.display.clone()).unwrap_or_default();
                self.eq(&vt, &int(), Rc::new(move |_| format!("\"{}\" already holds something else.", display)))?;
                for x in [start, end] {
                    let t = self.expr(x)?;
                    self.eq(&t, &int(), m("Counting goes from one whole number to another."))?;
                }
                self.lp(body)?;
            }
            St::If { cond, then, else_ } => {
                self.yes_no(cond)?;
                let t = then.borrow().clone();
                self.block(&t)?;
                let e = else_.borrow().clone().unwrap_or_default();
                self.block(&e)?;
            }
            St::Break | St::Continue => {
                if self.loops == 0 {
                    let what = if matches!(s.k, St::Break) { "stop the loop" } else { "skip to the next one" };
                    return self.fail(format!("\"{}\" only works inside a repeat or \"for every\".", what));
                }
            }
            St::Exit => {}
            St::Return(e) => self.give_back(e)?,
            St::RemoveValue { items, value } => {
                let it = self.expr(items)?;
                let v = self.expr(value)?;
                let el = self.new();
                let (i2, it2) = (items.clone(), it.clone());
                self.eq(
                    &it,
                    &list_t(el.clone()),
                    Rc::new(move |c| format!("I can only remove things from a list, and \"{}\" is {}.", en(&i2), c.words(&it2, false))),
                )?;
                let (i3, el3, v3) = (items.clone(), el.clone(), v.clone());
                self.same_kind(
                    v,
                    el,
                    Rc::new(move |c| format!("\"{}\" holds {}, not {}.", en(&i3), c.words(&el3, true), c.words(&v3, true))),
                )?;
            }
            St::RemoveAt { items, index } => {
                let it = self.expr(items)?;
                let v = self.new();
                let i2 = items.clone();
                self.eq(&it, &list_t(v), Rc::new(move |_| format!("\"{}\" is not a list.", en(&i2))))?;
                let t = self.expr(index)?;
                self.eq(&t, &int(), m("Item positions must be whole numbers."))?;
            }
            St::RemoveKey { table, key } => {
                let tt = self.expr(table)?;
                let kt = self.expr(key)?;
                let v = self.new();
                let t2 = table.clone();
                self.eq(&tt, &map_t(kt, v), Rc::new(move |_| format!("\"{}\" is not a table.", en(&t2))))?;
            }
            St::CopyFile(xs) => {
                for (i, x) in xs.iter().enumerate() {
                    let t = self.expr(x)?;
                    if i < 2 {
                        self.eq(&t, &text_t(), m("A file name must be text in quotes."))?;
                    } else {
                        self.eq(&t, &int(), m("Byte counts must be whole numbers."))?;
                    }
                }
            }
            St::DeleteFile(p) => {
                let t = self.expr(p)?;
                self.eq(&t, &text_t(), m("A file name must be text in quotes."))?;
            }
            St::Sort { items, var: Some(var), key: Some(key), .. } => {
                self.each_item(var, items)?;
                let kt = self.expr(key)?;
                self.sortable(kt)?;
            }
            St::Try { body, handler } => {
                let b = body.borrow().clone();
                if is_as_one(s) && cancels_work(&b, &mut HashSet::new()) {
                    return self.fail("Cancellation cannot be undone in one change.");
                }
                self.block(&b)?;
                let h = handler.borrow().clone().unwrap_or_default();
                self.block(&h)?;
            }
            St::Eval(e) => {
                self.expr(e)?;
            }
            St::Fail(parts, _) => {
                for p in parts {
                    self.expr(p)?;
                }
            }
            St::Sort { items, .. } | St::Reverse(items) => {
                let el = self.new();
                let it = self.expr(items)?;
                let (i2, it2) = (items.clone(), it.clone());
                self.eq(
                    &it,
                    &list_t(el.clone()),
                    Rc::new(move |c| format!("Only lists can be sorted or reversed, and \"{}\" is {}.", en(&i2), c.words(&it2, false))),
                )?;
                if matches!(s.k, St::Sort { .. }) {
                    self.when_known(
                        el,
                        |c, k| {
                            if ["Int", "Float", "Text", "Bool", "Ratio"].contains(&k.name.as_str()) || k.name.starts_with("Money:") {
                                Ok(())
                            } else {
                                c.fail(format!("I can't sort {}.", c.wc(&k, true)))
                            }
                        },
                        None,
                        false,
                    )?;
                }
            }
            St::Ask { prompt, target } => {
                if self.in_handler {
                    return self.fail("\"ask\" waits for someone typing in a terminal, so it can't be used in a bot.");
                }
                self.expr(prompt)?;
                let t = self.target_type(target)?;
                let t2 = t.clone();
                self.when_known(
                    t,
                    |c, k| {
                        if ["Text", "Int", "Float"].contains(&k.name.as_str()) {
                            Ok(())
                        } else {
                            c.fail(format!("An answer can be text or a number, not {}.", c.wc(&k, false)))
                        }
                    },
                    Some(Box::new(move |c| c.eq(&t2, &text_t(), m("")))),
                    true,
                )?;
            }
            St::CallStmt(c) => {
                self.expr(c)?;
            }
            St::Persist(p) => {
                let t = self.expr(p)?;
                self.eq(&t, &text_t(), m("A file name must be text in quotes."))?;
                self.persist = Some(s.clone());
            }
            St::Handler { cond, body } => {
                let job = is_job(s);
                self.handlers = true;
                self.in_handler = !job;
                self.in_job = job;
                let t = self.expr(cond)?;
                self.eq(&t, &boolean(), m(""))?;
                let b = body.borrow().clone();
                self.block(&b)?;
                self.in_handler = false;
                self.in_job = false;
            }
            St::FuncDef(sig) => {
                if !self.generic.contains(&sig.name) {
                    self.function(sig)?;
                }
            }
        }
        Ok(())
    }

    fn add_to(&mut self, s: &S) -> Res<()> {
        let (target, expr, create) = match &s.k {
            St::AddTo { target, expr, create, .. } => (target.clone(), expr.clone(), *create),
            _ => unreachable!(),
        };
        let tt = self.target_type(&target)?;
        let vt = self.expr(&expr)?;
        let msg: Msg2 = {
            let t = target.clone();
            Rc::new(move |c, a, b| format!("I can't add {} to \"{}\", which is {}.", c.words(a, false), en(&t), c.words(b, false)))
        };
        fn as_kind(c: &mut Checker, s: &S, kind: &str, tt: &Ty, vt: &Ty, msg: &Msg2, target: &E) -> Res<()> {
            if let St::AddTo { kind: k, .. } = &s.k {
                *k.borrow_mut() = kind.to_string();
            }
            let fixed: Msg = {
                let (tt, vt, msg) = (tt.clone(), vt.clone(), msg.clone());
                Rc::new(move |c| msg(c, &vt, &tt))
            };
            match kind {
                "num" => {
                    c.numeric_ex(vt.clone(), fixed, true)?;
                    c.flow(vt.clone(), tt.clone(), msg.clone())
                }
                "list" => {
                    let el = c.new();
                    c.eq(tt, &list_t(el.clone()), fixed)?;
                    let t2 = target.clone();
                    let joined = match &s.k {
                        St::AddTo { expr, .. } => joined_in_fields(expr),
                        _ => String::new(),
                    };
                    c.flow(
                        vt.clone(),
                        el,
                        Rc::new(move |c, a, b| {
                            format!("\"{}\" is a list of {}, so {} can't go into it.{}", en(&t2), c.words(b, true), c.words(a, false), joined)
                        }),
                    )
                }
                _ => c.eq(vt, &text_t(), fixed),
            }
        }
        fn step(c: &mut Checker, s: &S, tt: &Ty, vt: &Ty, msg: &Msg2, target: &E, create: bool, fin: bool) -> Res<bool> {
            let t = c.prune(tt);
            match &t {
                Ty::C(k) => {
                    match k.name.as_str() {
                        "Int" | "Float" | "Ratio" => as_kind(c, s, "num", tt, vt, msg, target)?,
                        "List" => as_kind(c, s, "list", tt, vt, msg, target)?,
                        "Text" => as_kind(c, s, "text", tt, vt, msg, target)?,
                        _ => return c.fail(msg(c, vt, tt)),
                    }
                    return Ok(true);
                }
                Ty::V(i) => {
                    if c.tv[*i].int || c.tv[*i].float || c.tv[*i].ratio {
                        as_kind(c, s, "num", tt, vt, msg, target)?;
                        return Ok(true);
                    }
                }
            }
            if let Some(v) = c.con(vt) {
                if numeric_name(&v.name) || create || fin {
                    as_kind(c, s, if numeric_name(&v.name) { "num" } else { "list" }, tt, vt, msg, target)?;
                    return Ok(true);
                }
            }
            if fin {
                as_kind(c, s, "num", tt, vt, msg, target)?;
                return Ok(true);
            }
            Ok(false)
        }
        if !step(self, s, &tt, &vt, &msg, &target, create, false)? {
            let s = s.clone();
            self.defer(Box::new(move |c, fin| step(c, &s, &tt, &vt, &msg, &target, create, fin)), false);
        }
        Ok(())
    }

    fn return_message(&self, sig: &FuncSig, fallback: Msg2) -> Msg2 {
        let Some(contract) = self.contracts.get(&sig.name).cloned() else { return fallback };
        let display = sig.display.clone();
        Rc::new(move |c, a, b| format!("Contract \"{contract}\": \"{display}\" gives back {}, expected {}.",
                                     c.words(a, false), c.words(b, false)))
    }

    fn give_back(&mut self, e: &Option<E>) -> Res<()> {
        let func = match &self.func {
            None => return self.fail("\"give back\" only works inside a definition that starts with \"to find\"."),
            Some(f) => f.clone(),
        };
        if !func.returns {
            if e.is_some() {
                return self.fail(format!(
                    "\"{}\" is a command, so it can't give back a value. Start the definition with \"to find\" to make it give back a value.",
                    func.display
                ));
            }
            return Ok(());
        }
        let e = match e {
            None => return self.fail(format!("\"{}\" has to give back a value, for example: give back the total.", func.display)),
            Some(e) => e,
        };
        let t = self.expr(e)?;
        self.flow_return(&func, t)
    }

    fn flow_return(&mut self, func: &Sig, t: Ty) -> Res<()> {
        let display = func.display.clone();
        self.ensure_sig(&func.name);
        let r = self.ret[&func.name].clone();
        self.flow(
            t,
            r,
            self.return_message(func, Rc::new(move |c, a, b| {
                format!("\"{}\" gives back {} here and {} elsewhere.", display, c.words(a, false), c.words(b, false))
            })),
        )
    }

    fn replay_function(&mut self, sig: &Sig) -> Option<Res<()>> {
        let replay = self.recipe_replay.as_ref()?;
        let (digest, recipe) = replay.issued.get(&recipe_key(sig))?;
        if replay.sources.get(&sig.file) != Some(digest) || describe_recipe(sig).as_ref() != Some(recipe) {
            return None;
        }
        replay.trace.borrow_mut().push(sig.file.clone());
        let recipe = recipe.clone();
        self.func = Some(sig.clone());
        self.ensure_sig(&sig.name);
        let param = self.params[&sig.name][0].clone();
        self.vars.insert(("local".into(), sig.name.clone(), recipe.binder), param.clone());
        self.line = recipe.line;
        self.file = recipe.file;
        let body = sig.body.borrow();
        let St::Return(Some(expr)) = &body[0].k else { unreachable!() };
        let result = (|| {
            let ty = if let Ex::Bin(_, left, right) = &expr.k {
                self.types.insert(left.id, param.clone());
                self.types.insert(right.id, int());
                let res = self.new();
                self.arith(expr.clone(), param, int(), res.clone())?;
                res
            } else {
                param
            };
            self.types.insert(expr.id, ty.clone());
            self.flow_return(sig, ty)
        })();
        self.func = None;
        Some(result)
    }

    fn sealed_function(&mut self, sig: &Sig) -> Option<Res<()>> {
        let ty = self.sealed.as_ref()?.get(&sig.origin.as_ref().unwrap_or(sig).name)?.clone();
        self.func = Some(sig.clone());
        self.ensure_sig(&sig.name);
        self.ret.insert(sig.name.clone(), ty.clone());
        let body = sig.body.borrow();
        let St::Return(Some(expr)) = &body[0].k else { unreachable!() };
        self.line = body[0].line;
        self.file = body[0].file.clone();
        let result = (|| {
            if matches!(expr.k, Ex::Call { .. }) {
                // Stock clone/rename ordering only; the provider's result is settled.
                self.expr(expr)?;
            }
            self.types.insert(expr.id, ty);
            Ok(())
        })();
        self.func = None;
        Some(result)
    }

    fn function(&mut self, sig: &Sig) -> Res<()> {
        if let Some(result) = self.sealed_function(sig) { return result; }
        if let Some(result) = self.replay_function(sig) { return result; }
        self.func = Some(sig.clone());
        self.ensure_sig(&sig.name);
        let ps = self.params[&sig.name].clone();
        for (name, t) in sig.params.iter().zip(ps) {
            self.vars.insert(("local".into(), sig.name.clone(), name.clone()), t);
        }
        let saved = self.loops;
        self.loops = 0;
        let b = sig.body.borrow().clone();
        self.block(&b)?;
        self.loops = saved;
        let result = self.vars.get(&("local".to_string(), sig.name.clone(), "result".to_string())).cloned();
        if sig.returns {
            let gives = walk_no_funcs(&b).iter().any(|x| matches!(&x.k, St::Return(Some(_))));
            if let Some(result) = result {
                let display = sig.display.clone();
                self.ensure_sig(&sig.name);
                let r = self.ret[&sig.name].clone();
                self.flow(
                    result,
                    r,
                    self.return_message(sig, Rc::new(move |c, a, b| {
                        format!("The result of \"{}\" is {} but it gives back {}.", display, c.words(a, false), c.words(b, false))
                    })),
                )?;
            } else if !gives {
                return Err(EngError::new(
                    format!("\"{}\" never gives back a value. Add \"give back ...\" or \"the result is ...\".", sig.display),
                    sig.line,
                    &sig.file,
                ));
            }
        }
        self.func = None;
        Ok(())
    }

    // ── solving ──

    /// Constraints are kept in the order they were made, so one is found by its id quickly.
    fn constraint_at(&self, id: u64) -> usize {
        self.deferred.binary_search_by_key(&id, |c| c.id).unwrap()
    }

    fn compact(&mut self) {
        self.deferred.retain(|c| !c.done);
    }

    fn run_constraint(&mut self, id: u64, fin: bool) -> Res<bool> {
        let pos = self.constraint_at(id);
        let mut step = self.deferred[pos].step.take().unwrap();
        let r = step(self, fin);
        let pos = self.constraint_at(id);
        match r {
            Ok(true) => {
                self.deferred[pos].done = true;
                Ok(true)
            }
            Ok(false) => {
                self.deferred[pos].step = Some(step);
                Ok(false)
            }
            Err(e) => Err(e),
        }
    }

    fn solve(&mut self) -> Res<()> {
        loop {
            let mut progress = true;
            while progress {
                progress = false;
                let ids: Vec<(u64, u32, String)> = self.deferred.iter().map(|c| (c.id, c.line, c.file.clone())).collect();
                for (id, line, file) in ids {
                    self.line = line;
                    self.file = file;
                    if self.run_constraint(id, false)? {
                        progress = true;
                    }
                }
                self.compact();
            }
            // numbers whose kind was only seen through stored values
            let mut bound = false;
            for i in 0..self.tv.len() {
                if let Ty::V(p) = self.prune(&Ty::V(i)) {
                    if Self::has_cands(&self.tv[p]) {
                        match self.settle_cands(&self.tv[p]) {
                            Some(t) => self.tv[p].r = Some(t),
                            None => {
                                let tv = &self.tv[p];
                                let mut names: Vec<String> = tv.kinds.iter().cloned().collect();
                                if tv.int {
                                    names.push("a whole number".into());
                                }
                                if tv.float {
                                    names.push("a decimal number".into());
                                }
                                if tv.ratio {
                                    names.push("an exact number".into());
                                }
                                names.sort();
                                return self.fail(format!(
                                    "{} are different kinds of things, so they can't be kept in one place. Describe a kind they are all kinds of, for example: a {} is a kind of thing.",
                                    names.join(" and "),
                                    names[0]
                                ));
                            }
                        }
                        bound = true;
                    }
                }
            }
            if bound {
                continue;
            }
            if self.deferred.is_empty() {
                break;
            }
            let mut order: Vec<(u64, u32, String, bool)> = self.deferred.iter().map(|c| (c.id, c.line, c.file.clone(), c.weak)).collect();
            order.sort_by_key(|c| c.3);
            let mut done = false;
            for (id, line, file, _) in order {
                self.line = line;
                self.file = file;
                if self.run_constraint(id, true)? {
                    done = true;
                    break;
                }
            }
            self.compact();
            if !done {
                let c = &self.deferred[0];
                return Err(EngError::new("I can't tell what kind of value this is. Give it a value first.", c.line, &c.file));
            }
        }
        for i in 0..self.tv.len() {
            if let Ty::V(p) = self.prune(&Ty::V(i)) {
                self.tv[p].r = Some(int());
            }
        }
        Ok(())
    }

    /// Solve what can be solved without guessing (used to find generic functions).
    fn settle(&mut self) -> Res<()> {
        let mut progress = true;
        while progress {
            progress = false;
            let ids: Vec<u64> = self.deferred.iter().map(|c| c.id).collect();
            for id in ids {
                if self.run_constraint(id, false)? {
                    progress = true;
                }
            }
            self.compact();
        }
        Ok(())
    }

    fn check_bot_calls(&mut self) -> Res<()> {
        let mut uses = self.direct_bot.clone();
        let mut changed = true;
        while changed {
            changed = false;
            for (caller, callee, _, _, _) in &self.calls {
                if let Some(caller) = caller {
                    if uses.contains(&callee.name) && !uses.contains(caller) {
                        uses.insert(caller.clone());
                        changed = true;
                    }
                }
            }
        }
        for sig in self.sigs.iter().chain(self.instances.iter()) {
            sig.uses_bot.set(uses.contains(&sig.name));
        }
        for (caller, callee, place, line, file) in &self.calls {
            if caller.is_none() && *place == 2 && uses.contains(&callee.name) {
                return Err(EngError::new(
                    format!("\"{}\" uses the visitor or answers them, and work on a schedule has no visitor.", callee.display),
                    *line,
                    file,
                ));
            }
            if caller.is_none() && *place == 0 && uses.contains(&callee.name) {
                return Err(EngError::new(
                    format!(
                        "\"{}\" answers Telegram messages, so it can only be used inside a \"when someone sends ...\" rule.",
                        callee.display
                    ),
                    *line,
                    file,
                ));
            }
        }
        if let Some(p) = &self.persist {
            if !self.handlers {
                return Err(EngError::new(
                    "\"Remember everything in\" works only in bots, programs with \"when someone sends ...\" rules.",
                    p.line,
                    &p.file,
                ));
            }
        }
        Ok(())
    }
}

/// Work done at the same time may only work out values: nothing it does may be seen outside of it. So it may
/// not print, ask, write files or run commands, and it may not change names, lists, tables or things that
/// existed before it started.
fn check_parallel(c: &Checker, prog: &[S]) -> Res<()> {
    struct P<'a> {
        prog: &'a [S],
        pure: HashMap<String, String>, // function name -> what it does that is seen outside, or ""
        background: bool,              // work in the background also may not read shared names
    }
    fn root_var(x: &E) -> Option<VarRef> {
        let mut x = x.clone();
        loop {
            let next = match &x.k {
                Ex::Var(v) => return Some(v.clone()),
                Ex::Index { container, .. } => container.clone(),
                Ex::Lookup { table, .. } => table.clone(),
                Ex::Field { obj, .. } => obj.clone(),
                _ => return None,
            };
            x = next;
        }
    }
    impl P<'_> {
        fn in_expr(&mut self, e: &E) -> String {
            let mut all = Vec::new();
            walk_expr(e, &mut all);
            for x in &all {
                match &x.k {
                    Ex::Builtin(n, _) if n == "cancel_pending" => return "cancel background work".into(),
                    Ex::Builtin(n, _) if n == "c_packet" => return "call a C packet function".into(),
                    Ex::Builtin(n, _) if n == "run" || n == "run_output" => return "run a command".into(),
                    Ex::Builtin(n, _) if matches!(n.as_str(), "redis_get" | "redis_set" | "redis_delete") => return "use Redis".into(),
                    Ex::Call { func, .. } => {
                        let sig = func.borrow().clone();
                        let why = self.in_func(&sig);
                        if !why.is_empty() {
                            return format!("{} in \"{}\"", why, sig.display);
                        }
                    }
                    Ex::Apply { .. } => {
                        let why = self.in_values();
                        if !why.is_empty() {
                            return why;
                        }
                    }
                    _ => {}
                }
            }
            String::new()
        }
        /// A function value could be any of those written in the program.
        fn in_values(&mut self) -> String {
            if !self.pure.contains_key("") {
                self.pure.insert(String::new(), String::new());
                for lam in lambdas_in(self.prog) {
                    if let Ex::Lambda { body, .. } = &lam.k {
                        let why = self.in_expr(body);
                        self.pure.insert(String::new(), why.clone());
                        if !why.is_empty() {
                            break;
                        }
                    }
                }
            }
            self.pure[""].clone()
        }
        fn in_func(&mut self, sig: &Sig) -> String {
            if let Some(w) = self.pure.get(&sig.name) {
                return w.clone();
            }
            self.pure.insert(sig.name.clone(), String::new()); // a function that calls itself is judged by the rest
            let mut why = String::new();
            if self.background {
                'found: for st in walk(&sig.body.borrow()) {
                    for top in stmt_exprs(&st) {
                        let mut all = Vec::new();
                        walk_expr(&top, &mut all);
                        for x in all {
                            if let Ex::Var(v) = &x.k {
                                if v.scope == "global" || v.scope == "user" {
                                    why = format!("read the shared name \"{}\"", if v.display.is_empty() { &v.name } else { &v.display });
                                    break 'found;
                                }
                            }
                        }
                    }
                }
            }
            for st in if why.is_empty() { walk(&sig.body.borrow()) } else { vec![] } {
                why = match &st.k {
                    St::Print(_) => "say something".into(),
                    St::Reply { .. } => "reply".into(),
                    St::WriteFile { .. } => "write to a file".into(),
                    St::CopyFile(_) => "copy a file".into(),
                    St::DeleteFile(_) => "delete a file".into(),
                    St::Ask { .. } => "ask the user".into(),
                    St::Persist(_) => "save the memory".into(),
                    St::Exit => "stop the program".into(),
                    St::Assign { target, .. }
                    | St::AddTo { target, .. }
                    | St::RemoveValue { items: target, .. }
                    | St::RemoveAt { items: target, .. }
                    | St::RemoveKey { table: target, .. }
                    | St::Sort { items: target, .. }
                    | St::Reverse(target) => match root_var(target) {
                        Some(v) if v.scope != "local" || sig.params.contains(&v.name) => format!("change \"{}\"", en(target)),
                        _ => String::new(),
                    },
                    _ => String::new(),
                };
                if why.is_empty() {
                    for e in stmt_exprs(&st) {
                        why = self.in_expr(&e);
                        if !why.is_empty() {
                            break;
                        }
                    }
                }
                if !why.is_empty() {
                    break;
                }
            }
            self.pure.insert(sig.name.clone(), why.clone());
            why
        }
    }
    let mut p = P { prog, pure: HashMap::new(), background: false };
    for (e, line, file) in &c.parallel {
        if let Ex::Parallel { value, keep, .. } = &e.k {
            for lam in [value, keep].into_iter().flatten() {
                if let Ex::Lambda { body, .. } = &lam.k {
                    let why = p.in_expr(body);
                    if !why.is_empty() {
                        return Err(EngError::new(
                            format!(
                                "Work done at the same time may only work out values, but here it would {}. Do that after the work is done, with the values it gives back.",
                                why
                            ),
                            *line,
                            file,
                        ));
                    }
                }
            }
        }
    }
    p.background = true;
    p.pure.clear();
    for (e, line, file) in &c.parallel {
        if let Ex::Background(work) = &e.k {
            if let Ex::Lambda { body, .. } = &work.k {
                let why = p.in_expr(body);
                if !why.is_empty() {
                    return Err(EngError::new(
                        format!(
                            "Work in the background may only work out values from what it is given, but here it would {}. Pass what it needs into it, and do the rest after \"the result of\".",
                            why
                        ),
                        *line,
                        file,
                    ));
                }
            }
        }
    }
    Ok(())
}

fn walk_no_funcs(body: &[S]) -> Vec<S> {
    let mut out = Vec::new();
    walk_stmts(body, false, &mut out);
    out
}

/// The result of type checking, as the backends see it.
pub struct Types {
    c: Checker,
    pub api_schema: String,
    pub api_versions: std::collections::BTreeMap<String, String>,
    pub settings: Vec<String>,
}

impl Types {
    /// A type in words, as in messages: "a whole number", "a list of texts".
    pub fn words(&self, t: &Ty) -> String {
        self.c.words(t, false)
    }

    pub fn of(&self, e: &Expr) -> Ty {
        self.c.deep(&self.c.ty(e))
    }

    /// How arithmetic with money works out: money | exact | ratio (None for plain numbers).
    pub fn money(&self, e: &Expr) -> Option<String> {
        self.c.money.get(&e.id).cloned()
    }

    pub fn currencies(&self) -> &IndexMap<String, (String, u32)> {
        &self.c.currencies
    }

    pub fn kinds(&self) -> &IndexMap<String, Kind> {
        &self.c.kinds
    }

    pub fn kind_fields(&self, kind: &KindInfo) -> Vec<(String, Ty)> {
        kind.fields.iter().map(|f| (f.clone(), self.c.deep(&self.c.kind_fields[&kind.name][f]))).collect()
    }

    /// (name, function, type) of every variable of a scope, in the order they were first met.
    pub fn variables(&self, scope: &str) -> Vec<(String, String, Ty)> {
        self.c.vars.iter().filter(|(k, _)| k.0 == scope).map(|(k, t)| (k.2.clone(), k.1.clone(), self.c.deep(t))).collect()
    }

    pub fn documentation_types(&self, sig: &FuncSig) -> (Vec<String>, String) {
        let generic = || String::from("inferred at the call site");
        let params = self.c.params.get(&sig.name).map(|types|
            types.iter().map(|t| self.words(&self.c.deep(t))).collect())
            .unwrap_or_else(|| (0..sig.params.len()).map(|_| generic()).collect());
        let ret = if sig.returns { self.c.ret.get(&sig.name).map(|t| self.words(&self.c.deep(t))).unwrap_or_else(generic) }
            else { "no value (command)".to_string() };
        (params, ret)
    }

    pub fn param_types(&self, sig: &FuncSig) -> Vec<Ty> {
        self.c.params[&sig.name].iter().map(|t| self.c.deep(t)).collect()
    }

    pub fn ret_type(&self, sig: &FuncSig) -> Ty {
        self.c.deep(&self.c.ret[&sig.name])
    }

    /// Short type code the runtime uses for printing and saving: i f s b, L<item>, M<key><value>,
    /// K<kind number>. (a thing of a declared kind).
    pub fn desc(&self, t: &Ty) -> String {
        let c = t.c();
        if let Some(k) = c.name.strip_prefix("Kind:") {
            return format!("K{}.", self.c.kinds[k].id.get());
        }
        match c.name.as_str() {
            "Int" => "i".into(),
            "Float" => "f".into(),
            "Text" => "s".into(),
            "Bool" => "b".into(),
            "Function" => "F".into(),
            "Ratio" => "R".into(),
            "Job" => "J".into(),
            "Maybe" => format!("?{}", self.desc(&c.args[0])),
            n if n.starts_with("Money:") => {
                let (name, digits) = &self.c.currencies[&n[6..]];
                format!("C{}{}.", digits, name)
            }
            "List" => format!("L{}", self.desc(&c.args[0])),
            _ => format!("M{}{}", self.desc(&c.args[0]), self.desc(&c.args[1])),
        }
    }
}

/// Functions whose values stay open after checking the body on its own: they work with any type.
fn find_generic(funcs: &Funcs, replay: &Option<RecipeReplay>) -> HashSet<String> {
    let mut generic = HashSet::new();
    let shared = Shared::of(funcs);
    for sig in &funcs.sigs {
        let mut scratch = Checker::make(&shared, HashSet::new(), true);
        scratch.recipe_replay = replay.clone();
        if scratch.function(sig).is_err() || scratch.settle().is_err() {
            continue;
        }
        scratch.ensure_sig(&sig.name);
        let mut ts = scratch.params[&sig.name].clone();
        if sig.returns {
            ts.push(scratch.ret[&sig.name].clone());
        }
        if ts.iter().any(|t| scratch.has_tvar(t)) {
            generic.insert(sig.name.clone());
        }
    }
    generic
}

/// Direct top-level projections propagate read-only status. Reject other escapes.
fn check_snapshots(prog: &[S]) -> Res<()> {
    type Frozen = HashMap<String, S>;
    fn mentions(e: &E, frozen: &Frozen) -> bool {
        let mut nodes = vec![];
        walk_expr(e, &mut nodes);
        nodes.iter().any(|x| matches!(&x.k, Ex::Var(v) if v.scope == "global" && frozen.contains_key(&v.name)))
    }
    fn path(e: &E, frozen: &Frozen) -> bool {
        match &e.k {
            Ex::Var(v) => v.scope == "global" && frozen.contains_key(&v.name),
            Ex::Field { obj, .. } => path(obj, frozen),
            Ex::Index { container, index, .. } => path(container, frozen) && !index.as_ref().is_some_and(|x| mentions(x, frozen)),
            Ex::Lookup { table, key, or_zero: false } => path(table, frozen) && !mentions(key, frozen),
            _ => false,
        }
    }
    fn readable(e: &E, frozen: &Frozen) -> bool {
        !mentions(e, frozen) || path(e, frozen)
            || matches!(&e.k, Ex::Builtin(n, xs) if matches!(n.as_str(), "length" | "buffer_get" | "buffer_slice" | "buffer_read_int" | "buffer_read_float") && path(&xs[0], frozen) && !xs[1..].iter().any(|a| mentions(a, frozen)))
    }
    let mut frozen = Frozen::new();
    let mut all = vec![];
    walk_stmts(prog, true, &mut all);
    for s in &all {
        if let St::Assign { target, expr } = &s.k {
            if matches!(&expr.k, Ex::Builtin(n, _) if n == "graph_snapshot") {
                if let Ex::Var(v) = &target.k {
                    if v.scope == "global" && prog.iter().any(|p| Rc::ptr_eq(p, s)) {
                        frozen.insert(v.name.clone(), s.clone());
                        continue;
                    }
                }
                return Err(EngError::new("Declare a snapshot at the top level.", s.line, &s.file));
            }
        }
    }
    if frozen.is_empty() {
        return Ok(());
    }
    for s in prog {
        if let St::Assign { target, expr } = &s.k {
            if let Ex::Var(v) = &target.k {
                if v.scope == "global" && !frozen.contains_key(&v.name) && path(expr, &frozen) {
                    frozen.insert(v.name.clone(), s.clone());
                }
            }
        }
    }
    for s in all {
        if !stmt_exprs(&s).iter().any(|e| mentions(e, &frozen)) {
            continue;
        }
        if matches!(&s.k, St::Print(xs) if xs.iter().all(|x| readable(x, &frozen))) {
            continue;
        }
        if let St::Assign { target, expr } = &s.k {
            if let Ex::Var(v) = &target.k {
                let declared = v.scope == "global" && frozen.get(&v.name).is_some_and(|d| Rc::ptr_eq(d, &s));
                if declared && path(expr, &frozen) {
                    continue;
                }
                if declared || !mentions(target, &frozen) {
                    if let Ex::Builtin(n, xs) = &expr.k {
                        if matches!(n.as_str(), "graph_copy" | "graph_snapshot") && readable(&xs[0], &frozen) {
                            continue;
                        }
                        if matches!(n.as_str(), "length" | "buffer_get" | "buffer_slice" | "buffer_read_int" | "buffer_read_float") && readable(expr, &frozen) {
                            continue;
                        }
                    }
                }
            }
        }
        return Err(EngError::new("A snapshot is read-only. Use set (copy) with a new name before changing or passing it.", s.line, &s.file));
    }
    Ok(())
}

fn check_buffers(prog: &[S], c: &Checker) -> Res<()> {
    let all = walk(prog);
    let storage = all.iter().any(|s| matches!(s.k, St::Persist(_)) || is_as_one(s));
    let mut scalar = HashSet::new();
    for s in &all {
        let mut nodes = vec![];
        for e in stmt_exprs(s) { walk_expr(&e, &mut nodes); }
        for x in nodes {
            if let Ex::Foreign { lang, symbol, .. } = &x.k {
                if lang == "C" { scalar.insert(symbol.clone()); }
            }
        }
    }
    let mut libraries = HashMap::new();
    for s in all {
        let mut nodes = vec![];
        for e in stmt_exprs(&s) {
            walk_expr(&e, &mut nodes);
        }
        for x in &nodes {
            if let Ex::Builtin(n, args) = &x.k {
                if n == "c_packet" {
                    let (Ex::Text(symbol), Ex::Text(library)) = (&args[3].k, &args[4].k) else { unreachable!() };
                    if scalar.contains(symbol) || scalar.contains(&format!("{symbol}_release"))
                        || libraries.entry(symbol.clone()).or_insert(library.clone()) != library
                    {
                        return Err(EngError::new("A C packet symbol and its release must belong to one library and cannot also be scalar C functions.", s.line, &s.file));
                    }
                }
            }
        }
        let mut allowed = HashSet::new();
        if let St::Assign { target, expr } = &s.k {
            if matches!(&target.k, Ex::Var(v) if v.scope != "user") {
                allowed.insert(target.id);
                allowed.insert(expr.id);
            }
        }
        for x in &nodes {
            if let Ex::Builtin(n, args) = &x.k {
                if matches!(n.as_str(), "buffer_get" | "buffer_set" | "buffer_slice" | "buffer_read_int" | "buffer_read_float" | "buffer_write_int" | "buffer_write_float" | "graph_copy" | "graph_snapshot" | "c_packet") {
                    allowed.insert(args[0].id);
                }
                if matches!(n.as_str(), "sock_send" | "sock_datagram") {
                    allowed.insert(args[if n == "sock_send" { 1 } else { 2 }].id);
                }
            }
        }
        for x in &nodes {
            if let Ex::Builtin(n, args) = &x.k {
                if n == "c_packet"
                    && (!matches!(&s.k, St::Assign { expr, .. } if expr.id == x.id)
                        || !matches!(&args[0].k, Ex::Var(_)))
                {
                    return Err(EngError::new("Assign a C packet directly to a buffer name, with a buffer name as input.", s.line, &s.file));
                }
            }
        }
        for x in nodes {
            if c.types.get(&x.id).and_then(|t| c.con(t)).is_some_and(|t| t.name == "ByteBuffer")
                && (storage || !allowed.contains(&x.id) || !matches!(x.k, Ex::Var(_) | Ex::Builtin(..)))
            {
                return Err(EngError::new("Keep byte buffers in standalone names without persistence. Read individual bytes instead.", s.line, &s.file));
            }
        }
    }
    Ok(())
}

fn check_graph_copies(prog: &[S], c: &Checker) -> Res<()> {
    fn safe(t: &Ty, c: &Checker, seen: &mut HashSet<String>) -> bool {
        let n = t.name();
        if matches!(n, "Int" | "Float" | "Bool" | "Text" | "Ratio") || n.starts_with("Money:") || n.starts_with("Exact:") {
            return true;
        }
        if matches!(n, "List" | "Map" | "Maybe") {
            return t.c().args.iter().all(|a| safe(a, c, seen));
        }
        let Some(name) = n.strip_prefix("Kind:") else { return false };
        safe_kind(name, c, seen)
    }
    fn safe_kind(name: &str, c: &Checker, seen: &mut HashSet<String>) -> bool {
        if !seen.insert(name.to_string()) {
            return true;
        }
        c.kind_fields[name].values().all(|x| safe(&c.deep(x), c, seen))
            && c.parent.iter().all(|(child, parent)| parent != name || safe_kind(child, c, seen))
    }
    let mut all = vec![];
    walk_stmts(prog, true, &mut all);
    for s in all {
        if let St::Assign { expr, .. } = &s.k {
            if matches!(&expr.k, Ex::Builtin(n, _) if n == "graph_copy" || n == "graph_snapshot") && c.deep(&c.ty(expr)).name() != "ByteBuffer" && !safe(&c.deep(&c.ty(expr)), c, &mut HashSet::new()) {
                return Err(EngError::new("A copy can only contain data, not functions, jobs or handles.", s.line, &s.file));
            }
        }
    }
    Ok(())
}

fn check_constants(c: &Checker, prog: &[S], constants: &IndexMap<String, S>) -> Res<()> {
    if constants.is_empty() {
        return Ok(());
    }
    for decl in constants.values() {
        if !prog.iter().any(|s| Rc::ptr_eq(s, decl)) {
            return Err(EngError::new("Declare a constant at the top level.", decl.line, &decl.file));
        }
        if let St::Assign { target, .. } = &decl.k {
            if !c.con(&c.ty(target)).is_some_and(|t| matches!(t.name.as_str(), "Int" | "Float" | "Bool" | "Text")) {
                return Err(EngError::new("A constant must hold a whole number, decimal, yes/no or text.", decl.line, &decl.file));
            }
        }
    }
    let mut all = vec![];
    walk_stmts(prog, true, &mut all);
    for s in all {
        let mut targets = vec![];
        match &s.k {
            St::Assign { target, .. } | St::AddTo { target, .. } | St::Ask { target, .. }
            | St::ForEach { var: target, .. } | St::ForRange { var: target, .. }
            | St::Sort { var: Some(target), .. } => targets.push(target.clone()),
            _ => {}
        }
        let mut nodes = vec![];
        for top in stmt_exprs(&s) {
            walk_expr(&top, &mut nodes);
        }
        for e in nodes {
            if let Ex::Comprehension { var, .. } | Ex::BestBy { var, .. } = &e.k {
                targets.push(var.clone());
            }
        }
        for t in targets {
            if let Ex::Var(v) = &t.k {
                if v.scope == "global" && constants.get(&v.name).is_some_and(|decl| {
                    !Rc::ptr_eq(decl, &s) || !matches!(&decl.k, St::Assign { target, .. } if Rc::ptr_eq(target, &t))
                }) {
                    return Err(EngError::new(format!("You cannot change the constant \"{}\".", v.display), s.line, &s.file));
                }
            }
        }
    }
    Ok(())
}

pub fn check(prog: &mut Vec<S>, funcs: &Funcs) -> Res<Types> {
    check_with_recipes(prog, funcs, None)
}

fn check_page_scope(prog: &[S]) -> Res<()> {
    let mut page = None;
    let mut scoped = prog.iter().any(|s| matches!(&s.k, St::Persist(e)
        if matches!(&e.k, Ex::Text(path) if path.starts_with("postgresql://") || path.starts_with("postgres://"))));
    for statement in walk(prog) {
        for root in stmt_exprs(&statement) {
            let mut nodes=Vec::new();
            walk_expr(&root,&mut nodes);
            for value in nodes {
                if let Ex::Builtin(name,_) = &value.k {
                    if name == "workspace_acl" { scoped = true; }
                    else if name == "db_page" { page = Some(statement.clone()); }
                }
            }
        }
    }
    if let Some(statement) = page.filter(|_| scoped) {
        return Err(EngError::new("Database pages require ordinary local SQLite, outside scoped storage.",
            statement.line,&statement.file));
    }
    Ok(())
}

fn check_with_recipes(prog: &mut Vec<S>, funcs: &Funcs, replay: Option<RecipeReplay>) -> Res<Types> {
    check_page_scope(prog)?;
    let settings = required_settings(prog)?;
    let mut generic = find_generic(funcs, &replay);
    generic.retain(|name| !funcs.contracts.contains_key(name));
    let mut c = Checker::create(funcs, generic.clone());
    c.recipe_replay = replay;
    c.requirements = funcs.constraints.clone();
    for (name, (declaration, result)) in &funcs.contracts {
        let ty = match result.as_str() {
            "number" => int(),
            "decimal" => float(),
            "text" => text_t(),
            _ => unreachable!(),
        };
        c.ret.insert(name.clone(), ty);
        c.contracts.insert(name.clone(), declaration.clone());
    }
    c.site = prog.iter().any(|s| crate::parser::is_web_rule(s));
    c.socket_console = !prog.iter().any(|s| matches!(s.k, St::Handler { .. }));
    let setup: Vec<S> = prog.iter().filter(|s| !matches!(s.k, St::Handler { .. } | St::FuncDef(_))).cloned().collect();
    c.block(&setup)?;
    let defs: Vec<S> = prog.iter().filter(|s| matches!(s.k, St::FuncDef(_))).cloned().collect();
    c.block(&defs)?;
    let handlers: Vec<S> = prog.iter().filter(|s| matches!(s.k, St::Handler { .. })).cloned().collect();
    c.block(&handlers)?;
    c.solve()?;
    check_constants(&c, prog, &funcs.constants.borrow())?;
    c.check_bot_calls()?;
    check_parallel(&c, prog)?;
    // backends see one function per generic use, with known types
    prog.retain(|s| !matches!(&s.k, St::FuncDef(sig) if generic.contains(&sig.name)));
    for i in &c.instances {
        prog.push(Rc::new(Stmt { line: 0, file: String::new(), authored_if: None, k: St::FuncDef(i.clone()) }));
    }
    if c.has_buffers {
        check_buffers(prog, &c)?;
    }
    check_graph_copies(prog, &c)?;
    check_snapshots(prog)?;
    let mut types = Types { c, api_schema: String::new(), api_versions: Default::default(), settings };
    (types.api_schema, types.api_versions) = crate::api::api_schemas(prog, &types)?;
    Ok(types)
}

fn required_settings(prog: &[S]) -> Res<Vec<String>> {
    let mut names = BTreeSet::new();
    for st in walk(prog) {
        for expr in stmt_exprs(&st) {
            let mut nodes = Vec::new();
            walk_expr(&expr, &mut nodes);
            let mut allowed = HashSet::new();
            for e in &nodes {
                match &e.k {
                    Ex::Cmp { op, left, right, .. } if op == "==" || op == "!=" => {
                        allowed.extend([left.id, right.id]);
                    }
                    Ex::Builtin(name, args) if matches!(name.as_str(), "web_signature" | "fetch_header" | "post_header") => {
                        allowed.insert(args.last().unwrap().id);
                    }
                    _ => {}
                }
            }
            for e in nodes {
                if let Ex::Builtin(name, args) = &e.k {
                    if name != "setting" {
                        continue;
                    }
                    if !allowed.contains(&e.id) {
                        return Err(EngError::new("Use a setting directly in a comparison, request header or signature check.",
                                                 st.line, &st.file));
                    }
                    let Ex::Text(name) = &args[0].k else { unreachable!() };
                    names.insert(name.clone());
                }
            }
        }
    }
    Ok(names.into_iter().collect())
}

/// "days_after" -> the place of "day" in the units, for the date builtins
pub fn date_unit(n: &str) -> Option<usize> {
    for suffix in ["s_after", "s_before", "s_between"] {
        if let Some(u) = n.strip_suffix(suffix) {
            return crate::dates::TIME_UNITS.iter().position(|x| *x == u);
        }
    }
    None
}

/// Queue removal cannot be undone, even if hidden inside a named call.
fn cancels_work(body: &[S], seen: &mut HashSet<String>) -> bool {
    let mut nested = Vec::new();
    walk_stmts(body, true, &mut nested);
    for stmt in nested {
        let mut expressions = Vec::new();
        for top in stmt_exprs(&stmt) {
            walk_expr(&top, &mut expressions);
        }
        for x in expressions {
            match &x.k {
                Ex::Builtin(n, _) if n == "cancel_pending" => return true,
                Ex::Call { func, .. } => {
                    let sig = func.borrow().clone();
                    if !seen.insert(sig.name.clone()) {
                        continue;
                    }
                    if cancels_work(&sig.body.borrow(), seen) {
                        return true;
                    }
                    if let Some((_, versions, _)) = &sig.dispatch {
                        if versions.iter().any(|(v, _)| cancels_work(&v.body.borrow(), seen)) {
                            return true;
                        }
                    }
                }
                _ => {}
            }
        }
    }
    false
}

#[derive(Default)]
struct ClosedCheck {
    results: HashMap<RecipeKey, (String, Option<(RecipeKey, String)>, String)>,
    checked: Vec<RecipeKey>,
    reused: Vec<RecipeKey>,
}

impl ClosedCheck {
    fn checked_type(&mut self, prog: &mut Vec<S>, funcs: &Funcs) -> Res<Types> {
        self.checked.clear();
        self.reused.clear();
        if let Some(types) = self.closed(prog, funcs)? {
            return Ok(types);
        }
        self.checked.clear();
        self.reused.clear();
        check(prog, funcs)
    }

    fn closed(&mut self, prog: &mut Vec<S>, funcs: &Funcs) -> Res<Option<Types>> {
        let Some(sources) = &funcs.modules.recipe_sources else { return Ok(None) };
        let defs: HashMap<_, _> = prog.iter().filter_map(|s| match &s.k {
            St::FuncDef(sig) => Some((sig.name.clone(), sig.clone())), _ => None,
        }).collect();
        if defs.is_empty() || defs.len() > 128 || funcs.sigs.len() != defs.len()
            || funcs.sigs.iter().any(|s| !defs.get(&s.name).is_some_and(|d| Rc::ptr_eq(s, d)))
            || !funcs.contracts.is_empty() || !funcs.constraints.is_empty() || !funcs.constants.borrow().is_empty()
            || !funcs.modules.package_users.is_empty() {
            return Ok(None);
        }
        let shared = Shared::of(funcs);
        if shared.kinds.values().any(|k| k.name != "moment" || !k.file.is_empty() || k.line != 0) {
            return Ok(None);
        }
        let allowed = |e: &E| match &e.k {
            Ex::Num(_) | Ex::BoolLit(_) => true,
            Ex::Text(_) => e.strict_error.is_none(),
            Ex::Call { func, args } => {
                let f = func.borrow();
                args.is_empty() && defs.get(&f.name).is_some_and(|s| Rc::ptr_eq(s, &f))
            }
            _ => false,
        };
        for stmt in prog.iter() {
            match &stmt.k {
                St::FuncDef(sig) => {
                    if !sig.params.is_empty() || !sig.returns || sig.part || sig.adjective || sig.dispatch.is_some()
                        || !sig.member_of.borrow().is_empty() || !sources.contains_key(&sig.file) {
                        return Ok(None);
                    }
                    let b = sig.body.borrow();
                    let [stmt] = b.as_slice() else { return Ok(None) };
                    if !matches!(&stmt.k, St::Return(Some(e)) if allowed(e)) { return Ok(None); }
                }
                St::Print(parts) if parts.iter().all(allowed) => (),
                _ => return Ok(None),
            }
        }
        let keys: HashMap<_, _> = defs.values().map(|s| (s.name.clone(), recipe_key(s))).collect();
        if keys.values().collect::<HashSet<_>>().len() != defs.len() { return Ok(None); }
        let mut pending: Vec<Sig> = funcs.sigs.clone();
        let mut solved: HashMap<String, Ty> = HashMap::new();
        let mut staged = HashMap::new();
        let mut generic = HashSet::new();
        while !pending.is_empty() {
            let before = pending.len();
            let mut next = Vec::new();
            for sig in pending {
                let b = sig.body.borrow();
                let St::Return(Some(e)) = &b[0].k else { unreachable!() };
                let dep = match &e.k {
                    Ex::Call { func, .. } => Some(func.borrow().clone()),
                    _ => None,
                };
                if dep.as_ref().is_some_and(|f| !solved.contains_key(&f.name)) {
                    next.push(sig.clone());
                    continue;
                }
                if matches!(e.k, Ex::Call { .. } | Ex::Num(_)) { generic.insert(sig.name.clone()); }
                // Scope cache identity to resolved provider and the imported ABI, not source order or alias spelling.
                let dep_key = dep.as_ref().map(|f| (keys[&f.name].clone(), solved[&f.name].name().to_owned()));
                let key = keys[&sig.name].clone();
                let source = sources[&sig.file].clone();
                let result = if let Some((old_source, old_dep, old_type)) = self.results.get(&key) {
                    if old_source == &source && old_dep == &dep_key { Some(old_type.clone()) } else { None }
                } else { None };
                let result = if let Some(name) = result {
                    self.reused.push(key.clone());
                    name
                } else {
                    let mut worker = Checker::make(&shared, HashSet::new(), true);
                    if let Some(dep) = &dep {
                        worker.params.insert(dep.name.clone(), Vec::new());
                        worker.ret.insert(dep.name.clone(), solved[&dep.name].clone());
                    }
                    if worker.function(&sig).is_err() || worker.solve().is_err() { return Ok(None); }
                    let name = worker.deep(&worker.ret[&sig.name]).name().to_owned();
                    if worker.deep(&worker.ty(e)).name() != name { return Ok(None); }
                    self.checked.push(key.clone());
                    name
                };
                let ty = match result.as_str() {
                    "Int" => int(),
                    "Bool" => boolean(),
                    "Text" => text_t(),
                    _ => return Ok(None),
                };
                solved.insert(sig.name.clone(), ty);
                staged.insert(key, (source, dep_key, result));
            }
            if next.len() == before { return Ok(None); }
            pending = next;
        }
        let mut c = Checker::create(funcs, generic.clone());
        for (name, ty) in &solved {
            if !generic.contains(name) { c.ret.insert(name.clone(), ty.clone()); }
        }
        c.sealed = Some(Rc::new(solved));
        let setup: Vec<S> = prog.iter().filter(|s| matches!(s.k, St::Print(_))).cloned().collect();
        let def: Vec<S> = prog.iter().filter(|s| matches!(s.k, St::FuncDef(_))).cloned().collect();
        c.block(&setup)?;
        c.block(&def)?;
        c.solve()?;
        prog.retain(|s| !matches!(&s.k, St::FuncDef(sig) if generic.contains(&sig.name)));
        for i in &c.instances {
            prog.push(Rc::new(Stmt { line: 0, file: String::new(), authored_if: None, k: St::FuncDef(i.clone()) }));
        }
        let mut t = Types { c, api_schema: String::new(), api_versions: Default::default(), settings: Vec::new() };
        (t.api_schema, t.api_versions) = crate::api::api_schemas(prog, &t)?;
        self.results = staged;
        Ok(Some(t))
    }
}

#[cfg(target_os = "linux")]
pub(crate) fn check_incremental(prog: &mut Vec<S>, funcs: &Funcs, root: &std::path::Path)
    -> Res<(Types, usize, usize)> {
    use crate::packages::sha256;
    use serde_json::{Value, json};
    use std::fs::{self, OpenOptions};
    use std::io::{Read, Write};
    use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
    const LIMIT: usize = 1 << 20;
    let path = root.join("rs-checked-modules.json");
    let version = sha256(&[
        b"plain-rs-closed-v1".as_slice(), include_bytes!("types.rs").as_slice(),
        include_bytes!("parser.rs").as_slice(), include_bytes!("modules.rs").as_slice(),
        include_bytes!("core.rs").as_slice(), include_bytes!("syntax.rs").as_slice(),
        crate::syntax::LEXICON_JSON.as_bytes(),
    ].concat());

    fn read_key(v: &Value) -> Option<RecipeKey> {
        let [file, line, pattern] = v.as_array()?.as_slice() else { return None };
        Some((file.as_str()?.to_owned(), line.as_u64()?.try_into().ok()?, pattern.as_str()?.to_owned()))
    }

    let restore = || -> Option<ClosedCheck> {
        let st = path.symlink_metadata().ok()?;
        if !st.is_file() || st.uid() != fs::metadata("/proc/self").ok()?.uid()
            || st.nlink() != 1 || st.mode() & 0o7777 != 0o600 || st.len() > LIMIT as u64 { return None; }
        let mut data = Vec::new();
        fs::File::open(&path).ok()?.take((LIMIT + 1) as u64).read_to_end(&mut data).ok()?;
        if data.len() > LIMIT || data.get(..64)? != sha256(data.get(64..)?).as_bytes() { return None; }
        let v: Value = serde_json::from_slice(data.get(64..)?).ok()?;
        let [stamp, records] = v.as_array()?.as_slice() else { return None };
        if stamp.as_str()? != version { return None; }
        let rows = records.as_array()?;
        if rows.len() > 128 { return None; }
        let mut cache = ClosedCheck::default();
        for row in rows {
            let [key, digest, dep, result] = row.as_array()?.as_slice() else { return None };
            let dep = if dep.is_null() {
                None
            } else {
                let [other, result] = dep.as_array()?.as_slice() else { return None };
                Some((read_key(other)?, result.as_str()?.to_owned()))
            };
            let result = result.as_str()?;
            if !matches!(result, "Int" | "Bool" | "Text") { return None; }
            if cache.results.insert(read_key(key)?, (digest.as_str()?.to_owned(), dep, result.to_owned())).is_some() {
                return None;
            }
        }
        Some(cache)
    };

    let mut cache = restore().unwrap_or_default();
    let types = cache.checked_type(prog, funcs)?;
    let checked = cache.checked.len();
    let reused = cache.reused.len();
    if checked != 0 || reused != 0 {
        let mut rows: Vec<_> = cache.results.iter().collect();
        rows.sort_by(|a, b| a.0.cmp(b.0));
        let values: Vec<_> = rows.into_iter().map(|(key, (digest, dep, result))| json!([key, digest, dep, result])).collect();
        let bytes = serde_json::to_vec(&json!([version, values])).expect("JSON strings and tuples");
        if bytes.len() + 64 <= LIMIT {
            let stage = root.join(format!("rs-checked-modules-{}.tmp", std::process::id()));
            if let Ok(mut out) = OpenOptions::new().write(true).create_new(true).mode(0o600).open(&stage) {
                let result = out.write_all(sha256(&bytes).as_bytes()).and_then(|_| out.write_all(&bytes));
                drop(out);
                if result.is_err() || fs::rename(&stage, &path).is_err() { let _ = fs::remove_file(&stage); }
            }
        }
    }
    Ok((types, checked, reused))
}

#[cfg(test)]
#[path = "types_incremental_tests.rs"]
mod incremental_tests;
