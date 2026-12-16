//! Core IR: what every English sentence turns into. Mirrors plainc/core.py, including the text of
//! every node (it decides which readings of a sentence count as the same).

use std::cell::{Cell, RefCell};
use std::fmt;
use std::rc::Rc;
use std::sync::atomic::{AtomicUsize, Ordering};

use indexmap::IndexMap;

use crate::pyfmt::{float_repr, json_str};
use crate::syntax::Tok;

static NEXT_ID: AtomicUsize = AtomicUsize::new(1);

pub type E = Rc<Expr>;
pub type S = Rc<Stmt>;
pub type Sig = Rc<FuncSig>;
pub type Kind = Rc<KindInfo>;
pub type Body = RefCell<Vec<S>>;

#[derive(Clone, Debug)]
pub struct VarRef {
    pub name: String,
    pub display: String,
    pub scope: String, // global | local | user
    pub func: String,  // owning function for locals
}

#[derive(Clone, Debug)]
pub enum Spec {
    Int,
    Float,
    Text,
    Bool,
    Kind(Kind),
    List(Box<Spec>),
    Table(Box<Spec>),
    Money(String),
    Ratio,
    Maybe(Box<Spec>),
}

pub fn spec_words(spec: &Spec) -> String {
    match spec {
        Spec::List(s) => format!("a list of {}", spec_words(s)),
        Spec::Table(s) => format!("a table of {}", spec_words(s)),
        Spec::Kind(k) => k.name.clone(),
        Spec::Money(c) => format!("money in {}", c),
        Spec::Int => "numbers".into(),
        Spec::Float => "decimals".into(),
        Spec::Text => "texts".into(),
        Spec::Bool => "yes/no values".into(),
        Spec::Ratio => "exact numbers".into(),
        Spec::Maybe(s) => format!("{} or nothing", spec_words(s)),
    }
}

/// The type in words, as one value: a number, text, a book, a list of decimals.
pub fn spec_phrase(spec: &Spec) -> String {
    match spec {
        Spec::List(inner) | Spec::Table(inner) => format!(
            "a {} of {}",
            if matches!(spec, Spec::List(_)) { "list" } else { "table" },
            match &**inner {
                Spec::Kind(k) => format!("{}s", k.name),
                s => spec_words(s),
            }
        ),
        Spec::Kind(k) => format!("{} {}", if k.name.starts_with(['a', 'e', 'i', 'o', 'u']) { "an" } else { "a" }, k.name),
        Spec::Money(c) => format!("money in {}", c),
        Spec::Int => "a whole number".into(),
        Spec::Float => "a decimal".into(),
        Spec::Text => "text".into(),
        Spec::Bool => "yes or no".into(),
        Spec::Ratio => "an exact number".into(),
        Spec::Maybe(s) => format!("{} or nothing", spec_phrase(s)),
    }
}

#[derive(Debug)]
pub enum Ex {
    Num(i64),
    Dec(f64),
    Text(String),
    BoolLit(bool),
    Truth,
    Var(VarRef),
    Bin(String, E, E),
    Cmp { op: String, left: E, right: E, kind: RefCell<String> },
    Logic(String, Vec<E>),
    Random(E, E),
    OneOf(Vec<E>),
    RandomItem(E),
    Concat(Vec<E>),
    ListLit(Vec<E>),
    EmptyMap,
    Index { container: E, index: Option<E>, kind: RefCell<String> },
    Slice(E, E, E),
    Lookup { table: E, key: E, or_zero: bool },
    Builtin(String, Vec<E>),
    Call { func: RefCell<Sig>, args: Vec<E> },
    New(Kind, Vec<(String, E)>),
    Field { obj: E, field: String, display: String, kind: RefCell<Option<Kind>> },
    Nothing,
    FromJson(E, Spec, Cell<bool>), // the flag: "pet as a dog" for a thing, not JSON text
    IsKind(E, Kind),
    ErrorText,
    Comprehension { var: E, items: E, expr: Option<E>, cond: Option<E> },
    BestBy { var: E, items: E, key: E, largest: bool },
    /// a function that turns x into x times 2; captures: (the name inside, the value outside it)
    Lambda { name: String, params: Vec<String>, body: E, captures: Vec<(E, E)> },
    Apply { func: E, args: Vec<E> },
    /// E for every x in L [where C], at the same time: function values of the item, worked out in threads
    Parallel { items: E, value: Option<E>, keep: Option<E> },
    /// 5 dollars, 19.99 euros: an amount of money, kept exactly in its smallest unit (cents, currency subunits).
    /// source: int | written | float, decided by the type checker; cents: the written amount.
    ToMoney { expr: E, currency: String, name: String, digits: u32, source: RefCell<String>, cents: Cell<i64> },
    /// the C function "cbrt" from "m" taking a decimal and giving back a decimal: a function value that calls
    /// into a C library, or (lang "Python") into a Python function, with values passed as JSON.
    Foreign { name: String, lang: String, symbol: String, library: String, params: Vec<Spec>, ret: Spec },
    /// E, in the background: worked out in its own thread while the program goes on (work: a function value of
    /// no values; what it uses from outside is copied when it starts).
    Background(E),
    /// the result of job: waits for background work to finish and gives its value.
    Await(E),
    Msg,
    Name,
    MsgNum,
    IsNum,
}

#[derive(Debug)]
pub struct Expr {
    pub strict_error: Option<Box<str>>,
    pub(crate) navigation: Option<Box<Navigation>>,
    pub id: usize,
    pub k: Ex,
}

#[derive(Clone, Debug)]
pub(crate) enum Navigation {
    Reference(AuthoredSpan),
    Binding,
}

pub fn ex(k: Ex) -> E {
    Rc::new(Expr { strict_error: None, navigation: None, id: NEXT_ID.fetch_add(1, Ordering::Relaxed), k })
}

pub fn num(n: i64) -> E {
    ex(Ex::Num(n))
}
pub fn text(s: &str) -> E {
    ex(Ex::Text(s.to_string()))
}
pub fn builtin(name: &str, args: Vec<E>) -> E {
    ex(Ex::Builtin(name.to_string(), args))
}
pub fn bin(op: &str, l: E, r: E) -> E {
    ex(Ex::Bin(op.to_string(), l, r))
}
pub fn cmp(op: &str, l: E, r: E) -> E {
    ex(Ex::Cmp { op: op.to_string(), left: l, right: r, kind: RefCell::new(String::new()) })
}
pub fn logic(op: &str, args: Vec<E>) -> E {
    ex(Ex::Logic(op.to_string(), args))
}
pub fn index(container: E, index: Option<E>) -> E {
    ex(Ex::Index { container, index, kind: RefCell::new(String::new()) })
}
pub fn field(obj: E, f: &str, display: &str) -> E {
    ex(Ex::Field { obj, field: f.to_string(), display: display.to_string(), kind: RefCell::new(None) })
}
pub fn call(sig: Sig, args: Vec<E>) -> E {
    ex(Ex::Call { func: RefCell::new(sig), args })
}
pub fn lookup(table: E, key: E, or_zero: bool) -> E {
    ex(Ex::Lookup { table, key, or_zero })
}

impl Expr {
    pub fn var(&self) -> Option<&VarRef> {
        match &self.k {
            Ex::Var(v) => Some(v),
            _ => None,
        }
    }
}

fn args(xs: &[E]) -> String {
    xs.iter().map(|x| x.to_string()).collect::<Vec<_>>().join(", ")
}

impl fmt::Display for Expr {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        let s = match &self.k {
            Ex::Num(n) => format!("Int({})", n),
            Ex::Dec(x) => format!("Dec({})", float_repr(*x)),
            Ex::Text(s) => format!("Text({})", json_str(s)),
            Ex::BoolLit(b) => format!("Bool({b})"),
            Ex::Truth => "Always".into(),
            Ex::Var(v) => format!("Var({})", v.name),
            Ex::Bin(op, l, r) => format!("Bin({}, {}, {})", op, l, r),
            Ex::Cmp { op, left, right, .. } => format!("Cmp({}, {}, {})", op, left, right),
            Ex::Logic(op, xs) => {
                let mut c = op.chars();
                let cap: String = c.next().map(|h| h.to_uppercase().collect::<String>() + c.as_str()).unwrap_or_default();
                format!("{}({})", cap, args(xs))
            }
            Ex::Random(a, b) => format!("Random({}, {})", a, b),
            Ex::OneOf(xs) => format!("OneOf({})", args(xs)),
            Ex::RandomItem(x) => format!("RandomItem({})", x),
            Ex::Concat(xs) => format!("Concat({})", args(xs)),
            Ex::ListLit(xs) => format!("List({})", args(xs)),
            Ex::EmptyMap => "Table()".into(),
            Ex::Index { container, index, .. } => format!(
                "Item({}, {})",
                index.as_ref().map(|i| i.to_string()).unwrap_or_else(|| "last".into()),
                container
            ),
            Ex::Slice(c, a, b) => format!("Items({}, {}, {})", a, b, c),
            Ex::Lookup { table, key, .. } => format!("Lookup({}, {})", table, key),
            Ex::Builtin(n, xs) => format!("{}({})", n, args(xs)),
            Ex::Call { func, args: xs } => {
                format!("Call({}{}{})", func.borrow().name, if xs.is_empty() { "" } else { ", " }, args(xs))
            }
            Ex::New(k, inits) => {
                let inits: Vec<String> = inits.iter().map(|(k, v)| format!("{}={}", k, v)).collect();
                format!("New({}{}{})", k.name, if inits.is_empty() { "" } else { ", " }, inits.join(", "))
            }
            Ex::Field { obj, field, .. } => format!("Field({}, {})", obj, field),
            Ex::Nothing => "Nothing".into(),
            Ex::FromJson(e, spec, _) => format!("FromJson({}, {})", e, spec_words(spec)),
            Ex::IsKind(e, k) => format!("IsKind({}, {})", e, k.name),
            Ex::ErrorText => "Error".into(),
            Ex::Comprehension { var, items, expr, cond } => format!(
                "Each({}, {}{}{})",
                var,
                items,
                expr.as_ref().map(|e| format!(", {}", e)).unwrap_or_default(),
                cond.as_ref().map(|c| format!(", where {}", c)).unwrap_or_default()
            ),
            Ex::BestBy { var, items, key, largest } => {
                format!("{}By({}, {}, {})", if *largest { "Largest" } else { "Smallest" }, var, items, key)
            }
            Ex::Lambda { params, body, .. } => format!("Lambda({}; {})", params.join(", "), body),
            Ex::Apply { func, args: xs } => format!("Apply({}, {})", func, args(xs)),
            Ex::Parallel { items, value, keep } => format!(
                "Parallel({}{}{})",
                items,
                value.as_ref().map(|v| format!(", {}", v)).unwrap_or_default(),
                keep.as_ref().map(|k| format!(", where {}", k)).unwrap_or_default()
            ),
            Ex::ToMoney { expr, currency, .. } => format!("Money({}, {})", expr, currency),
            Ex::Foreign { lang, symbol, library, params, ret, .. } => format!(
                "Foreign({}, {}, {}; {} -> {})",
                lang,
                crate::pyfmt::json_str(symbol),
                crate::pyfmt::json_str(library),
                params.iter().map(spec_words).collect::<Vec<_>>().join(", "),
                spec_words(ret)
            ),
            Ex::Background(w) => format!("Background({})", w),
            Ex::Await(j) => format!("Await({})", j),
            Ex::Msg => "Message".into(),
            Ex::Name => "SenderName".into(),
            Ex::MsgNum => "MessageNumber".into(),
            Ex::IsNum => "MessageIsNumber".into(),
        };
        f.write_str(&s)
    }
}

// ───────────── kinds and functions ─────────────

#[derive(Debug)]
pub struct KindInfo {
    pub name: String,
    pub display: String,
    pub fields: Vec<String>,                      // field keys in order
    pub field_display: IndexMap<String, String>,  // key -> words as written
    pub id: Cell<usize>,
    pub line: u32,
    pub file: String,
    pub required_fields: RefCell<Vec<String>>,
    pub raw_specs: Vec<(String, Vec<Tok>)>,       // types written in brackets, before they are resolved
    pub field_specs: RefCell<IndexMap<String, Spec>>,
    pub parent: String,                           // "a dog is a kind of animal": the kind it is a kind of
    pub own: Vec<String>,                         // the fields written for this kind itself
    pub members: Vec<String>,                     // "a shape is either a circle or a square": circle, square
}

#[derive(Clone, Debug, PartialEq)]
pub enum Pat {
    Lit { kind: String, value: String },
    Param(String),
}

#[derive(Debug)]
pub struct FuncSig {
    pub name: String,
    pub display: String,
    pub pattern: Vec<Pat>,
    pub params: Vec<String>,
    pub returns: bool,
    pub line: u32,
    pub file: String,
    pub body: Body,
    pub uses_bot: Cell<bool>,
    pub param_kinds: IndexMap<String, Kind>,
    #[allow(dead_code)] // kept like plainc: the generic function a copy was made from
    pub origin: Option<Sig>,
    pub member_of: RefCell<String>, // one version of a family ("to describe a dog"): the family's function
    pub dispatch: Option<(usize, Vec<(Sig, Kind)>, Kind)>, // the family's function: what decides, versions in order
    pub adjective: bool, // "a number is even if ...": used only as "n is even"
    pub part: bool,      // "to show a shard tile for a shard": a part of an app's screens, of one's own
}

// ───────────── statements ─────────────

#[derive(Debug)]
pub enum St {
    Assign { target: E, expr: E },
    AddTo { target: E, expr: E, create: bool, kind: RefCell<String> },
    Print(Vec<E>),
    WriteFile { path: E, parts: Vec<E>, append: bool },
    Reply { parts: Vec<E>, buttons: Vec<E> },
    Repeat { count: E, body: Body },
    While { cond: E, body: Body },
    ForEach { var: E, items: E, body: Body, kind: RefCell<String> },
    ForRange { var: E, start: E, end: E, body: Body, down: bool },
    If { cond: E, then: Body, else_: RefCell<Option<Vec<S>>> },
    Break,
    Continue,
    Exit,
    Return(Option<E>),
    RemoveValue { items: E, value: E },
    RemoveAt { items: E, index: E },
    RemoveKey { table: E, key: E },
    CopyFile(Vec<E>),
    DeleteFile(E),
    Sort { items: E, var: Option<E>, key: Option<E>, descending: bool },
    Eval(E),
    Try { body: Body, handler: RefCell<Option<Vec<S>>> },
    Fail(Vec<E>, String), // the error message; the sort of error ("" for none given)
    Reverse(E),
    Ask { prompt: E, target: E },
    CallStmt(E),
    Persist(E),
    Handler { cond: E, body: Body },
    FuncDef(Sig),
}

/// Physical Unicode scalar coordinates, one-based with an exclusive end.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct AuthoredSpan {
    pub start: (u32, u32),
    pub end: (u32, u32),
}

#[derive(Debug)]
pub struct Stmt {
    pub line: u32, // 0: none (a function definition)
    pub file: String,
    pub authored_if: Option<Box<AuthoredSpan>>,
    pub k: St,
}

pub fn body(v: Vec<S>) -> Body {
    RefCell::new(v)
}

impl Stmt {
    /// The nested statement lists, in the order plainc walks them: body, then, else, handler.
    pub fn bodies(&self) -> Vec<Vec<S>> {
        match &self.k {
            St::Repeat { body, .. }
            | St::While { body, .. }
            | St::ForEach { body, .. }
            | St::ForRange { body, .. }
            | St::Handler { body, .. } => vec![body.borrow().clone()],
            St::If { then, else_, .. } => {
                let mut v = vec![then.borrow().clone()];
                if let Some(e) = else_.borrow().as_ref() {
                    v.push(e.clone());
                }
                v
            }
            St::Try { body, handler } => {
                let mut v = vec![body.borrow().clone()];
                if let Some(h) = handler.borrow().as_ref() {
                    v.push(h.clone());
                }
                v
            }
            _ => vec![],
        }
    }

    pub fn dump(&self, ind: &str) -> Vec<String> {
        let inner = format!("{}  ", ind);
        let sub = |b: &[S]| -> Vec<String> { b.iter().flat_map(|s| s.dump(&inner)).collect() };
        match &self.k {
            St::Assign { target, expr } => vec![format!("{}Assign({}, {})", ind, target, expr)],
            St::AddTo { target, expr, .. } => vec![format!("{}AddTo({}, {})", ind, target, expr)],
            St::Print(parts) => vec![format!("{}Print({})", ind, args(parts))],
            St::WriteFile { path, parts, append } => {
                vec![format!("{}{}({}, {})", ind, if *append { "AppendFile" } else { "WriteFile" }, path, args(parts))]
            }
            St::Reply { parts, buttons } => {
                let b = if buttons.is_empty() { String::new() } else { format!(" Buttons({})", args(buttons)) };
                vec![format!("{}Reply({}){}", ind, args(parts), b)]
            }
            St::Repeat { count, body } => {
                let mut v = vec![format!("{}Repeat({})", ind, count)];
                v.extend(sub(&body.borrow()));
                v
            }
            St::While { cond, body } => {
                let mut v = vec![format!("{}While({})", ind, cond)];
                v.extend(sub(&body.borrow()));
                v
            }
            St::ForEach { var, items, body, .. } => {
                let mut v = vec![format!("{}ForEach({}, {})", ind, var, items)];
                v.extend(sub(&body.borrow()));
                v
            }
            St::ForRange { var, start, end, body, down } => {
                let mut v = vec![format!("{}ForRange({}, {}, {}{})", ind, var, start, end, if *down { ", down" } else { "" })];
                v.extend(sub(&body.borrow()));
                v
            }
            St::If { cond, then, else_ } => {
                let mut v = vec![format!("{}If({})", ind, cond)];
                v.extend(sub(&then.borrow()));
                if let Some(e) = else_.borrow().as_ref() {
                    v.push(format!("{}Else", ind));
                    v.extend(sub(e));
                }
                v
            }
            St::Break => vec![format!("{}Break", ind)],
            St::Continue => vec![format!("{}Continue", ind)],
            St::Exit => vec![format!("{}Exit", ind)],
            St::Return(e) => vec![format!("{}Return({})", ind, e.as_ref().map(|e| e.to_string()).unwrap_or_default())],
            St::RemoveValue { items, value } => vec![format!("{}RemoveValue({}, {})", ind, items, value)],
            St::RemoveAt { items, index } => vec![format!("{}RemoveAt({}, {})", ind, items, index)],
            St::RemoveKey { table, key } => vec![format!("{}RemoveKey({}, {})", ind, table, key)],
            St::CopyFile(xs) => vec![format!("{}CopyFile({})", ind, args(xs))],
            St::DeleteFile(p) => vec![format!("{}DeleteFile({})", ind, p)],
            St::Sort { items, key, descending, .. } => vec![format!(
                "{}Sort({}{}{})",
                ind,
                items,
                key.as_ref().map(|k| format!(", by {}", k)).unwrap_or_default(),
                if *descending { ", descending" } else { "" }
            )],
            St::Eval(e) => vec![format!("{}Do({})", ind, e)],
            St::Try { body, handler } => {
                let mut v = vec![format!("{}Try", ind)];
                v.extend(sub(&body.borrow()));
                if let Some(h) = handler.borrow().as_ref() {
                    v.push(format!("{}OnError", ind));
                    v.extend(sub(h));
                }
                v
            }
            St::Fail(parts, kind) => vec![format!(
                "{}Fail({}{})",
                ind,
                args(parts),
                if kind.is_empty() { String::new() } else { format!(", as {}", json_str(kind)) }
            )],
            St::Reverse(e) => vec![format!("{}Reverse({})", ind, e)],
            St::Ask { prompt, target } => vec![format!("{}Ask({}, {})", ind, prompt, target)],
            St::CallStmt(c) => vec![format!("{}{}", ind, c)],
            St::Persist(p) => vec![format!("{}Persist({})", ind, p)],
            St::Handler { cond, body } => {
                let mut v = vec![format!("{}OnMessage({})", ind, cond)];
                v.extend(sub(&body.borrow()));
                v
            }
            St::FuncDef(sig) => {
                let params = sig.params.join(", ");
                let kind = if sig.returns { "Function" } else { "Command" };
                let mut v = vec![format!("{}{}({}{}{})", ind, kind, sig.name, if params.is_empty() { "" } else { ": " }, params)];
                v.extend(sub(&sig.body.borrow()));
                v
            }
        }
    }
}

pub fn dump_program(prog: &[S]) -> String {
    prog.iter().flat_map(|s| s.dump("")).collect::<Vec<_>>().join("\n")
}

pub const WEEKDAYS: [&str; 7] = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"];

/// Seconds in one second, minute, hour, day or week.
pub fn period_seconds(unit: &str) -> Option<i64> {
    match unit {
        "second" => Some(1),
        "minute" => Some(60),
        "hour" => Some(3600),
        "day" => Some(86400),
        "week" => Some(604800),
        _ => None,
    }
}

/// every 5 minutes, …: work a site does on a schedule (a Handler whose condition is Builtin "every").
pub fn is_job(s: &Stmt) -> bool {
    matches!(&s.k, St::Handler { cond, .. } if matches!(&cond.k, Ex::Builtin(n, _) if n == "every"))
}

fn job_parts(cond: &E) -> (i64, String, String) {
    match &cond.k {
        Ex::Builtin(_, a) => match (&a[0].k, &a[1].k, &a[2].k) {
            (Ex::Num(n), Ex::Text(u), Ex::Text(t)) => (*n, u.clone(), t.clone()),
            _ => unreachable!(),
        },
        _ => unreachable!(),
    }
}

/// (seconds between runs, the second of the day it runs at or -1, the weekday 0 Monday … 6 Sunday or -1)
pub fn job_timing(cond: &E) -> (i64, i64, i64) {
    let (n, unit, at) = job_parts(cond);
    let second = if at.is_empty() {
        -1
    } else {
        let p: Vec<i64> = at.split(':').map(|x| x.parse().unwrap()).collect();
        p[0] * 3600 + p[1] * 60 + p.get(2).copied().unwrap_or(0)
    };
    match WEEKDAYS.iter().position(|d| *d == unit) {
        Some(w) => (604800, second, w as i64),
        None => (n * period_seconds(&unit).unwrap(), second, -1),
    }
}

/// every 5 minutes, every day at 03:00, every monday at 09:00
pub fn job_words(cond: &E) -> String {
    let (n, unit, at) = job_parts(cond);
    let s = if n == 1 { format!("every {}", unit) } else { format!("every {} {}s", n, unit) };
    if at.is_empty() { s } else { format!("{} at {}", s, at) }
}

pub fn is_bot(prog: &[S]) -> bool {
    prog.iter().any(|s| matches!(s.k, St::Handler { .. }))
}

/// Every statement, depth first, including nested bodies (and function bodies when with_funcs).
pub fn walk_stmts(body: &[S], with_funcs: bool, out: &mut Vec<S>) {
    for s in body {
        out.push(s.clone());
        for b in s.bodies() {
            walk_stmts(&b, with_funcs, out);
        }
        if with_funcs {
            if let St::FuncDef(sig) = &s.k {
                walk_stmts(&sig.body.borrow(), with_funcs, out);
            }
        }
    }
}

/// The lists kept in a database by themselves (the app keeps shards in the database "ops.db"): remember everything
/// leaves them to the database.
pub fn stored_lists(prog: &[S]) -> Vec<String> {
    let mut out = Vec::new();
    for s in walk(prog) {
        if let St::Eval(e) = &s.k {
            if let Ex::Builtin(n, xs) = &e.k {
                if n == "db_keep" {
                    if let Ex::Builtin(_, inner) = &xs[2].k {
                        if let Ex::Var(v) = &inner[0].k {
                            out.push(v.name.clone());
                            out.push(format!("__rows {}", v.name));
                        }
                    }
                }
            }
        }
    }
    out
}

pub fn walk(body: &[S]) -> Vec<S> {
    let mut out = Vec::new();
    walk_stmts(body, true, &mut out);
    out
}

// ───────────── back to English, for messages ─────────────

pub fn op_words(op: &str) -> &'static str {
    match op {
        "+" => "plus",
        "-" => "minus",
        "*" => "times",
        "/" => "divided by",
        "%" => "mod",
        _ => "to the power of",
    }
}

pub fn cmp_words(op: &str) -> &'static str {
    match op {
        ">" => "is more than",
        "<" => "is less than",
        ">=" => "is at least",
        "<=" => "is at most",
        "!=" => "is not",
        "==" | "~=" => "is",
        "contains" => "contains",
        "password" => "matches the password hash",
        "pattern" => "matches the pattern",
        "pattern_in" => "contains a match for the pattern",
        _ => "starts with",
    }
}

/// How builtins are written: "{0} rounded", "the square root of {0}" (plainc has the same table).
const BUILTIN_FORMS: &[(&str, &str)] = &[
    ("buffer_read_int", "binary integer {1} at {2} from {0} {3}"),
    ("buffer_write_int", "binary integer {1} at {2} in {0} {3} with {4}"),
    ("buffer_read_float", "binary decimal {1} at {2} from {0} {3}"),
    ("buffer_write_float", "binary decimal {1} at {2} in {0} {3} with {4}"),
    ("c_packet", "C packet {3} from {4} with {1}, {2} and {0}"),
    ("buffer_set", "{0} with byte {1} set to {2}"),
    ("buffer_slice", "bytes {1} to {2} of {0}"),
    ("buffer_get", "byte {1} of {0}"),
    ("buffer_new", "a byte buffer of size {0}"),
    ("squared", "{0} squared"),
    ("round", "{0} rounded"),
    ("round_up", "{0} rounded up"),
    ("round_down", "{0} rounded down"),
    ("unicode_nfc", "unicode nfc of {0}"),
    ("unicode_lower", "unicode lowercase of {0}"),
    ("unicode_upper", "unicode uppercase of {0}"),
    ("unicode_grapheme_count", "unicode grapheme count of {0}"),
    ("upper", "{0} in uppercase"),
    ("path_part", "{0} as a part of an address"),
    ("db_indexes", "the declared indexes of the table {1} in the database {0}"),
    ("db_rows", "the rows of the table {1} in the database {0}"),
    ("db_keep", "{2} kept in the table {1} of the database {0}"),
    ("thousands", "{0} with thousands separators"),
    ("chart_value", "{0}"),
    ("bytes", "{0} as bytes"),
    ("percent", "{0} as a percent"),
    ("compact", "{0} in compact form"),
    ("lower", "{0} in lowercase"),
    ("trim", "{0} trimmed"),
    ("to_int", "{0} as a number"),
    ("to_float", "{0} as a decimal"),
    ("to_text", "{0} as text"),
    ("to_json", "{0} as json"),
    ("html", "{0} as html"),
    ("fill", "{0} filled with {1}"),
    ("join", "{0} joined with {1}"),
    ("split", "{0} split by {1}"),
    ("replace", "{0} with {1} replaced by {2}"),
    ("repeat_text", "{0} repeated {1} times"),
    ("pad", "{0} padded to {1}"),
    ("pad_left", "{0} padded on the left to {1}"),
    ("decimals", "{0} with {1} decimals"),
    ("position", "the position of {0} in {1}"),
    ("length", "the length of {0}"),
    ("sum", "the sum of {0}"),
    ("average", "the average of {0}"),
    ("largest", "the largest of {0}"),
    ("smallest", "the smallest of {0}"),
    ("sqrt", "the square root of {0}"),
    ("abs", "the absolute value of {0}"),
    ("words", "the words of {0}"),
    ("lines", "the lines of {0}"),
    ("letters", "the letters of {0}"),
    ("sin", "the sine of {0}"),
    ("cos", "the cosine of {0}"),
    ("tan", "the tangent of {0}"),
    ("log", "the logarithm of {0}"),
    ("code", "the code of {0}"),
    ("char", "the letter with code {0}"),
    ("env", "the environment variable {0}"),
    ("form_value", "the form field {0}"),
    ("form_token", "the form token"),
    ("visitor_zone", "their time zone"),
    ("https", "the site uses HTTPS with the certificate {0} and the key {1}"),
    ("now", "the current time"),
    ("timestamp", "the current timestamp"),
    ("millis", "the current time in milliseconds"),
    ("exit_code", "the exit code"),
    ("request_path", "the request path"),
    ("request_body", "the body of the request"),
    ("request_header", "the header {0}"),
    ("web_status", "reply with status {0}"),
    ("web_signature", "the signature in {0} is valid with {1}"),
    ("arguments", "the arguments"),
    ("error_kind", "the error kind"),
    ("file_text", "the file {0}"),
    ("file_exists", "the file {0} exists"),
    ("is_number", "{0} is a number"),
    ("known", "{0} of {1} is known"),
    ("fetch", "the page at {0}"),
    ("post", "{0} sent to {1}"),
    ("redis_get", "the Redis value for {1} on {0} within {2} milliseconds"),
    ("redis_set", "write a Redis value {2} for {1} on {0} with TTL {3} and timeout {4} milliseconds"),
    ("redis_delete", "delete the Redis key {1} on {0} within {2} milliseconds"),
    ("fetch_with", "the page at {0}, waiting at most {1} seconds, trying {2} times"),
    ("post_with", "{0} sent to {1}, waiting at most {2} seconds, trying {3} times"),
    ("setting", "the setting {0}"),
    ("email", "send an email to {0} with the subject {1} saying {2}"),
    ("fetch_header", "the page at {0}, waiting at most {1} seconds, trying {2} times, with the header {3} set to {4}"),
    ("post_header", "{0} sent to {1}, waiting at most {2} seconds, trying {3} times, with the header {4} set to {5}"),
    ("redirect", "go to {0}"),
    ("new_visit", "start a new visit"),
    ("new_id", "a new id"),
    ("new_id_like", "a new id like {0}"),
    ("serve_files", "serve the files in the folder {0}"),
    ("app_name", "the app is called {0}"),
    ("app_piece", "the {0} of the screen with {1}"),
    ("run", "run {0}"),
    ("run_output", "the output of running {0}"),
    ("random_float", "a random decimal from {0} to {1}"),
    ("kind_name", "the kind name of {0}"),
    ("to_exact", "{0} exactly"),
    ("password_hash", "{0} hashed as a password"),
    ("moment_now", "the current moment"),
    ("seconds_after", "{1} seconds after {0}"),
    ("seconds_before", "{1} seconds before {0}"),
    ("seconds_between", "the seconds between {0} and {1}"),
    ("minutes_after", "{1} minutes after {0}"),
    ("minutes_before", "{1} minutes before {0}"),
    ("minutes_between", "the minutes between {0} and {1}"),
    ("hours_after", "{1} hours after {0}"),
    ("hours_before", "{1} hours before {0}"),
    ("hours_between", "the hours between {0} and {1}"),
    ("days_after", "{1} days after {0}"),
    ("days_before", "{1} days before {0}"),
    ("days_between", "the days between {0} and {1}"),
    ("weeks_after", "{1} weeks after {0}"),
    ("weeks_before", "{1} weeks before {0}"),
    ("weeks_between", "the weeks between {0} and {1}"),
    ("months_after", "{1} months after {0}"),
    ("months_before", "{1} months before {0}"),
    ("months_between", "the months between {0} and {1}"),
    ("years_after", "{1} years after {0}"),
    ("years_before", "{1} years before {0}"),
    ("years_between", "the years between {0} and {1}"),
    ("in_zone", "{0} in the time zone {1}"),
    ("date_format", "{0} written in the format {1}"),
    ("date_read", "{0} read in the format {1}"),
    ("json_text", "the text at the path {0} in {1}"),
    ("json_int", "the number at the path {0} in {1}"),
    ("json_float", "the decimal at the path {0} in {1}"),
    ("json_bool", "the yes or no at the path {0} in {1}"),
    ("json_json", "the json at the path {0} in {1}"),
    ("json_items", "the items at the path {0} in {1}"),
    ("json_keys", "the keys at the path {0} in {1}"),
    ("json_shape", "the shape at the path {0} in {1}"),
    ("json_texts", "the texts at the path {0} in {1}"),
    ("json_ints", "the numbers at the path {0} in {1}"),
    ("json_floats", "the decimals at the path {0} in {1}"),
    ("or_else", "{0} defaulting to {1}"),
    ("pattern_all", "every match of the pattern {0} in {1}"),
    ("pattern_replace", "{0} with every match of the pattern {1} replaced by {2}"),
    ("ui_page", "a page titled {0} with {1}"),
    ("ui_heading", "a heading saying {0}"),
    ("ui_paragraph", "a paragraph saying {0}"),
    ("ui_button", "a button saying {0}"),
    ("ui_field", "a text field named {0}"),
    ("ui_password", "a password field named {0}"),
    ("ui_list", "a list showing {0}"),
    ("ui_link", "a link saying {0} to {1}"),
    ("ui_form", "a form sending to {0} with {1}"),
];

pub fn english(e: &Expr, top: bool) -> String {
    let wrap = |s: String| if top { s } else { format!("({})", s) };
    match &e.k {
        Ex::Num(n) => n.to_string(),
        Ex::Dec(x) => float_repr(*x),
        Ex::BoolLit(b) => b.to_string(),
        Ex::Text(s) => json_str(s),
        Ex::Var(v) => if v.display.is_empty() { v.name.clone() } else { v.display.clone() },
        Ex::Bin(op, l, r) => wrap(format!("{} {} {}", english(l, false), op_words(op), english(r, false))),
        Ex::Cmp { op, left, right, .. } => format!("{} {} {}", english(left, true), cmp_words(op), english(right, true)),
        Ex::Logic(op, xs) => {
            if op == "not" {
                format!("not ({})", english(&xs[0], true))
            } else {
                xs.iter().map(|a| format!("({})", english(a, true))).collect::<Vec<_>>().join(&format!(" {} ", op))
            }
        }
        Ex::Msg => "the message".into(),
        Ex::Name => "their name".into(),
        Ex::MsgNum => "the number they sent".into(),
        Ex::Random(a, b) => format!("a random number from {} to {}", english(a, true), english(b, true)),
        Ex::OneOf(xs) => format!("one of {}", xs.iter().map(|x| english(x, true)).collect::<Vec<_>>().join(", ")),
        Ex::RandomItem(x) => format!("one of {}", english(x, true)),
        Ex::Concat(xs) => wrap(xs.iter().map(|x| english(x, true)).collect::<Vec<_>>().join(" and then ")),
        Ex::ListLit(xs) if xs.is_empty() => "an empty list".into(),
        Ex::ListLit(xs) => {
            let s = xs.iter().map(|x| english(x, xs.len() < 2)).collect::<Vec<_>>().join(", ");
            if top || xs.len() < 2 { s } else { format!("({})", s) }
        }
        Ex::EmptyMap => "an empty table".into(),
        Ex::IsNum => "the message is a number".into(),
        Ex::FromJson(x, spec, _) => wrap(format!("{} as {}", english(x, false), spec_phrase(spec))),
        Ex::Index { container, index, .. } => match index {
            None => format!("the last item of {}", english(container, true)),
            Some(i) => format!("item {} of {}", english(i, true), english(container, true)),
        },
        Ex::Slice(c, a, b) => format!("items {} to {} of {}", english(a, true), english(b, true), english(c, true)),
        Ex::Lookup { table, key, .. } => format!("{} of {}", english(table, true), english(key, true)),
        Ex::Call { func, args: xs } => {
            let sig = func.borrow();
            let mut out = Vec::new();
            let mut k = 0;
            for el in &sig.pattern {
                match el {
                    Pat::Param(_) => {
                        out.push(english(&xs[k], false));
                        k += 1;
                    }
                    Pat::Lit { value, .. } => out.push(value.clone()),
                }
            }
            wrap(out.join(" "))
        }
        Ex::Builtin(n, xs) if n == "app_piece" && xs.len() == 2 && matches!(&xs[1].k, Ex::ListLit(items) if items.is_empty()) => {
            format!("the {} of the screen", english(&xs[0], false)) // a part with nothing in it: "chart end"
        }
        Ex::Builtin(n, xs) if n == "db_query" && xs.len() >= 2 => {
            let mut s = format!("the query {} on {}", english(&xs[1], false), english(&xs[0], false));
            if xs.len() > 2 {
                s += &format!(" with {}", xs[2..].iter().map(|a| english(a, false)).collect::<Vec<_>>().join(", "));
            }
            wrap(s)
        }
        Ex::Builtin(n, xs)
            if BUILTIN_FORMS.iter().any(|(name, form)| name == n && form.matches('{').count() == xs.len()) =>
        {
            let form = BUILTIN_FORMS.iter().find(|(name, _)| name == n).unwrap().1;
            let args: Vec<String> = xs.iter().map(|a| english(a, false)).collect();
            let mut s = String::new();
            let mut rest = form;
            while let Some(open) = rest.find('{') {
                s.push_str(&rest[..open]);
                let close = open + rest[open..].find('}').unwrap();
                s.push_str(&args[rest[open + 1..close].parse::<usize>().unwrap()]);
                rest = &rest[close + 1..];
            }
            s.push_str(rest);
            if top || xs.is_empty() { s } else { format!("({})", s) }
        }
        Ex::Builtin(n, xs) => {
            if xs.len() == 1 {
                format!("{} of {}", n.replace('_', " "), english(&xs[0], false))
            } else {
                format!("{} of ({})", n.replace('_', " "), xs.iter().map(|a| english(a, true)).collect::<Vec<_>>().join(", "))
            }
        }
        Ex::Field { obj, field, display, .. } => {
            format!("the {} of {}", if display.is_empty() { field } else { display }, english(obj, false))
        }
        Ex::New(k, inits) => {
            if inits.is_empty() {
                return format!("a new {}", k.display);
            }
            let given: Vec<String> = inits
                .iter()
                .map(|(f, v)| format!("{} {}", k.field_display.get(f).cloned().unwrap_or_else(|| f.clone()), english(v, false)))
                .collect();
            let list = if given.len() > 1 {
                format!("{} and {}", given[..given.len() - 1].join(", "), given[given.len() - 1])
            } else {
                given[0].clone()
            };
            wrap(format!("a new {} with {}", k.display, list))
        }
        Ex::Nothing => "nothing".into(),
        Ex::ErrorText => "the error".into(),
        Ex::Comprehension { var, items, expr, cond } => {
            let mut base = format!("every {} in {}", english(var, true), english(items, true));
            if let Some(x) = expr {
                base = format!("{} for {}", english(x, true), base);
            }
            if let Some(c) = cond {
                base = format!("{} where {}", base, english(c, true));
            }
            wrap(base)
        }
        Ex::BestBy { var, items, key, largest } => format!(
            "the {} in {} with the {} {}",
            english(var, true),
            english(items, true),
            if *largest { "largest" } else { "smallest" },
            {
                let k = english(key, true);
                k.strip_prefix("the ").map(|s| s.to_string()).unwrap_or(k)
            }
        ),
        Ex::IsKind(x, k) => format!("{} is a {}", english(x, true), k.name),
        Ex::ToMoney { expr, name, .. } => format!("{} {}", english(expr, false), name),
        Ex::Foreign { lang, symbol, .. } => format!("the {} function \"{}\"", lang, symbol),
        Ex::Parallel { items, value, keep } => {
            let lam = value.as_ref().or(keep.as_ref()).unwrap();
            let param = match &lam.k {
                Ex::Lambda { params, .. } => params[0].clone(),
                _ => String::new(),
            };
            let body_of = |l: &E| match &l.k {
                Ex::Lambda { body, .. } => english(body, true),
                _ => String::new(),
            };
            let mut base = format!("every {} in {}", param, english(items, true));
            if let Some(v) = value {
                base = format!("{} for {}", body_of(v), base);
            }
            if let Some(k) = keep {
                base = format!("{} where {}", base, body_of(k));
            }
            base + " at the same time"
        }
        Ex::Background(w) => match &w.k {
            Ex::Lambda { body, .. } => wrap(format!("{}, in the background", english(body, true))),
            _ => String::new(),
        },
        Ex::Await(j) => format!("the result of {}", english(j, false)),
        Ex::Lambda { params, body, .. } => wrap(format!("a function that turns {} into {}", params.join(" and "), english(body, true))),
        Ex::Apply { func, args: xs } => wrap(format!(
            "{} applied to {}",
            english(func, false),
            xs.iter().map(|a| english(a, false)).collect::<Vec<_>>().join(" and ")
        )),
        _ => e.to_string(),
    }
}

pub fn en(e: &Expr) -> String {
    english(e, true)
}

// ───────────── copies of generic functions ─────────────

/// A fresh copy of a function body for one use of a generic function: new nodes (so new types),
/// the same functions and kinds, local variables moved to the new function's name.
pub fn clone_body(body: &[S], old: &str, new: &str) -> Vec<S> {
    body.iter().map(|s| clone_stmt(s, old, new)).collect()
}

fn ce(e: &E, old: &str, new: &str) -> E {
    let c = |x: &E| ce(x, old, new);
    let cs = |xs: &[E]| xs.iter().map(|x| ce(x, old, new)).collect::<Vec<_>>();
    let co = |x: &Option<E>| x.as_ref().map(|x| ce(x, old, new));
    let k = match &e.k {
        Ex::Num(n) => Ex::Num(*n),
        Ex::Dec(x) => Ex::Dec(*x),
        Ex::Text(s) => Ex::Text(s.clone()),
        Ex::BoolLit(b) => Ex::BoolLit(*b),
        Ex::Truth => Ex::Truth,
        Ex::Var(v) => {
            let mut v = v.clone();
            if v.func == old {
                v.func = new.to_string();
            } else if v.func.starts_with("fn.") {
                v.func = format!("{}.{}", v.func, new); // a function value inside the copy gets its own name
            }
            Ex::Var(v)
        }
        Ex::Bin(op, l, r) => Ex::Bin(op.clone(), c(l), c(r)),
        Ex::Cmp { op, left, right, kind } => {
            Ex::Cmp { op: op.clone(), left: c(left), right: c(right), kind: RefCell::new(kind.borrow().clone()) }
        }
        Ex::Logic(op, xs) => Ex::Logic(op.clone(), cs(xs)),
        Ex::Random(a, b) => Ex::Random(c(a), c(b)),
        Ex::OneOf(xs) => Ex::OneOf(cs(xs)),
        Ex::RandomItem(x) => Ex::RandomItem(c(x)),
        Ex::Concat(xs) => Ex::Concat(cs(xs)),
        Ex::ListLit(xs) => Ex::ListLit(cs(xs)),
        Ex::EmptyMap => Ex::EmptyMap,
        Ex::Index { container, index, kind } => {
            Ex::Index { container: c(container), index: co(index), kind: RefCell::new(kind.borrow().clone()) }
        }
        Ex::Slice(a, b, d) => Ex::Slice(c(a), c(b), c(d)),
        Ex::Lookup { table, key, or_zero } => Ex::Lookup { table: c(table), key: c(key), or_zero: *or_zero },
        Ex::Builtin(n, xs) => Ex::Builtin(n.clone(), cs(xs)),
        Ex::Call { func, args } => Ex::Call { func: RefCell::new(func.borrow().clone()), args: cs(args) },
        Ex::New(k, inits) => Ex::New(k.clone(), inits.iter().map(|(f, x)| (f.clone(), c(x))).collect()),
        Ex::Field { obj, field, display, kind } => Ex::Field {
            obj: c(obj),
            field: field.clone(),
            display: display.clone(),
            kind: RefCell::new(kind.borrow().clone()),
        },
        Ex::Nothing => Ex::Nothing,
        Ex::FromJson(x, spec, _) => Ex::FromJson(c(x), spec.clone(), Cell::new(false)),
        Ex::IsKind(x, k) => Ex::IsKind(c(x), k.clone()),
        Ex::ErrorText => Ex::ErrorText,
        Ex::Comprehension { var, items, expr, cond } => {
            Ex::Comprehension { var: c(var), items: c(items), expr: co(expr), cond: co(cond) }
        }
        Ex::BestBy { var, items, key, largest } => Ex::BestBy { var: c(var), items: c(items), key: c(key), largest: *largest },
        Ex::Lambda { name, params, body, captures } => Ex::Lambda {
            name: format!("{}.{}", name, new),
            params: params.clone(),
            body: c(body),
            captures: captures.iter().map(|(i, o)| (c(i), c(o))).collect(),
        },
        Ex::Apply { func, args } => Ex::Apply { func: c(func), args: cs(args) },
        Ex::Parallel { items, value, keep } => Ex::Parallel { items: c(items), value: co(value), keep: co(keep) },
        Ex::ToMoney { expr, currency, name, digits, .. } => Ex::ToMoney {
            expr: c(expr),
            currency: currency.clone(),
            name: name.clone(),
            digits: *digits,
            source: RefCell::new(String::new()),
            cents: Cell::new(0),
        },
        Ex::Foreign { name, lang, symbol, library, params, ret } => Ex::Foreign {
            name: name.clone(),
            lang: lang.clone(),
            symbol: symbol.clone(),
            library: library.clone(),
            params: params.clone(),
            ret: ret.clone(),
        },
        Ex::Background(w) => Ex::Background(c(w)),
        Ex::Await(j) => Ex::Await(c(j)),
        Ex::Msg => Ex::Msg,
        Ex::Name => Ex::Name,
        Ex::MsgNum => Ex::MsgNum,
        Ex::IsNum => Ex::IsNum,
    };
    let mut cloned = ex(k);
    if let Some(node) = Rc::get_mut(&mut cloned) {
        node.navigation = e.navigation.clone();
    }
    cloned
}

fn clone_stmt(s: &S, old: &str, new: &str) -> S {
    let c = |x: &E| ce(x, old, new);
    let cs = |xs: &[E]| xs.iter().map(|x| ce(x, old, new)).collect::<Vec<_>>();
    let cb = |b: &Body| body(clone_body(&b.borrow(), old, new));
    let co = |b: &RefCell<Option<Vec<S>>>| RefCell::new(b.borrow().as_ref().map(|v| clone_body(v, old, new)));
    let k = match &s.k {
        St::Assign { target, expr } => St::Assign { target: c(target), expr: c(expr) },
        St::AddTo { target, expr, create, kind } => {
            St::AddTo { target: c(target), expr: c(expr), create: *create, kind: RefCell::new(kind.borrow().clone()) }
        }
        St::Print(p) => St::Print(cs(p)),
        St::WriteFile { path, parts, append } => St::WriteFile { path: c(path), parts: cs(parts), append: *append },
        St::Reply { parts, buttons } => St::Reply { parts: cs(parts), buttons: cs(buttons) },
        St::Repeat { count, body } => St::Repeat { count: c(count), body: cb(body) },
        St::While { cond, body } => St::While { cond: c(cond), body: cb(body) },
        St::ForEach { var, items, body, kind } => {
            St::ForEach { var: c(var), items: c(items), body: cb(body), kind: RefCell::new(kind.borrow().clone()) }
        }
        St::ForRange { var, start, end, body, down } => {
            St::ForRange { var: c(var), start: c(start), end: c(end), body: cb(body), down: *down }
        }
        St::If { cond, then, else_ } => St::If { cond: c(cond), then: cb(then), else_: co(else_) },
        St::Break => St::Break,
        St::Continue => St::Continue,
        St::Exit => St::Exit,
        St::Return(e) => St::Return(e.as_ref().map(c)),
        St::RemoveValue { items, value } => St::RemoveValue { items: c(items), value: c(value) },
        St::RemoveAt { items, index } => St::RemoveAt { items: c(items), index: c(index) },
        St::RemoveKey { table, key } => St::RemoveKey { table: c(table), key: c(key) },
        St::CopyFile(xs) => St::CopyFile(cs(xs)),
        St::DeleteFile(p) => St::DeleteFile(c(p)),
        St::Sort { items, var, key, descending } => {
            St::Sort { items: c(items), var: var.as_ref().map(c), key: key.as_ref().map(c), descending: *descending }
        }
        St::Eval(e) => St::Eval(c(e)),
        St::Try { body, handler } => St::Try { body: cb(body), handler: co(handler) },
        St::Fail(p, k) => St::Fail(cs(p), k.clone()),
        St::Reverse(e) => St::Reverse(c(e)),
        St::Ask { prompt, target } => St::Ask { prompt: c(prompt), target: c(target) },
        St::CallStmt(e) => St::CallStmt(c(e)),
        St::Persist(e) => St::Persist(c(e)),
        St::Handler { cond, body } => St::Handler { cond: c(cond), body: cb(body) },
        St::FuncDef(sig) => St::FuncDef(sig.clone()),
    };
    let cloned = Rc::new(Stmt { line: s.line, file: s.file.clone(), authored_if: s.authored_if.clone(), k });
    return_sites::propagate(s, &cloned);
    cloned
}

/// Names of the variables used anywhere inside some statements (function bodies included).
pub fn var_names(body: &[S], out: &mut std::collections::HashSet<String>) {
    for s in walk(body) {
        for e in stmt_exprs(&s) {
            expr_var_names(&e, out);
        }
    }
}

fn expr_var_names(e: &E, out: &mut std::collections::HashSet<String>) {
    if let Ex::Var(v) = &e.k {
        out.insert(v.name.clone());
    }
    for c in children(e) {
        expr_var_names(&c, out);
    }
}

/// The expressions directly inside an expression.
pub fn children(e: &E) -> Vec<E> {
    match &e.k {
        Ex::Bin(_, l, r) | Ex::Random(l, r) => vec![l.clone(), r.clone()],
        Ex::Cmp { left, right, .. } => vec![left.clone(), right.clone()],
        Ex::Logic(_, xs) | Ex::OneOf(xs) | Ex::Concat(xs) | Ex::ListLit(xs) | Ex::Builtin(_, xs) => xs.clone(),
        Ex::RandomItem(x) | Ex::FromJson(x, _, _) | Ex::IsKind(x, _) | Ex::ToMoney { expr: x, .. } => vec![x.clone()],
        Ex::Background(x) | Ex::Await(x) => vec![x.clone()],
        Ex::Index { container, index, .. } => {
            let mut v = vec![container.clone()];
            v.extend(index.clone());
            v
        }
        Ex::Slice(a, b, c) => vec![a.clone(), b.clone(), c.clone()],
        Ex::Lookup { table, key, .. } => vec![table.clone(), key.clone()],
        Ex::Call { args, .. } => args.clone(),
        Ex::New(_, inits) => inits.iter().map(|(_, x)| x.clone()).collect(),
        Ex::Field { obj, .. } => vec![obj.clone()],
        Ex::Comprehension { var, items, expr, cond } => {
            let mut v = vec![var.clone(), items.clone()];
            v.extend(expr.clone());
            v.extend(cond.clone());
            v
        }
        Ex::BestBy { var, items, key, .. } => vec![var.clone(), items.clone(), key.clone()],
        Ex::Lambda { body, captures, .. } => {
            let mut v: Vec<E> = captures.iter().map(|(_, o)| o.clone()).collect();
            v.push(body.clone());
            v
        }
        Ex::Apply { func, args } => {
            let mut v = vec![func.clone()];
            v.extend(args.iter().cloned());
            v
        }
        Ex::Parallel { items, value, keep } => {
            let mut v = vec![items.clone()];
            v.extend(value.clone());
            v.extend(keep.clone());
            v
        }
        _ => vec![],
    }
}

/// An expression and everything inside it, depth first.
pub fn walk_expr(e: &E, out: &mut Vec<E>) {
    out.push(e.clone());
    for c in children(e) {
        walk_expr(&c, out);
    }
}

/// Every function value written in the program, once each, in a fixed order (plainc has the same).
pub fn lambdas_in(prog: &[S]) -> Vec<E> {
    let mut out: Vec<E> = Vec::new();
    let mut seen = std::collections::HashSet::new();
    for s in walk(prog) {
        for top in stmt_exprs(&s) {
            let mut all = Vec::new();
            walk_expr(&top, &mut all);
            for e in all {
                if let Ex::Lambda { name, .. } = &e.k {
                    if seen.insert(name.clone()) {
                        out.push(e.clone());
                    }
                }
            }
        }
    }
    out
}

/// Every C or Python function used in the program, once each, in a fixed order (plainc has the same).
pub fn foreign_in(prog: &[S]) -> Vec<E> {
    let mut out: Vec<E> = Vec::new();
    let mut seen = std::collections::HashSet::new();
    for s in walk(prog) {
        for top in stmt_exprs(&s) {
            let mut all = Vec::new();
            walk_expr(&top, &mut all);
            for e in all {
                if let Ex::Foreign { name, .. } = &e.k {
                    if seen.insert(name.clone()) {
                        out.push(e.clone());
                    }
                }
            }
        }
    }
    out
}

/// The expressions directly inside a statement (not inside its nested statements).
pub fn stmt_exprs(s: &Stmt) -> Vec<E> {
    match &s.k {
        St::Assign { target, expr } | St::AddTo { target, expr, .. } => vec![target.clone(), expr.clone()],
        St::Print(p) | St::Fail(p, _) => p.clone(),
        St::WriteFile { path, parts, .. } => {
            let mut v = vec![path.clone()];
            v.extend(parts.iter().cloned());
            v
        }
        St::Reply { parts, buttons } => parts.iter().chain(buttons.iter()).cloned().collect(),
        St::Repeat { count: x, .. } | St::While { cond: x, .. } | St::If { cond: x, .. } | St::Handler { cond: x, .. } => {
            vec![x.clone()]
        }
        St::ForEach { var, items, .. } => vec![var.clone(), items.clone()],
        St::ForRange { var, start, end, .. } => vec![var.clone(), start.clone(), end.clone()],
        St::Return(e) => e.iter().cloned().collect(),
        St::RemoveValue { items: a, value: b } | St::RemoveAt { items: a, index: b } | St::RemoveKey { table: a, key: b } => {
            vec![a.clone(), b.clone()]
        }
        St::CopyFile(xs) => xs.clone(),
        St::DeleteFile(x) | St::Eval(x) | St::Reverse(x) | St::CallStmt(x) | St::Persist(x) => vec![x.clone()],
        St::Sort { items, var, key, .. } => {
            let mut v = vec![items.clone()];
            v.extend(var.clone());
            v.extend(key.clone());
            v
        }
        St::Ask { prompt, target } => vec![prompt.clone(), target.clone()],
        _ => vec![],
    }
}

/// do the following as one change: a Try whose handler undoes what its body changed and fails again.
pub fn is_as_one(s: &Stmt) -> bool {
    if let St::Try { handler, .. } = &s.k {
        if let Some(h) = handler.borrow().as_ref() {
            if h.len() == 1 {
                if let St::Eval(e) = &h[0].k {
                    return matches!(&e.k, Ex::Builtin(n, _) if n == "as_one_undo" || n == "indexed_undo");
                }
            }
        }
    }
    false
}

/// The names whose values a change made as one keeps, to put back if it fails (plainc: as_one_names): every name
/// it mentions (of its own function, the program's and the visitor's), and the program's and the visitor's names
/// that the functions it calls mention.
pub fn as_one_names(body: &[S], prog: &[S], func: &str) -> Vec<E> {
    struct W<'a> {
        out: Vec<E>,
        seen: std::collections::HashSet<(String, String, String)>,
        funcs: std::collections::HashSet<String>,
        lams: bool,
        prog: &'a [S],
        func: &'a str,
    }
    impl W<'_> {
        fn var(&mut self, e: &E, own: bool) {
            if let Ex::Var(v) = &e.k {
                if v.scope == "global" || v.scope == "user" || (own && v.scope == "local" && v.func == self.func) {
                    let key = (v.scope.clone(), v.name.clone(), if v.scope == "local" { v.func.clone() } else { String::new() });
                    if self.seen.insert(key) {
                        self.out.push(e.clone());
                    }
                }
            }
        }
        fn stmts(&mut self, body: &[S], own: bool) {
            let mut all = Vec::new();
            walk_stmts(body, false, &mut all);
            for s in all {
                for top in stmt_exprs(&s) {
                    self.expr(&top, own);
                }
            }
        }
        fn func_(&mut self, sig: &Sig) {
            if self.funcs.insert(sig.name.clone()) {
                let body = sig.body.borrow().clone();
                self.stmts(&body, false);
                if let Some((_, versions, _)) = &sig.dispatch {
                    for (version, _) in versions {
                        self.func_(version);
                    }
                }
            }
        }
        fn expr(&mut self, e: &E, own: bool) {
            let mut all = Vec::new();
            walk_expr(e, &mut all);
            for x in all {
                match &x.k {
                    Ex::Var(_) => self.var(&x, own),
                    Ex::Call { func, .. } => {
                        let sig = func.borrow().clone();
                        self.func_(&sig);
                    }
                    Ex::Apply { .. } if !self.lams => {
                        self.lams = true;
                        for lam in lambdas_in(self.prog) {
                            if let Ex::Lambda { body, .. } = &lam.k {
                                self.expr(body, false);
                            }
                        }
                    }
                    _ => {}
                }
            }
        }
    }
    let mut w = W {
        out: Vec::new(),
        seen: std::collections::HashSet::new(),
        funcs: std::collections::HashSet::new(),
        lams: false,
        prog,
        func,
    };
    w.stmts(body, true);
    w.out
}

/// Whether an expression reads the program's name (not one that "every x in …" gives its own value to).
pub fn free_reads(e: &E, name: &str) -> bool {
    match &e.k {
        Ex::Var(v) => v.name == name && v.scope == "global",
        Ex::Comprehension { var, items, .. } | Ex::BestBy { var, items, .. }
            if matches!(&var.k, Ex::Var(v) if v.name == name) =>
        {
            free_reads(items, name)
        }
        _ => children(e).iter().any(|c| free_reads(c, name)),
    }
}

fn var_named(e: &E, name: &str) -> bool {
    matches!(&e.k, Ex::Var(v) if v.name == name)
}

/// Whether a rule's statements may read the program's name before giving it a value of their own: (may read,
/// surely set at the end). plainc: read_before_set.
pub fn read_before_set(body: &[S], name: &str, done0: bool) -> (bool, bool) {
    let mut done = done0;
    for s in body {
        let reads = |done: bool, es: &[E]| !done && es.iter().any(|e| free_reads(e, name));
        match &s.k {
            St::Assign { target, expr } if var_named(target, name) => {
                if reads(done, &[expr.clone()]) {
                    return (true, done);
                }
                done = true;
            }
            St::ForEach { var, items, body, .. } => {
                if reads(done, &[items.clone()]) {
                    return (true, done);
                }
                if read_before_set(&body.borrow(), name, done || var_named(var, name)).0 {
                    return (true, done);
                }
            }
            St::ForRange { var, start, end, body, .. } => {
                if reads(done, &[start.clone(), end.clone()]) {
                    return (true, done);
                }
                if read_before_set(&body.borrow(), name, done || var_named(var, name)).0 {
                    return (true, done);
                }
            }
            St::If { cond, then, else_ } => {
                if reads(done, &[cond.clone()]) {
                    return (true, done);
                }
                let (bad, a) = read_before_set(&then.borrow(), name, done);
                if bad {
                    return (true, done);
                }
                let els = else_.borrow().clone().unwrap_or_default();
                let (bad, b) = read_before_set(&els, name, done);
                if bad {
                    return (true, done);
                }
                done = a && b;
            }
            St::While { cond: x, body } | St::Repeat { count: x, body } => {
                if reads(done, &[x.clone()]) || read_before_set(&body.borrow(), name, done).0 {
                    return (true, done);
                }
            }
            St::Try { body, handler } => {
                let h = handler.borrow().clone().unwrap_or_default();
                if read_before_set(&body.borrow(), name, done).0 || read_before_set(&h, name, done).0 {
                    return (true, done);
                }
            }
            St::Sort { items, var: Some(v), .. } if var_named(v, name) => {
                if reads(done, &[items.clone()]) {
                    return (true, done);
                }
            }
            _ => {
                if reads(done, &stmt_exprs(s)) {
                    return (true, done);
                }
            }
        }
    }
    (false, done)
}

/// The program's names that are a rule's own (plainc: rule_temporaries): used only in rules, and in each rule given
/// a value before they are read. Each request gets its own, so rules can run at the same time.
pub fn rule_temporaries(prog: &[S]) -> Vec<String> {
    fn mentioned(stmts: &[S]) -> Vec<String> {
        let mut out: Vec<String> = Vec::new();
        let mut all = Vec::new();
        walk_stmts(stmts, true, &mut all);
        for s in all {
            for top in stmt_exprs(&s) {
                let mut es = Vec::new();
                walk_expr(&top, &mut es);
                for e in es {
                    if let Ex::Var(v) = &e.k {
                        if v.scope == "global" && !out.contains(&v.name) {
                            out.push(v.name.clone());
                        }
                    }
                }
            }
        }
        out
    }
    let handlers: Vec<S> = prog.iter().filter(|s| matches!(s.k, St::Handler { .. }) && !is_job(s)).cloned().collect();
    let rest: Vec<S> =
        prog.iter().filter(|s| !matches!(s.k, St::Handler { .. } | St::FuncDef(_)) || is_job(s)).cloned().collect();
    let mut outside: std::collections::HashSet<String> = mentioned(&rest).into_iter().collect();
    for s in prog {
        if let St::FuncDef(sig) = &s.k {
            outside.extend(mentioned(&sig.body.borrow()));
        }
    }
    let bodies: Vec<Vec<S>> = handlers
        .iter()
        .map(|h| match &h.k {
            St::Handler { body, .. } => body.borrow().clone(),
            _ => unreachable!(),
        })
        .collect();
    let mut names: Vec<String> = Vec::new();
    for b in &bodies {
        for n in mentioned(b) {
            if !names.contains(&n) {
                names.push(n);
            }
        }
    }
    names
        .into_iter()
        .filter(|n| !outside.contains(n) && !bodies.iter().any(|b| mentioned(b).contains(n) && read_before_set(b, n, false).0))
        .collect()
}

#[derive(Clone)]
enum Own {
    Temps(std::rc::Rc<std::collections::HashSet<String>>),
    Func(String, Vec<String>),
    Lam(String),
}

impl Own {
    fn has(&self, v: &VarRef) -> bool {
        match self {
            Own::Temps(t) => v.scope == "global" && t.contains(&v.name),
            Own::Func(f, params) => v.scope == "local" && &v.func == f && !params.contains(&v.name),
            Own::Lam(l) => v.scope == "local" && &v.func == l,
        }
    }
}

fn is_fresh(e: &E) -> bool {
    matches!(e.k, Ex::ListLit(_) | Ex::EmptyMap | Ex::Comprehension { .. } | Ex::New(..))
}

/// What each rule of a site may change (plainc: rule_kinds): 0 nothing outside the request, 1 only the visitor's
/// own values, 2 what visitors share (or something outside the program).
pub fn rule_kinds(prog: &[S], temps: &[String]) -> Vec<i32> {
    struct K<'a> {
        prog: &'a [S],
        memo: std::collections::HashMap<String, i32>,
    }
    fn fresh(stmts: &[S], names: &std::collections::HashSet<String>) -> std::collections::HashSet<String> {
        let mut ok = names.clone();
        let mut all = Vec::new();
        walk_stmts(stmts, true, &mut all);
        for s in all {
            match &s.k {
                St::Assign { target, expr } => {
                    if let Ex::Var(v) = &target.k {
                        if !is_fresh(expr) {
                            ok.remove(&v.name);
                        }
                    }
                }
                St::ForEach { var, .. } | St::ForRange { var, .. } | St::Sort { var: Some(var), .. } => {
                    if let Ex::Var(v) = &var.k {
                        ok.remove(&v.name);
                    }
                }
                _ => {}
            }
            for top in stmt_exprs(&s) {
                let mut es = Vec::new();
                walk_expr(&top, &mut es);
                for e in es {
                    if let Ex::Comprehension { var, .. } | Ex::BestBy { var, .. } = &e.k {
                        if let Ex::Var(v) = &var.k {
                            ok.remove(&v.name);
                        }
                    }
                }
            }
        }
        ok
    }
    impl K<'_> {
        fn assign(&self, v: &E, own: &Own) -> i32 {
            match &v.k {
                Ex::Var(r) if r.scope == "user" => 1,
                Ex::Var(r) => {
                    if own.has(r) {
                        0
                    } else {
                        2
                    }
                }
                _ => 2,
            }
        }
        fn in_place(&self, e: &E, own: &Own, made: &std::collections::HashSet<String>) -> i32 {
            match &e.k {
                Ex::Var(r) if own.has(r) && made.contains(&r.name) => 0,
                _ => 2,
            }
        }
        fn target(&self, t: &E, own: &Own, made: &std::collections::HashSet<String>) -> i32 {
            match &t.k {
                Ex::Var(_) => self.assign(t, own),
                Ex::Index { container, .. } => self.in_place(container, own, made),
                Ex::Lookup { table, .. } => self.in_place(table, own, made),
                Ex::Field { obj, .. } => self.in_place(obj, own, made),
                _ => 2,
            }
        }
        fn expr(&mut self, e: &E, own: &Own) -> i32 {
            let mut k = 0;
            let mut es = Vec::new();
            walk_expr(e, &mut es);
            for x in es {
                match &x.k {
                    Ex::Comprehension { var, .. } | Ex::BestBy { var, .. } => k = k.max(self.assign(var, own)),
                    Ex::Call { func, .. } => {
                        let sig = func.borrow().clone();
                        k = k.max(self.func_kind(Some(&sig)));
                    }
                    Ex::Apply { .. } => k = k.max(self.func_kind(None)),
                    Ex::Foreign { .. } => k = 2,
                    Ex::Builtin(n, _) if n == "run" || n == "run_output" || n == "indexed_undo" => k = 2,
                    Ex::Builtin(n, _) if n == "new_visit" => k = k.max(1),
                    _ => {}
                }
            }
            k
        }
        fn body_kind(&mut self, stmts: &[S], own: &Own, made: &std::collections::HashSet<String>) -> i32 {
            let mut level = 0;
            let mut all = Vec::new();
            walk_stmts(stmts, true, &mut all);
            for s in all {
                match &s.k {
                    St::CopyFile(_) | St::WriteFile { .. } | St::DeleteFile(_) | St::Persist(_) | St::Exit | St::Ask { .. } => return 2,
                    St::Assign { target, .. } => level = level.max(self.target(target, own, made)),
                    St::AddTo { target, kind, .. } => {
                        let k = if *kind.borrow() == "list" { self.in_place(target, own, made) } else { self.target(target, own, made) };
                        level = level.max(k);
                    }
                    St::RemoveValue { items, .. } | St::RemoveAt { items, .. } | St::Reverse(items) => {
                        level = level.max(self.in_place(items, own, made))
                    }
                    St::RemoveKey { table, .. } => level = level.max(self.in_place(table, own, made)),
                    St::Sort { items, var, .. } => {
                        let a = var.as_ref().map(|v| self.assign(v, own)).unwrap_or(0);
                        level = level.max(self.in_place(items, own, made)).max(a);
                    }
                    St::ForEach { var, .. } | St::ForRange { var, .. } => level = level.max(self.assign(var, own)),
                    _ => {}
                }
                for top in stmt_exprs(&s) {
                    let k = self.expr(&top, own);
                    level = level.max(k);
                }
                if level == 2 {
                    return 2;
                }
            }
            level
        }
        fn func_kind(&mut self, sig: Option<&Sig>) -> i32 {
            let key = sig.map(|g| g.name.clone()).unwrap_or_default();
            if let Some(k) = self.memo.get(&key) {
                return *k;
            }
            self.memo.insert(key.clone(), 0); // a function that calls itself is judged by the rest of its body
            let mut k = 0;
            match sig {
                None => {
                    for lam in lambdas_in(self.prog) {
                        if let Ex::Lambda { name, body, .. } = &lam.k {
                            let st = Rc::new(Stmt { line: 0, file: String::new(), authored_if: None, k: St::Eval(body.clone()) });
                            let r = self.body_kind(&[st], &Own::Lam(name.clone()), &std::collections::HashSet::new());
                            k = k.max(r);
                        }
                    }
                }
                Some(sig) => {
                    let mut sigs = vec![sig.clone()];
                    if let Some((_, versions, _)) = &sig.dispatch {
                        sigs.extend(versions.iter().map(|(m, _)| m.clone()));
                    }
                    for g in sigs {
                        let own = Own::Func(g.name.clone(), g.params.clone());
                        let body = g.body.borrow().clone();
                        let mut local = std::collections::HashSet::new();
                        let mut all = Vec::new();
                        walk_stmts(&body, true, &mut all);
                        for s in all {
                            for top in stmt_exprs(&s) {
                                let mut es = Vec::new();
                                walk_expr(&top, &mut es);
                                for e in es {
                                    if let Ex::Var(v) = &e.k {
                                        if own.has(v) {
                                            local.insert(v.name.clone());
                                        }
                                    }
                                }
                            }
                        }
                        let made = fresh(&body, &local);
                        let r = self.body_kind(&body, &own, &made);
                        k = k.max(r);
                    }
                }
            }
            self.memo.insert(key, k);
            k
        }
    }
    let set: std::collections::HashSet<String> = temps.iter().cloned().collect();
    let own = Own::Temps(Rc::new(set.clone()));
    let mut kk = K { prog, memo: std::collections::HashMap::new() };
    let mut out = Vec::new();
    for s in prog.iter().filter(|s| !is_job(s)) {
        if let St::Handler { body, .. } = &s.k {
            let b = body.borrow().clone();
            let made = fresh(&b, &set);
            out.push(kk.body_kind(&b, &own, &made));
        }
    }
    out
}

/// Scoped to statement coverage previews. Weak handles reserve addresses without retaining discarded ASTs.
pub(crate) mod return_sites {
    use super::*;
    use std::{collections::HashMap, rc::Weak};
    #[derive(Clone, Copy)]
    pub(crate) enum LoopRole {
        Until,
        While,
    }

    #[derive(Clone, Copy)]
    enum SiteRole {
        Ordinary,
        Double,
        AddCandidate,
        Loop(LoopRole),
        ReadFile,
        FieldSet,
        Halve,
    }

    #[derive(Clone, Copy)]
    struct Site {
        span: AuthoredSpan,
        role: SiteRole,
    }

    type Sites = HashMap<*const Stmt, (Weak<Stmt>, Site)>;
    thread_local! { static ACTIVE: RefCell<Option<Sites>> = const { RefCell::new(None) }; }

    pub fn scoped<T>(f: impl FnOnce() -> T) -> T {
        struct Restore(Option<Sites>);
        impl Drop for Restore {
            fn drop(&mut self) { ACTIVE.set(self.0.take()); }
        }
        let _guard = Restore(ACTIVE.replace(Some(HashMap::new())));
        f()
    }

    fn bind(s: &S, site: Site) {
        ACTIVE.with_borrow_mut(|active| {
            if let Some(table) = active {
                table.insert(Rc::as_ptr(s), (Rc::downgrade(s), site));
            }
        });
    }

    pub fn record(s: &S, span: AuthoredSpan) {
        bind(s, Site { span, role: SiteRole::Ordinary });
    }

    pub fn record_loop(s: &S, span: AuthoredSpan, role: LoopRole) {
        bind(s, Site { span, role: SiteRole::Loop(role) });
    }

    pub fn record_add_candidate(s: &S, span: AuthoredSpan) {
        bind(s, Site { span, role: SiteRole::AddCandidate });
    }

    pub fn is_authored_list_add(s: &S) -> bool {
        matches!(&s.k, St::AddTo { kind, .. } if kind.borrow().as_str() == "list")
            && matches!(site(s).map(|site| site.role), Some(SiteRole::AddCandidate))
    }

    pub fn is_authored_numeric_add(s: &S) -> bool {
        matches!(&s.k, St::AddTo { target, kind, .. }
            if kind.borrow().as_str() == "num" && matches!(&target.k, Ex::Var(_)))
            && matches!(site(s).map(|site| site.role), Some(SiteRole::AddCandidate))
    }

    pub fn record_double(s: &S, span: AuthoredSpan) {
        bind(s, Site { span, role: SiteRole::Double });
    }

    pub fn is_double(s: &S) -> bool {
        matches!(site(s).map(|site| site.role), Some(SiteRole::Double))
    }

    pub fn record_halve(s: &S, span: AuthoredSpan) {
        bind(s, Site { span, role: SiteRole::Halve });
    }

    pub fn is_halve(s: &S) -> bool {
        matches!(site(s).map(|site| site.role), Some(SiteRole::Halve))
    }

    pub fn record_read_file(s: &S, span: AuthoredSpan) {
        bind(s, Site { span, role: SiteRole::ReadFile });
    }

    pub fn record_field_set(s: &S, span: AuthoredSpan) {
        bind(s, Site { span, role: SiteRole::FieldSet });
    }

    pub fn is_field_set(s: &S) -> bool {
        matches!(site(s).map(|site| site.role), Some(SiteRole::FieldSet))
    }

    fn site(s: &S) -> Option<Site> {
        ACTIVE.with_borrow(|active| Some(active.as_ref()?.get(&Rc::as_ptr(s))?.1))
    }

    pub fn propagate(original: &S, cloned: &S) {
        if let Some(site) = site(original) {
            bind(cloned, site);
        }
    }

    pub fn lookup(s: &S) -> Option<AuthoredSpan> {
        Some(site(s)?.span)
    }

    pub fn loop_role(s: &S) -> Option<LoopRole> {
        match site(s)?.role {
            SiteRole::Loop(role) => Some(role),
            _ => None,
        }
    }

    pub fn is_read_file(s: &S) -> bool {
        matches!(site(s).map(|site| site.role), Some(SiteRole::ReadFile))
    }
}
