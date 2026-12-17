//! Core IR -> LLVM IR text, linked with the runtime (and Boehm GC) into a native executable.
//! Mirrors plainc/llvm.py and produces the same text.

use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};
use std::process::Command;

use indexmap::IndexMap;

use crate::core::*;
use crate::pyfmt::basename;
use crate::syntax::{EngError, Res};
use crate::types::{float, ratio_t, text_t, Ty, Types};

mod cancel_effect;
mod wasi_regions;

#[derive(Clone, Copy)]
enum NestedCancel { ParentOnly, Propagate }

impl NestedCancel {
    fn entry(self) -> &'static str {
        match self { Self::ParentOnly => "pl_nested_timer_parent_only", Self::Propagate => "pl_nested_timer_propagate" }
    }
}

const DECLS: &str = include_str!("../../runtime/declarations.llvm"); // shared with plainc

pub const RUNTIME: [(&str, &str); 40] = [
    ("python.c", include_str!("../../runtime/python.c")),
    ("archive_runner.h", include_str!("../../runtime/archive_runner.h")),
    ("crypto.c", include_str!("../../runtime/crypto.c")),
    ("wasm/sjlj.c", include_str!("../../runtime/wasm/sjlj.c")),
    ("wasm/gc.h", include_str!("../../runtime/wasm/gc.h")),
    ("wasm/pthread.h", include_str!("../../runtime/wasm/pthread.h")),
    ("wasm/setjmp.h", include_str!("../../runtime/wasm/setjmp.h")),
    ("web.c", include_str!("../../runtime/web.c")),
    ("trace_runtime.h", include_str!("../../runtime/trace_runtime.h")),
    ("rest_api.h", include_str!("../../runtime/rest_api.h")),
    ("owned_records.h", include_str!("../../runtime/owned_records.h")),
    ("typed_request.h", include_str!("../../runtime/typed_request.h")),
    ("db_page.h", include_str!("../../runtime/db_page.h")),
    ("websocket_room.h", include_str!("../../runtime/websocket_room.h")),
    ("db.c", include_str!("../../runtime/db.c")),
    ("workspace_cache.h", include_str!("../../runtime/workspace_cache.h")),
    ("postgres.h", include_str!("../../runtime/postgres.h")),
    ("postgres_shared.h", include_str!("../../runtime/postgres_shared.h")),
    ("db_migrations.h", include_str!("../../runtime/db_migrations.h")),
    ("db_renames.h", include_str!("../../runtime/db_renames.h")),
    ("core.c", include_str!("../../runtime/core.c")),
    ("debug.c", include_str!("../../runtime/debug.c")),
    ("text.c", include_str!("../../runtime/text.c")),
    ("unicode16.h", include_str!("../../runtime/unicode16.h")),
    ("unicode16_data.h", include_str!("../../runtime/unicode16_data.h")),
    ("pattern.c", include_str!("../../runtime/pattern.c")),
    ("time.c", include_str!("../../runtime/time.c")),
    ("jsonpath.c", include_str!("../../runtime/jsonpath.c")),
    ("list.c", include_str!("../../runtime/list.c")),
    ("socket_loopback.h", include_str!("../../runtime/socket_loopback.h")),
    ("map.c", include_str!("../../runtime/map.c")),
    ("files.c", include_str!("../../runtime/files.c")),
    ("json.c", include_str!("../../runtime/json.c")),
    ("net.c", include_str!("../../runtime/net.c")),
    ("s3_upload.h", include_str!("../../runtime/s3_upload.h")),
    ("telegram.c", include_str!("../../runtime/telegram.c")),
    ("json.h", include_str!("../../runtime/json.h")),
    ("plain_rt.h", include_str!("../../runtime/plain_rt.h")),
    ("plain_packet.h", include_str!("../../runtime/plain_packet.h")),
    ("libs.h", include_str!("../../runtime/libs.h")),
];
const CORE_SOURCES: [&str; 10] = ["core.c", "text.c", "list.c", "map.c", "files.c", "json.c", "crypto.c", "pattern.c", "time.c", "jsonpath.c"];

fn llt(t: &Ty) -> &'static str {
    let n = t.name();
    if n.starts_with("Kind:") {
        return "ptr";
    }
    if n.starts_with("Money:") {
        return "i64";
    }
    if n.starts_with("Exact:") {
        return "{i64, i64}";
    }
    match n {
        "Int" => "i64",
        "Float" => "double",
        "Bool" => "i1",
        "Nothing" => "void",
        _ => "ptr",
    }
}

/// Whole numbers and money both live in an i64.
fn int_like(t: &Ty) -> bool {
    t.name() == "Int" || t.name().starts_with("Money:")
}

fn san(name: &str) -> String {
    name.chars().map(|c| if c.is_alphanumeric() || c == '.' || c == '_' { c } else { '_' }).collect()
}

fn fconst(x: f64) -> String {
    format!("0x{:016X}", x.to_bits())
}

struct Fn {
    header: String,
    lines: Vec<String>,
    allocas: Vec<String>,
    tmp: usize,
    terminated: bool,
    loops: Vec<(String, String, usize)>, // (continue label, break label, "try" depth at the loop)
    tries: usize,                        // how many "try" blocks the code being emitted is inside
    volatile: bool,                      // the function has "try": keep variables in memory across longjmp
}

impl Fn {
    fn new(header: String) -> Fn {
        Fn { header, lines: vec![], allocas: vec![], tmp: 0, terminated: false, loops: vec![], tries: 0, volatile: false }
    }
    fn text(&self) -> String {
        let mut v = vec![format!("{} {{", self.header), "entry:".to_string()];
        v.extend(self.allocas.iter().cloned());
        v.extend(self.lines.iter().cloned());
        v.push("}".into());
        v.join("\n")
    }
}

// Private counterpart to plainc/llvm.py::_probe_get. No CLI or build flag.
fn http_literal_job<'a>(work: &'a E, types: &Types) -> Option<(&'a str, String, u32)> {
    let Ex::Lambda { body, captures, .. } = &work.k else { return None; };
    if !captures.is_empty() { return None; }
    let Ex::Call { func, args } = &body.k else { return None; };
    let [arg] = args.as_slice() else { return None; };
    let Ex::Text(url) = &arg.k else { return None; };

    let (port, path) = url.strip_prefix("http://127.0.0.1:")?.split_once('/')?;
    if port.is_empty() || port.len() > 5 || port.starts_with('0')
        || !port.bytes().all(|b| b.is_ascii_digit()) || port.parse::<u16>().is_err()
        || !path.bytes().all(|b| b.is_ascii_alphanumeric() || b"/_-".contains(&b))
    {
        return None;
    }

    let sig = func.borrow();
    let [parameter] = sig.params.as_slice() else { return None; };
    if sig.dispatch.is_some() || !sig.member_of.borrow().is_empty() || sig.part
        || sig.uses_bot.get() || !matches!(types.ret_type(&sig), Ty::C(t) if t.name == "Text" && t.args.is_empty())
    {
        return None;
    }
    let statements = sig.body.borrow();
    let [assignment, returned] = statements.as_slice() else { return None; };
    let St::Assign { target, expr } = &assignment.k else { return None; };
    let St::Return(Some(value)) = &returned.k else { return None; };
    let (Ex::Var(target), Ex::Var(value)) = (&target.k, &value.k) else { return None; };
    let same_local = |v: &VarRef, name: &str| v.scope == "local" && v.func == sig.name && v.name == name;
    if !same_local(target, &target.name) || !same_local(value, &target.name) { return None; }
    let Ex::Builtin(builtin, operands) = &expr.k else { return None; };
    if builtin != "fetch" { return None; }
    let [operand] = operands.as_slice() else { return None; };
    let Ex::Var(var) = &operand.k else { return None; };
    same_local(var, parameter).then(|| (url.as_str(), basename(&assignment.file).to_string(), assignment.line))
}

#[derive(Debug, Eq, PartialEq, Clone)]
struct UnitAbi(&'static str, Vec<&'static str>);

#[derive(Debug, Eq, PartialEq, Clone)]
enum RuntimeOwner {
    Tls(&'static str),
    Function(UnitAbi),
}

#[derive(Default, Debug, Eq, PartialEq)]
struct Ownership {
    imports: IndexMap<String, UnitAbi>,
    strings: IndexMap<String, String>,
    runtime: IndexMap<&'static str, RuntimeOwner>,
}

struct Gen<'a> {
    ownership: Option<Ownership>,
    partition_names: Option<HashMap<String, String>>,
    deadline_ms: Option<i64>,
    deadline_shape: Option<(E, i64, i64)>,
    prog: Vec<S>,
    types: &'a Types,
    file: String,
    sql_site: (String, u32),
    strings: IndexMap<String, String>,
    lbl: usize,
    f: Fn,
    users: HashMap<String, usize>,
    globals: Vec<(String, String, Ty)>,
    locals_by_owner: HashMap<String, IndexMap<String, Ty>>,
    main_locals: HashSet<String>,
    builders: HashSet<(String, String)>,
    extra: Vec<String>,
    cdecls: IndexMap<String, String>, // C functions the program calls: symbol -> declaration
    links: Vec<String>,               // their libraries
    one_file: bool,
    sig: Option<Sig>,
    kinds: Vec<i32>,                  // what each rule of a site may change (core::rule_kinds)
    temps: Vec<(String, String, Ty)>, // each request's own names: locals of the rules
    temp_names: HashSet<String>,
    profile_line: Option<u32>,
    debug: Option<Vec<(String, String)>>,
    parallel_debug: bool,
    imported_readings: HashMap<(String, u32), String>,
    cpu: bool,
    cpu_physical_probe: bool,
    scalar_resume_probe: bool,
    nested_cancel: Option<NestedCancel>,
    nested_cancel_name: Option<String>,
    timer_enabled: bool,
    http_probe: bool,
    timers: IndexMap<String, i64>,
    coverage: Option<(String, Vec<TracePoint>)>,
    coverage_preview: Option<CoveragePreview>,
    private_fixture: bool,
    wasi_regions: bool,
}

impl<'a> Gen<'a> {
    fn new(prog: &[S], types: &'a Types, file: &str) -> Gen<'a> {
        let all = walk(prog);
        let users = types.variables("user").into_iter().enumerate().map(|(k, (name, _, _))| (name, k)).collect();
        let mut globals = types.variables("global");
        // Slot and debugger order follows type-checker insertion order within each owner.
        let mut locals_by_owner: HashMap<String, IndexMap<String, Ty>> = HashMap::new();
        for (name, owner, ty) in types.variables("local") {
            locals_by_owner.entry(owner).or_default().insert(name, ty);
        }
        let web = is_web(prog);
        let temp_list = if web { rule_temporaries(prog) } else { vec![] };
        let kinds = if web { rule_kinds(prog, &temp_list) } else { vec![] };
        let temp_names: HashSet<String> = temp_list.into_iter().collect();
        let temps: Vec<(String, String, Ty)> = globals.iter().filter(|g| temp_names.contains(&g.0)).cloned().collect();
        globals.retain(|g| !temp_names.contains(&g.0));
        let mut builders = HashSet::new();
        for s in &all {
            if let St::AddTo { target, kind, .. } = &s.k {
                if kind.borrow().as_str() == "text" {
                    if let Some(v) = target.var() {
                        builders.insert((v.scope.clone(), v.name.clone()));
                    }
                }
            }
        }
        let files: HashSet<String> = all.iter().map(|s| basename(if s.file.is_empty() { file } else { &s.file })).collect();
        let mut g = Gen {
            ownership: None,
            partition_names: None,
            prog: prog.to_vec(),
            types,
            file: file.to_string(),
            sql_site: (String::new(), 0),
            strings: IndexMap::new(),
            lbl: 0,
            f: Fn::new(String::new()),
            users,
            globals,
            locals_by_owner,
            main_locals: HashSet::new(),
            builders,
            extra: vec![],
            cdecls: IndexMap::new(),
            links: vec![],
            one_file: files.len() <= 1, // then the file name is set once, at start-up
            sig: None,
            kinds,
            temps,
            temp_names,
            profile_line: None,
            debug: None,
            parallel_debug: false,
            imported_readings: HashMap::new(),
            cpu: false,
            cpu_physical_probe: false,
            scalar_resume_probe: false,
            deadline_ms: None,
            deadline_shape: None,
            nested_cancel: None,
            nested_cancel_name: None,
            timer_enabled: cfg!(target_os = "linux") && !web && !is_bot(prog)
                && std::env::var("PLAIN_EXPERIMENTAL_TIMER").as_deref() == Ok("1"),
            timers: IndexMap::new(),
            http_probe: std::env::var("PLAIN_EXPERIMENTAL_HTTP").as_deref() == Ok("1"),
            coverage: None,
            coverage_preview: None,
            private_fixture: false,
            wasi_regions: false,
        };
        g.main_locals = g.private_globals();
        g
    }

    /// Top-level variables that no function and no bot rule touches: they become locals of main,
    /// so LLVM can keep them in registers.
    fn private_globals(&self) -> HashSet<String> {
        if self.prog.iter().any(|s| matches!(s.k, St::Handler { .. } | St::Persist(_))) {
            return HashSet::new();
        }
        let mut used = HashSet::new();
        for s in &self.prog {
            if let St::FuncDef(sig) = &s.k {
                var_names(&sig.body.borrow(), &mut used);
            }
        }
        self.globals.iter().map(|g| g.0.clone()).filter(|n| !used.contains(n)).collect()
    }

    fn debug_setup(&mut self) {
        let Some(lines) = self.debug.clone() else { return };
        let mut readings = Vec::new();
        for (source, reading) in lines {
            let source = self.string(&source);
            let reading = self.string(&reading);
            readings.push(format!("{{ptr, ptr}} {{ptr {source}, ptr {reading}}}"));
        }
        let mut names = Vec::new();
        for (name, _, ty) in self.globals.clone() {
            let slot = format!("@g.{}", san(&name));
            let desc = self.desc(&ty);
            let name = self.string(&name);
            names.push(format!("{{ptr, ptr, ptr}} {{ptr {name}, ptr {desc}, ptr {slot}}}"));
        }
        self.extra.push(format!("@pl.debug.lines = private constant [{} x {{ptr, ptr}}] [{}]",
                                readings.len(), readings.join(", ")));
        self.extra.push(format!("@pl.debug.globals = private constant [{} x {{ptr, ptr, ptr}}] [{}]",
                                names.len(), names.join(", ")));
        self.call("void", "pl_debug_begin", &format!("ptr @pl.debug.lines, i32 {}, ptr @pl.debug.globals, i32 {}",
                                                    readings.len(), names.len()));
    }

    fn debug_frame(&mut self, sig: &Sig, locals: &IndexMap<String, Ty>) {
        if self.debug.is_none() { return; }
        let row = "{ptr, ptr, ptr}";
        let ty = format!("[{} x {row}]", locals.len());
        self.alloca("%debug.locals", &ty);
        for (i, (name, t)) in locals.iter().enumerate() {
            let address = format!("%l.{}", san(name));
            let label = self.string(name);
            let desc = self.desc(t);
            for (j, ptr) in [label, desc, address].iter().enumerate() {
                let field = self.t();
                self.emit(format!("{field} = getelementptr {ty}, ptr %debug.locals, i32 0, i32 {i}, i32 {j}"));
                self.emit(format!("store ptr {ptr}, ptr {field}"));
            }
        }
        let function = self.string(&sig.display);
        self.call("void", "pl_debug_enter", &format!("ptr {function}, ptr %debug.locals, i32 {}", locals.len()));
    }

    fn debug_leave(&mut self) {
        if self.debug.is_some() {
            self.call("void", "pl_debug_leave", "");
        }
    }

    // ── emitting ──

    fn t(&mut self) -> String {
        self.f.tmp += 1;
        format!("%t{}", self.f.tmp)
    }

    fn label(&mut self, hint: &str) -> String {
        self.lbl += 1;
        format!("{}.{}", hint, self.lbl)
    }

    fn emit(&mut self, s: impl Into<String>) {
        let mut s = s.into();
        if self.f.terminated {
            let l = self.label("dead");
            self.start(&l);
        }
        if self.f.volatile {
            if s.contains(" = load ") {
                s = s.replacen(" = load ", " = load volatile ", 1);
            } else if let Some(rest) = s.strip_prefix("store ") {
                s = format!("store volatile {}", rest);
            }
        }
        self.f.lines.push(format!("  {}", s));
    }

    fn start(&mut self, label: &str) {
        if !self.f.terminated {
            self.f.lines.push(format!("  br label %{}", label));
        }
        self.f.lines.push(format!("{}:", label));
        self.f.terminated = false;
    }

    fn term(&mut self, s: impl Into<String>) {
        self.emit(s);
        self.f.terminated = true;
    }

    fn alloca(&mut self, name: &str, ty: &str) {
        self.f.allocas.push(format!("  {} = alloca {}", name, ty));
    }

    // ── helpers ──

    fn ty(&self, e: &Expr) -> Ty {
        self.types.of(e)
    }

    fn string(&mut self, s: &str) -> String {
        let symbol = if let Some(g) = self.strings.get(s) {
            g.clone()
        } else {
            let g = format!("@.s{}", self.strings.len());
            self.strings.insert(s.to_string(), g.clone());
            g
        };
        if let Some(record) = self.ownership.as_mut() {
            record.strings.insert(symbol.clone(), s.to_string());
        }
        symbol
    }

    fn call(&mut self, ret: &str, func: &str, args: &str) -> String {
        if let Some(record) = self.ownership.as_mut() {
            let declared = match func {
                "pl_out_int" => Some(("pl_out_int", vec!["i64"])),
                "pl_out_text" => Some(("pl_out_text", vec!["ptr"])),
                "pl_out_print" => Some(("pl_out_print", vec![])),
                _ => None,
            };
            if let Some((sym, args)) = declared {
                record.runtime.insert(sym, RuntimeOwner::Function(UnitAbi("void", args)));
            }
        }
        if ret == "{i64, i64}" {
            // a pair comes back through memory the function is given (as on every platform)
            let slot = self.t();
            self.alloca(&slot, ret);
            self.emit(format!("call void @{}_to(ptr {}{}{})", func, slot, if args.is_empty() { "" } else { ", " }, args));
            let r = self.t();
            self.emit(format!("{} = load {}, ptr {}", r, ret, slot));
            return r;
        }
        if ret == "void" {
            self.emit(format!("call void @{}({})", func, args));
            return String::new();
        }
        let r = self.t();
        self.emit(format!("{} = call {} @{}({})", r, ret, func, args));
        r
    }

    fn truthy(&mut self, func: &str, args: &str) -> String {
        let r = self.call("i32", func, args);
        let b = self.t();
        self.emit(format!("{} = icmp ne i32 {}, 0", b, r));
        b
    }

    fn conv(&mut self, v: String, src: &Ty, dst: &Ty) -> String {
        if dst.name() == "Maybe" && src.name() != "Maybe" {
            // a value goes where it may also be nothing
            let inner = dst.arg(0).clone();
            let v = self.conv(v, src, &inner);
            if llt(&inner) == "ptr" {
                return v;
            }
            let slot = self.to_slot(v, &inner);
            return self.call("ptr", "pl_box", &format!("i64 {}", slot));
        }
        if src.name() == "Int" && dst.name() == "Float" {
            let r = self.t();
            self.emit(format!("{} = sitofp i64 {} to double", r, v));
            return r;
        }
        if src.name() == "Int" && dst.name() == "Ratio" {
            return self.call("ptr", "pl_ratio_from_int", &format!("i64 {}", v));
        }
        v
    }

    fn to_slot(&mut self, v: String, t: &Ty) -> String {
        if int_like(t) {
            return v;
        }
        let r = self.t();
        match t.name() {
            "Float" => self.emit(format!("{} = bitcast double {} to i64", r, v)),
            "Bool" => self.emit(format!("{} = zext i1 {} to i64", r, v)),
            _ => self.emit(format!("{} = ptrtoint ptr {} to i64", r, v)),
        }
        r
    }

    fn from_slot(&mut self, v: String, t: &Ty) -> String {
        if int_like(t) {
            return v;
        }
        let r = self.t();
        match t.name() {
            "Float" => self.emit(format!("{} = bitcast i64 {} to double", r, v)),
            "Bool" => self.emit(format!("{} = trunc i64 {} to i1", r, v)),
            _ => self.emit(format!("{} = inttoptr i64 {} to ptr", r, v)),
        }
        r
    }

    fn zero(&mut self, t: &Ty) -> String {
        match t.name() {
            "Int" => "0".into(),
            "Float" => fconst(0.0),
            "Bool" => "false".into(),
            "Text" => self.string(""),
            n if n.starts_with("Kind:") => "null".into(),
            n if n.starts_with("Money:") => "0".into(),
            "Function" | "Job" | "Maybe" | "ByteBuffer" => "null".into(),
            "Ratio" => self.call("ptr", "pl_ratio_from_int", "i64 0"),
            "List" => {
                let d = self.desc(t.arg(0));
                self.call("ptr", "pl_list_of", &format!("ptr {}", d))
            }
            _ => {
                let text_keys = t.arg(0).name() == "Text";
                self.call("ptr", "pl_map_new", &format!("i32 {}", if text_keys { 1 } else { 0 }))
            }
        }
    }

    fn desc(&mut self, t: &Ty) -> String {
        let d = self.types.desc(t);
        self.string(&d)
    }

    fn addr(&mut self, v: &VarRef) -> String {
        match v.scope.as_str() {
            "global" if self.debug.is_none() && self.temp_names.contains(&v.name) => format!("%r.{}", san(&v.name)),
            "global" => {
                if self.main_locals.contains(&v.name) {
                    format!("%m.{}", san(&v.name))
                } else {
                    format!("@g.{}", san(&v.name))
                }
            }
            "local" => format!("%l.{}", san(&v.name)),
            _ => {
                let k = self.users[&v.name];
                self.call("ptr", "pl_user_slot", &format!("i32 {}", k))
            }
        }
    }

    // ── expressions ──

    /// share=false: the value is only looked at right away (printed, compared, measured), so a text
    /// that is being built in place may stay unshared.
    fn expr(&mut self, e: &E) -> Res<String> {
        self.expr_s(e, true)
    }

    fn expr_s(&mut self, e: &E, share: bool) -> Res<String> {
        let t = self.ty(e);
        Ok(match &e.k {
            Ex::Num(n) => n.to_string(),
            Ex::Dec(x) => fconst(*x),
            Ex::Text(s) => self.string(s),
            Ex::BoolLit(b) => b.to_string(),
            Ex::Truth => "true".into(),
            Ex::Var(v) => {
                let a = self.addr(v);
                let r = self.t();
                self.emit(format!("{} = load {}, ptr {}", r, llt(&t), a));
                if share && self.builders.contains(&(v.scope.clone(), v.name.clone())) {
                    self.call("void", "pl_text_share", &format!("ptr {}", r));
                }
                r
            }
            Ex::Msg => self.call("ptr", "pl_msg_text", ""),
            Ex::Name => self.call("ptr", "pl_msg_name", ""),
            Ex::MsgNum => self.call("i64", "pl_msg_number", ""),
            Ex::IsNum => self.truthy("pl_msg_is_number", ""),
            Ex::Random(lo, hi) => {
                let (lo, hi) = (self.expr(lo)?, self.expr(hi)?);
                self.call("i64", "pl_random", &format!("i64 {}, i64 {}", lo, hi))
            }
            Ex::OneOf(items) => {
                let mut vals = Vec::new();
                for x in items {
                    let v = self.expr(x)?;
                    let xt = self.ty(x);
                    vals.push(self.conv(v, &xt, &t));
                }
                let idx = self.call("i64", "pl_random", &format!("i64 0, i64 {}", vals.len() - 1));
                let mut acc = vals[vals.len() - 1].clone();
                for k in (0..vals.len() - 1).rev() {
                    let (c, r) = (self.t(), self.t());
                    self.emit(format!("{} = icmp eq i64 {}, {}", c, idx, k));
                    self.emit(format!("{} = select i1 {}, {} {}, {} {}", r, c, llt(&t), vals[k], llt(&t), acc));
                    acc = r;
                }
                acc
            }
            Ex::RandomItem(items) => {
                let l = self.expr(items)?;
                let s = self.call("i64", "pl_list_random", &format!("ptr {}", l));
                self.from_slot(s, &t)
            }
            Ex::Concat(parts) => {
                let mut vals = Vec::new();
                for x in parts {
                    let xt = self.ty(x);
                    vals.push((xt, self.expr_s(x, false)?));
                }
                self.call("void", "pl_cat_begin", "");
                for (pt, v) in vals {
                    self.out_value("cat", v, &pt);
                }
                self.call("ptr", "pl_cat_end", "")
            }
            Ex::ListLit(items) => {
                let el = t.arg(0).clone();
                let d = self.desc(&el);
                let lst = self.call("ptr", "pl_list_of", &format!("ptr {}", d));
                for x in items {
                    let v = self.expr(x)?;
                    let xt = self.ty(x);
                    let v = self.conv(v, &xt, &el);
                    let v = self.to_slot(v, &el);
                    self.call("void", "pl_list_add", &format!("ptr {}, i64 {}", lst, v));
                }
                lst
            }
            Ex::EmptyMap => self.zero(&t),
            Ex::Bin(..) => self.arith(e, &t)?,
            Ex::Cmp { .. } => self.compare(e)?,
            Ex::Logic(..) => self.logic(e)?,
            Ex::Index { container, index, kind } => {
                let c = self.expr(container)?;
                let i = match index {
                    Some(i) => self.expr(i)?,
                    None => "-1".into(),
                };
                if kind.borrow().as_str() == "text" {
                    return Ok(self.call("ptr", "pl_text_char", &format!("ptr {}, i64 {}", c, i)));
                }
                if index.is_none() {
                    let s = self.call("i64", "pl_list_get", &format!("ptr {}, i64 {}", c, i));
                    return Ok(self.from_slot(s, &t));
                }
                let r = self.t();
                let p = self.item_ptr(&c, &i);
                self.emit(format!("{} = load i64, ptr {}", r, p));
                self.from_slot(r, &t)
            }
            Ex::Slice(c, a, b) => {
                let (c, a, b) = (self.expr(c)?, self.expr(a)?, self.expr(b)?);
                let func = if t.name() == "Text" { "pl_text_slice" } else { "pl_list_slice" };
                self.call("ptr", func, &format!("ptr {}, i64 {}, i64 {}", c, a, b))
            }
            Ex::Lookup { or_zero, .. } => {
                let s = self.lookup_slot(e, *or_zero)?;
                self.from_slot(s, &t)
            }
            Ex::Call { .. } => self.call_fn(e)?,
            Ex::Builtin(..) => self.builtin(e, &t)?,
            Ex::Nothing => "null".into(),
            Ex::ErrorText => self.call("ptr", "pl_error_text", ""),
            Ex::IsKind(x, kind) => {
                let o = self.expr(x)?;
                self.truthy("pl_is_kind", &format!("ptr {}, i32 {}", o, kind.id.get()))
            }
            Ex::FromJson(x, Spec::Kind(kind), cast) if cast.get() => {
                let o = self.expr(x)?;
                let what = self.string(&en(x));
                self.call("ptr", "pl_as_kind", &format!("ptr {}, i32 {}, ptr {}", o, kind.id.get(), what))
            }
            Ex::FromJson(x, _, _) => {
                let v = self.expr(x)?;
                let d = self.desc(&t);
                let s = self.call("i64", "pl_from_json", &format!("ptr {}, ptr {}", v, d));
                self.from_slot(s, &t)
            }
            Ex::Comprehension { var, items, expr, cond } => {
                let it = self.expr(items)?;
                let el = self.ty(items).arg(0).clone();
                let out_t = t.arg(0).clone();
                let d = self.desc(&out_t);
                let out = self.call("ptr", "pl_list_of", &format!("ptr {}", d));
                let (var, expr, cond) = (var.clone(), expr.clone(), cond.clone());
                let out2 = out.clone();
                self.each_item(&it, &el, &var.clone(), &mut |g: &mut Gen, nxt: &str| -> Res<()> {
                    if let Some(c) = &cond {
                        let cv = g.expr(c)?;
                        let take = g.label("each.take");
                        g.term(format!("br i1 {}, label %{}, label %{}", cv, take, nxt));
                        g.start(&take);
                    }
                    let v = match &expr {
                        Some(x) => {
                            let v = g.expr(x)?;
                            let xt = g.ty(x);
                            g.conv(v, &xt, &out_t)
                        }
                        None => g.expr(&var)?,
                    };
                    let v = g.to_slot(v, &out_t);
                    g.call("void", "pl_list_add", &format!("ptr {}, i64 {}", out2, v));
                    Ok(())
                })?;
                out
            }
            Ex::BestBy { var, items, key, largest } => {
                let it = self.expr(items)?;
                let (keys, kt) = self.keys_of(&it, &t, var, key)?;
                let d = self.desc(&kt);
                let best = self.call("i64", "pl_list_best", &format!("ptr {}, ptr {}, ptr {}, i32 {}", it, keys, d, *largest as i32));
                self.from_slot(best, &t)
            }
            Ex::Field { obj, field, kind, .. } => {
                let o = self.expr(obj)?;
                let k = kind.borrow().clone().unwrap();
                let fi = k.fields.iter().position(|f| f == field).unwrap();
                let s = self.call("i64", "pl_obj_get", &format!("ptr {}, i32 {}, i32 {}", o, k.id.get(), fi));
                self.from_slot(s, &t)
            }
            Ex::Lambda { name, captures, .. } => {
                let env = self.call("ptr", "pl_alloc", &format!("i64 {}", 8 * (captures.len() + 1)));
                self.emit(format!("store ptr @plain.{}, ptr {}", san(name), env));
                for (k, (_, outer)) in captures.iter().enumerate() {
                    let v = self.expr(outer)?;
                    let ot = self.ty(outer);
                    let v = self.to_slot(v, &ot);
                    let p = self.t();
                    self.emit(format!("{} = getelementptr inbounds i64, ptr {}, i64 {}", p, env, k + 1));
                    self.emit(format!("store i64 {}, ptr {}", v, p));
                }
                env
            }
            Ex::Apply { .. } => self.apply(e)?,
            Ex::Background(work) => {
                let (name, captures) = match &work.k {
                    Ex::Lambda { name, captures, .. } => (name.clone(), captures.clone()),
                    _ => unreachable!(),
                };
                if let Some((admitted,first,second)) = &self.deadline_shape {
                    if std::rc::Rc::ptr_eq(admitted, work) {
                        let (first, second) = (*first,*second);
                        let ms = self.deadline_ms.expect("deadline preview");
                        let value = self.expr(&captures[0].1)?;
                        self.cdecls.insert("pl_job_start_budget".into(),
                            "declare ptr @pl_job_start_budget(i64, i64, i64, i64)".into());
                        return Ok(self.call("ptr","pl_job_start_budget",
                            &format!("i64 {value}, i64 {first}, i64 {second}, i64 {ms}")));
                    }
                }
                let env = self.call("ptr", "pl_alloc", &format!("i64 {}", 8 * (captures.len() + 1)));
                self.emit(format!("store ptr @plain.{}, ptr {}", san(&name), env));
                for (k, (_, outer)) in captures.iter().enumerate() {
                    let ot = self.ty(outer);
                    let v = self.expr(outer)?;
                    let mut v = self.to_slot(v, &ot);
                    if ["List", "Map", "Text", "Maybe"].contains(&ot.name()) || ot.name().starts_with("Kind:") {
                        let d = self.desc(&ot);
                        v = self.call("i64", "pl_deep_copy", &format!("i64 {}, ptr {}", v, d)); // the program goes on
                    }
                    let p = self.t();
                    self.emit(format!("{} = getelementptr inbounds i64, ptr {}, i64 {}", p, env, k + 1));
                    self.emit(format!("store i64 {}, ptr {}", v, p));
                }
                if self.nested_cancel_name.as_ref() == Some(&name) {
                    let entry = self.nested_cancel.expect("nested cancellation policy selected").entry();
                    self.cdecls.insert(entry.into(), format!("declare ptr @{entry}(ptr, ptr)"));
                    return Ok(self.call("ptr", entry, &format!("ptr @plain.{}.job, ptr {}", san(&name), env)));
                }
                if let Some(ms) = self.timers.get(&name) {
                    return Ok(self.call("ptr", "pl_job_start_timer", &format!(
                        "ptr @plain.{}.job, ptr {}, ptr @plain.{}.timer_capture, i64 {}",
                        san(&name), env, san(&name), ms)));
                }
                if self.http_probe && !self.parallel_debug && self.deadline_ms.is_none() && self.nested_cancel.is_none() && cfg!(target_os = "linux") && self.debug.is_none()
                    && !self.cpu && self.profile_line.is_none() && self.coverage.is_none()
                    && self.coverage_preview.is_none() && !is_web(&self.prog) && !is_bot(&self.prog)
                {
                    if let Some((url, site, line)) = http_literal_job(work, self.types) {
                        let url = self.string(url);
                        let site = self.string(&site);
                        self.cdecls.insert("pl_job_start_http_probe".into(),
                            "declare ptr @pl_job_start_http_probe(ptr, ptr, ptr, ptr, i32)".into());
                        return Ok(self.call("ptr", "pl_job_start_http_probe", &format!(
                            "ptr @plain.{}.job, ptr {}, ptr {}, ptr {}, i32 {}", san(&name), env, url, site, line)));
                    }
                }
                self.call("ptr", "pl_job_start", &format!("ptr @plain.{}.job, ptr {}", san(&name), env))
            }
            Ex::Await(job) => {
                let j = self.expr(job)?;
                let what = self.string(&en(job));
                let slot = self.call("i64", "pl_job_wait", &format!("ptr {}, ptr {}", j, what));
                let t = self.ty(e);
                self.from_slot(slot, &t)
            }
            Ex::Foreign { name, .. } => {
                let env = self.call("ptr", "pl_alloc", "i64 8");
                self.emit(format!("store ptr @plain.{}, ptr {}", san(name), env));
                env
            }
            Ex::ToMoney { expr, digits, source, cents, .. } => {
                let src = source.borrow().clone();
                if src == "written" {
                    cents.get().to_string()
                } else {
                    let v = self.expr(expr)?;
                    let scale = 10i64.pow(*digits);
                    if src == "int" {
                        let r = self.t();
                        self.emit(format!("{} = mul i64 {}, {}", r, v, scale));
                        r
                    } else {
                        let pair = self.call("{i64, i64}", "pl_float_ratio", &format!("double {}", v));
                        let (n, d) = self.parts(&pair);
                        self.call("{i64, i64}", "pl_exact_mul", &format!("i64 {}, i64 {}, i64 {}, i64 1", n, d, scale))
                    }
                }
            }
            Ex::Parallel { items, value, keep } => {
                let it = self.expr(items)?;
                let mut args = vec![format!("ptr {}", it)];
                for lam in [value, keep] {
                    match lam {
                        None => {
                            args.push("ptr null".into());
                            args.push("ptr null".into());
                        }
                        Some(l) => {
                            let v = self.expr(l)?;
                            args.push(format!("ptr {}", v));
                            if let Ex::Lambda { name, .. } = &l.k {
                                args.push(format!("ptr @plain.{}.slot", san(name)));
                            }
                        }
                    }
                }
                let d = self.desc(t.arg(0));
                self.call("ptr", "pl_par_map", &format!("{}, ptr {}", args.join(", "), d))
            }
            Ex::New(kind, inits) => {
                let o = self.call("ptr", "pl_obj_new", &format!("i32 {}", kind.id.get()));
                let fields: HashMap<String, Ty> = self.types.kind_fields(kind).into_iter().collect();
                for (key, x) in inits {
                    let v = self.expr(x)?;
                    let xt = self.ty(x);
                    let v = self.conv(v, &xt, &fields[key]);
                    let fi = kind.fields.iter().position(|f| f == key).unwrap();
                    let s = self.to_slot(v, &fields[key]);
                    self.call("void", "pl_obj_set", &format!("ptr {}, i32 {}, i32 {}, i64 {}", o, kind.id.get(), fi, s));
                }
                o
            }
        })
    }

    fn lookup_slot(&mut self, e: &E, create: bool) -> Res<String> {
        let (table, key) = match &e.k {
            Ex::Lookup { table, key, .. } => (table, key),
            _ => unreachable!(),
        };
        let m = self.expr(table)?;
        let kv = self.expr(key)?;
        let kt = self.ty(key);
        let k = self.to_slot(kv, &kt);
        if create {
            let et = self.ty(e);
            let d = self.desc(&et);
            return Ok(self.call("i64", "pl_map_get_or_new", &format!("ptr {}, i64 {}, ptr {}", m, k, d)));
        }
        let name = self.string(&en(table));
        Ok(self.call("i64", "pl_map_get", &format!("ptr {}, i64 {}, ptr {}", m, k, name)))
    }

    fn parts(&mut self, pair: &str) -> (String, String) {
        let (n, d) = (self.t(), self.t());
        self.emit(format!("{} = extractvalue {{i64, i64}} {}, 0", n, pair));
        self.emit(format!("{} = extractvalue {{i64, i64}} {}, 1", d, pair));
        (n, d)
    }

    /// Numerator and denominator of a value taking part in exact money arithmetic.
    fn exact_parts(&mut self, x: &E) -> Res<(String, String)> {
        let t = self.ty(x);
        if let Ex::Dec(v) = &x.k {
            let (m, scale) = crate::types::decimal_parts(*v);
            let (mut n, mut d) = if scale >= 0 { (m, 10i128.pow(scale as u32)) } else { (m * 10i128.pow((-scale) as u32), 1) };
            let (mut a, mut b) = (n.abs(), d);
            while b != 0 {
                let r = a % b;
                a = b;
                b = r;
            }
            if a > 1 {
                n /= a;
                d /= a;
            }
            return Ok((n.to_string(), d.to_string()));
        }
        let v = self.expr(x)?;
        if int_like(&t) {
            return Ok((v, "1".into()));
        }
        if t.name() == "Float" {
            let pair = self.call("{i64, i64}", "pl_float_ratio", &format!("double {}", v));
            return Ok(self.parts(&pair));
        }
        Ok(self.parts(&v))
    }

    fn money_arith(&mut self, e: &E, kind: &str) -> Res<String> {
        let (op, l, r) = match &e.k {
            Ex::Bin(op, l, r) => (op.as_str(), l, r),
            _ => unreachable!(),
        };
        if kind == "rational" {
            let (lt, rt) = (self.ty(l), self.ty(r));
            let a = self.expr(l)?;
            let a = self.conv(a, &lt, &ratio_t());
            if op == "^" {
                let n = self.expr(r)?;
                return Ok(self.call("ptr", "pl_ratio_pow", &format!("ptr {}, i64 {}", a, n)));
            }
            let b = self.expr(r)?;
            let b = self.conv(b, &rt, &ratio_t());
            let code = "+-*/".find(op).unwrap();
            return Ok(self.call("ptr", "pl_ratio_op", &format!("ptr {}, ptr {}, i32 {}", a, b, code)));
        }
        if kind == "money" {
            let (a, b) = (self.expr(l)?, self.expr(r)?);
            let res = self.t();
            let ins = match op {
                "+" => "add",
                "-" => "sub",
                _ => "mul",
            };
            self.emit(format!("{} = {} i64 {}, {}", res, ins, a, b));
            return Ok(res);
        }
        if kind == "ratio" {
            let (a, b) = (self.expr(l)?, self.expr(r)?);
            let (x, y) = (self.t(), self.t());
            self.emit(format!("{} = sitofp i64 {} to double", x, a));
            self.emit(format!("{} = sitofp i64 {} to double", y, b));
            return Ok(self.call("double", "pl_fdiv", &format!("double {}, double {}", x, y)));
        }
        let (n1, d1) = self.exact_parts(l)?;
        let (mut n2, d2) = self.exact_parts(r)?;
        if op == "-" {
            let neg = self.t();
            self.emit(format!("{} = sub i64 0, {}", neg, n2));
            n2 = neg;
        }
        Ok(match op {
            "+" | "-" => self.call("{i64, i64}", "pl_exact_add", &format!("i64 {}, i64 {}, i64 {}, i64 {}", n1, d1, n2, d2)),
            "*" => self.call("{i64, i64}", "pl_exact_mul", &format!("i64 {}, i64 {}, i64 {}, i64 {}", n1, d1, n2, d2)),
            _ => self.call("{i64, i64}", "pl_exact_mul", &format!("i64 {}, i64 {}, i64 {}, i64 {}", n1, d1, d2, n2)),
        })
    }

    fn arith(&mut self, e: &E, t: &Ty) -> Res<String> {
        if let Some(kind) = self.types.money(e) {
            return self.money_arith(e, &kind);
        }
        let (op, l, r) = match &e.k {
            Ex::Bin(op, l, r) => (op.as_str(), l, r),
            _ => unreachable!(),
        };
        let (a, b) = (self.expr(l)?, self.expr(r)?);
        let res = self.t();
        if t.name() == "Float" {
            let (lt, rt) = (self.ty(l), self.ty(r));
            let a = self.conv(a, &lt, &float());
            let b = self.conv(b, &rt, &float());
            if let Some(ins) = match op {
                "+" => Some("fadd"),
                "-" => Some("fsub"),
                "*" => Some("fmul"),
                _ => None,
            } {
                self.emit(format!("{} = {} double {}, {}", res, ins, a, b));
                return Ok(res);
            }
            let func = match op {
                "/" => "pl_fdiv",
                "%" => "pl_fmod",
                _ => "pl_fpow",
            };
            return Ok(self.call("double", func, &format!("double {}, double {}", a, b)));
        }
        if let Some(ins) = match op {
            "+" => Some("add"),
            "-" => Some("sub"),
            "*" => Some("mul"),
            _ => None,
        } {
            self.emit(format!("{} = {} i64 {}, {}", res, ins, a, b));
            return Ok(res);
        }
        let func = match op {
            "/" => "pl_div",
            "%" => "pl_rem",
            _ => "pl_ipow",
        };
        if func == "pl_div" {
            if let Some(record) = self.ownership.as_mut() {
                record.runtime.insert("pl_div", RuntimeOwner::Function(UnitAbi("i64", vec!["i64", "i64"])));
            }
        }
        Ok(self.call("i64", func, &format!("i64 {}, i64 {}", a, b)))
    }

    fn compare(&mut self, e: &E) -> Res<String> {
        let (op, left, right, kind) = match &e.k {
            Ex::Cmp { op, left, right, kind } => (op.as_str(), left, right, kind.borrow().clone()),
            _ => unreachable!(),
        };
        let (lt, rt) = (self.ty(left), self.ty(right));
        let a = self.expr_s(left, false)?;
        let b = self.expr_s(right, false)?;
        if lt.name() == "Secret" || rt.name() == "Secret" {
            let value = self.truthy("pl_secret_eq", &format!("ptr {}, ptr {}", a, b));
            if op == "!=" {
                let negated = self.t();
                self.emit(format!("{} = xor i1 {}, true", negated, value));
                return Ok(negated);
            }
            return Ok(value);
        }
        if op == "~=" {
            return Ok(self.truthy("pl_text_same", &format!("ptr {}, ptr {}", a, b)));
        }
        if op == "starts" {
            return Ok(self.truthy("pl_starts", &format!("ptr {}, ptr {}", a, b)));
        }
        if op == "password" {
            return Ok(self.truthy("pl_password_check", &format!("ptr {}, ptr {}", a, b)));
        }
        if op == "pattern" || op == "pattern_in" {
            return Ok(self.truthy("pl_pattern_match", &format!("ptr {}, ptr {}, i32 {}", a, b, (op == "pattern") as i32)));
        }
        if op == "contains" {
            if kind == "text" {
                return Ok(self.truthy("pl_contains", &format!("ptr {}, ptr {}", a, b)));
            }
            if kind == "list" {
                let el = lt.arg(0).clone();
                let v = self.conv(b, &rt, &el);
                let v = self.to_slot(v, &el);
                let d = self.desc(&el);
                return Ok(self.truthy("pl_list_contains", &format!("ptr {}, i64 {}, ptr {}", a, v, d)));
            }
            let v = self.to_slot(b, &rt);
            return Ok(self.truthy("pl_map_has", &format!("ptr {}, i64 {}", a, v)));
        }
        let r = self.t();
        if lt.name() == "Ratio" || rt.name() == "Ratio" {
            let a = self.conv(a, &lt, &ratio_t());
            let b = self.conv(b, &rt, &ratio_t());
            let c = self.call("i32", "pl_ratio_cmp", &format!("ptr {}, ptr {}", a, b));
            let pred = match op {
                ">" => "sgt",
                "<" => "slt",
                ">=" => "sge",
                "<=" => "sle",
                "==" => "eq",
                _ => "ne",
            };
            self.emit(format!("{} = icmp {} i32 {}, 0", r, pred, c));
            return Ok(r);
        }
        if (lt.name() == "Int" || lt.name() == "Float") && (lt.name() == "Float" || rt.name() == "Float") {
            let a = self.conv(a, &lt, &float());
            let b = self.conv(b, &rt, &float());
            let pred = match op {
                ">" => "ogt",
                "<" => "olt",
                ">=" => "oge",
                "<=" => "ole",
                "==" => "oeq",
                _ => "une",
            };
            self.emit(format!("{} = fcmp {} double {}, {}", r, pred, a, b));
            return Ok(r);
        }
        let pred = match op {
            ">" => "sgt",
            "<" => "slt",
            ">=" => "sge",
            "<=" => "sle",
            "==" => "eq",
            _ => "ne",
        };
        if lt.name() == "Text" {
            let c = self.call("i32", "pl_text_cmp", &format!("ptr {}, ptr {}", a, b));
            self.emit(format!("{} = icmp {} i32 {}, 0", r, pred, c));
            return Ok(r);
        }
        if lt.name().starts_with("Kind:") || lt.name() == "Function" || lt.name() == "Job" || lt.name() == "Maybe" {
            self.emit(format!("{} = icmp {} ptr {}, {}", r, pred, a, b));
            return Ok(r);
        }
        if lt.name() == "List" || lt.name() == "Map" {
            return Err(EngError::new("Lists and tables can't be compared with \"is\". Compare their items instead.", 0, ""));
        }
        self.emit(format!("{} = icmp {} {} {}, {}", r, pred, llt(&lt), a, b));
        Ok(r)
    }

    fn logic(&mut self, e: &E) -> Res<String> {
        let (op, args) = match &e.k {
            Ex::Logic(op, args) => (op.as_str(), args),
            _ => unreachable!(),
        };
        let first = self.expr(&args[0])?;
        if op == "not" {
            let r = self.t();
            self.emit(format!("{} = xor i1 {}, true", r, first));
            return Ok(r);
        }
        let slot = self.t().replace("%t", "%logic");
        self.alloca(&slot, "i1");
        self.emit(format!("store i1 {}, ptr {}", first, slot));
        let done = self.label("logic.end");
        for a in &args[1..] {
            let more = self.label("logic.next");
            let cur = self.t();
            self.emit(format!("{} = load i1, ptr {}", cur, slot));
            if op == "and" {
                self.term(format!("br i1 {}, label %{}, label %{}", cur, more, done));
            } else {
                self.term(format!("br i1 {}, label %{}, label %{}", cur, done, more));
            }
            self.start(&more);
            let v = self.expr(a)?;
            self.emit(format!("store i1 {}, ptr {}", v, slot));
        }
        self.start(&done);
        let r = self.t();
        self.emit(format!("{} = load i1, ptr {}", r, slot));
        Ok(r)
    }

    /// f applied to x: a function value is a pointer to its code, followed by the values it copied.
    fn apply(&mut self, e: &E) -> Res<String> {
        let (func, args) = match &e.k {
            Ex::Apply { func, args } => (func, args),
            _ => unreachable!(),
        };
        let fv = self.expr(func)?;
        let ft = self.ty(func);
        let ret = ft.arg(0).clone();
        let mut out = Vec::new();
        for (k, x) in args.iter().enumerate() {
            let pt = ft.arg(k + 1).clone();
            let v = self.expr(x)?;
            let xt = self.ty(x);
            let v = self.conv(v, &xt, &pt);
            out.push(format!("{} {}", llt(&pt), v));
        }
        let ok = self.t();
        self.emit(format!("{} = icmp ne ptr {}, null", ok, fv));
        let (good, bad) = (self.label("fn.ok"), self.label("fn.none"));
        self.term(format!("br i1 {}, label %{}, label %{}, !prof !0", ok, good, bad));
        self.start(&bad);
        let what = self.string(&en(func));
        self.emit(format!("call void @pl_no_function(ptr {})", what));
        self.term("unreachable");
        self.start(&good);
        let (code, r) = (self.t(), self.t());
        self.emit(format!("{} = load ptr, ptr {}", code, fv));
        let rest: String = out.iter().map(|a| format!(", {}", a)).collect();
        self.emit(format!("{} = call {} {}(ptr {}{})", r, llt(&ret), code, fv, rest));
        Ok(r)
    }

    fn function_symbol(&self, sig: &Sig) -> String {
        self.partition_names.as_ref().and_then(|names| names.get(&sig.name)).cloned()
            .unwrap_or_else(|| format!("plain.{}", sig.name))
    }

    fn call_fn(&mut self, e: &E) -> Res<String> {
        let (func, args) = match &e.k {
            Ex::Call { func, args } => (func.borrow().clone(), args),
            _ => unreachable!(),
        };
        let pts = self.types.param_types(&func);
        let mut out = Vec::new();
        for (x, pt) in args.iter().zip(pts.iter()) {
            let v = self.expr(x)?;
            let xt = self.ty(x);
            let v = self.conv(v, &xt, pt);
            out.push(format!("{} {}", llt(pt), v));
        }
        let ret = if func.returns { llt(&self.types.ret_type(&func)) } else { "void" };
        let symbol = self.function_symbol(&func);
        if let Some(record) = self.ownership.as_mut() {
            record.imports.insert(symbol.clone(), UnitAbi(ret, pts.iter().map(llt).collect()));
        }
        Ok(self.call(ret, &symbol, &out.join(", ")))
    }

    fn builtin(&mut self, e: &E, t: &Ty) -> Res<String> {
        let (n, args) = match &e.k {
            Ex::Builtin(n, args) => (n.as_str(), args),
            _ => unreachable!(),
        };
        let ts: Vec<Ty> = args.iter().map(|a| self.ty(a)).collect();
        let mut vs = Vec::new();
        for a in args {
            vs.push(self.expr_s(a, n != "length")?);
        }
        let a = vs.first().cloned().unwrap_or_default();
        let at = ts.first().cloned();
        let atn = at.as_ref().map(|t| t.name().to_string()).unwrap_or_default();
        let fl = float();
        let n = if n == "chart_value" { "thousands" } else { n }; // a chart's value is written with thousands separators
        Ok(match n {
            "link_nonce" | "link_digest" | "link_stage" | "account_link_origin" => {
                let name = format!("pl_{n}");
                let arg = if matches!(n, "link_digest" | "link_stage") { "ptr" } else { "" };
                self.cdecls.insert(name.clone(), format!("declare ptr @{name}({arg})"));
                let actual = if arg.is_empty() { String::new() } else { format!("ptr {a}") };
                self.call("ptr", &name, &actual)
            }
            "buffer_read_int" | "buffer_read_float" | "buffer_write_int" | "buffer_write_float" => {
                let name = format!("pl_{n}");
                let signature = ts.iter().map(|tp| llt(tp)).collect::<Vec<_>>().join(", ");
                self.cdecls.insert(name.clone(), format!("declare {} @{name}({signature})", llt(t)));
                let actual = ts.iter().zip(&vs).map(|(tp, v)| format!("{} {v}", llt(tp))).collect::<Vec<_>>().join(", ");
                self.call(llt(t), &name, &actual)
            }

            _ if n.starts_with("sock_") => {
                let name = format!("pl_{n}");
                let actual = ts.iter().zip(&vs).map(|(tp, v)| format!("{} {}", llt(tp), v)).collect::<Vec<_>>().join(", ");
                let kinds = ts.iter().map(llt).collect::<Vec<_>>().join(", ");
                self.cdecls.insert(name.clone(), format!("declare {} @{}({})", llt(t), name, kinds));
                self.call(llt(t), &name, &actual)
            }

            "c_packet" => {
                let args = match &e.k { Ex::Builtin(_, args) => args, _ => unreachable!() };
                let (Ex::Text(symbol), Ex::Text(library)) = (&args[3].k, &args[4].k) else { unreachable!() };
                let release = format!("{symbol}_release");
                self.cdecls.insert("pl_call_c_packet".into(), "declare ptr @pl_call_c_packet(ptr, i64, double, ptr, ptr)".into());
                self.cdecls.insert(symbol.clone(), format!("declare ptr @{symbol}(ptr, ptr, i64, ptr)"));
                self.cdecls.insert(release.clone(), format!("declare void @{release}(ptr)"));
                if !self.links.contains(library) { self.links.push(library.clone()); }
                self.call("ptr", "pl_call_c_packet", &format!("ptr {a}, i64 {}, double {}, ptr @{symbol}, ptr @{release}", vs[1], vs[2]))
            }
            "buffer_new" | "buffer_get" | "buffer_set" | "buffer_slice" => {
                let actual = ts.iter().zip(&vs).map(|(tp, v)| format!("{} {}", llt(tp), v)).collect::<Vec<_>>().join(", ");
                self.call(llt(t), &format!("pl_{}", n), &actual)
            }
            "graph_copy" | "graph_snapshot" if atn == "ByteBuffer" => a,
            "graph_copy" | "graph_snapshot" => {
                let slot = self.to_slot(a, t);
                let desc = self.desc(t);
                let result = self.call("i64", "pl_graph_copy", &format!("i64 {}, ptr {}", slot, desc));
                self.from_slot(result, t)
            }
            "sum" | "average" if t.name() == "Ratio" => self.call("ptr", &format!("pl_ratio_{}", n), &format!("ptr {}", a)),
            "to_exact" => match atn.as_str() {
                "Ratio" => a,
                "Int" => self.call("ptr", "pl_ratio_from_int", &format!("i64 {}", a)),
                "Text" => self.call("ptr", "pl_ratio_from_text", &format!("ptr {}", a)),
                _ => {
                    let x = match &args[0].k {
                        Ex::Dec(x) => *x,
                        _ => 0.0,
                    };
                    match exact_of(&crate::pyfmt::float_repr(x)) {
                        Some((num, den)) => self.call("ptr", "pl_ratio_new", &format!("i64 {}, i64 {}", num, den)),
                        None => {
                            self.call("void", "pl_ratio_too_large", "");
                            "null".into()
                        }
                    }
                }
            },
            "abs" if atn == "Ratio" => self.call("ptr", "pl_ratio_abs", &format!("ptr {}", a)),
            "squared" if atn == "Ratio" => self.call("ptr", "pl_ratio_op", &format!("ptr {}, ptr {}, i32 2", a, a)),
            "round" | "round_up" | "round_down" if atn == "Ratio" => {
                let mode = ["round", "round_up", "round_down"].iter().position(|x| *x == n).unwrap();
                self.call("i64", "pl_ratio_round", &format!("ptr {}, i32 {}", a, mode))
            }
            "to_int" if atn == "Ratio" => self.call("i64", "pl_ratio_to_int", &format!("ptr {}", a)),
            "to_float" if atn == "Ratio" => self.call("double", "pl_ratio_to_float", &format!("ptr {}", a)),
            "decimals" if atn == "Ratio" => self.call("ptr", "pl_ratio_decimals", &format!("ptr {}, i64 {}", a, vs[1])),
            "length" => {
                let func = match atn.as_str() {
                    "Text" => "pl_text_len",
                    "List" => "pl_list_len",
                    _ => "pl_map_len",
                };
                self.call("i64", func, &format!("ptr {}", a))
            }
            "sum" => {
                if at.as_ref().unwrap().arg(0).name() == "Float" {
                    self.call("double", "pl_list_sum_float", &format!("ptr {}", a))
                } else {
                    self.call("i64", "pl_list_sum_int", &format!("ptr {}", a))
                }
            }
            "average" => {
                if t.name().starts_with("Exact:") {
                    return Ok(self.call("{i64, i64}", "pl_money_average", &format!("ptr {}", a)));
                }
                let d = self.desc(at.as_ref().unwrap().arg(0));
                self.call("double", "pl_list_average", &format!("ptr {}, ptr {}", a, d))
            }
            "largest" | "smallest" => {
                let d = self.desc(at.as_ref().unwrap().arg(0));
                let s = self.call("i64", "pl_list_extreme", &format!("ptr {}, ptr {}, i32 {}", a, d, if n == "largest" { 1 } else { 0 }));
                self.from_slot(s, t)
            }
            "sqrt" => {
                let v = self.conv(a, at.as_ref().unwrap(), &fl);
                self.call("double", "pl_sqrt", &format!("double {}", v))
            }
            "abs" => {
                if atn == "Float" {
                    return Ok(self.call("double", "llvm.fabs.f64", &format!("double {}", a)));
                }
                let (neg, c, r) = (self.t(), self.t(), self.t());
                self.emit(format!("{} = sub i64 0, {}", neg, a));
                self.emit(format!("{} = icmp slt i64 {}, 0", c, a));
                self.emit(format!("{} = select i1 {}, i64 {}, i64 {}", r, c, neg, a));
                r
            }
            "squared" => {
                let r = self.t();
                self.emit(format!("{} = {} {}, {}", r, if atn == "Float" { "fmul double" } else { "mul i64" }, a, a));
                r
            }
            "round" | "round_up" | "round_down" => {
                if atn.starts_with("Exact:") {
                    let (num, den) = self.parts(&a);
                    let mode = match n {
                        "round" => 0,
                        "round_up" => 1,
                        _ => 2,
                    };
                    return Ok(self.call("i64", "pl_exact_round", &format!("i64 {}, i64 {}, i32 {}", num, den, mode)));
                }
                if int_like(at.as_ref().unwrap()) {
                    return Ok(a);
                }
                let func = match n {
                    "round" => "pl_round",
                    "round_up" => "pl_ceil",
                    _ => "pl_floor",
                };
                self.call("i64", func, &format!("double {}", a))
            }
            "password_hash" => self.call("ptr", "pl_password_hash", &format!("ptr {}", a)),
            "ui_page" | "ui_form" => self.call("ptr", &format!("pl_{}", n), &format!("ptr {}, ptr {}", a, vs[1])),
            "ui_list" => {
                let d = self.desc(at.as_ref().unwrap().arg(0));
                self.call("ptr", "pl_ui_list", &format!("ptr {}, ptr {}", a, d))
            }
            "ui_heading" | "ui_paragraph" | "ui_button" | "ui_field" | "ui_password" | "ui_link" => {
                let kind = ["ui_heading", "ui_paragraph", "ui_button", "ui_field", "ui_password", "ui_link"].iter().position(|x| *x == n).unwrap();
                let second = if vs.len() > 1 { vs[1].clone() } else { "null".into() };
                self.call("ptr", "pl_ui_part", &format!("i32 {}, ptr {}, ptr {}", kind, a, second))
            }
            "unicode_nfc" | "unicode_lower" | "unicode_upper" | "unicode_grapheme_count" => {
                self.call(if n == "unicode_grapheme_count" { "i64" } else { "ptr" }, &format!("pl_{n}"), &format!("ptr {}", a))
            }
            "upper" | "lower" | "trim" | "words" | "lines" | "letters" | "path_part" => self.call("ptr", &format!("pl_{}", n), &format!("ptr {}", a)),
            "moment_now" => self.call("ptr", "pl_moment_now", ""),
            "new_id" => self.call("ptr", "pl_new_id", "ptr null"),
            "new_id_like" => self.call("ptr", "pl_new_id", &format!("ptr {}", a)),
            "or_else" => {
                // the phone of ana defaulting to "none"
                let inner = t.clone();
                let d = self.conv(vs[1].clone(), &ts[1], &inner);
                if llt(&inner) == "ptr" {
                    let null = self.t();
                    self.emit(format!("{} = icmp eq ptr {}, null", null, a));
                    let r = self.t();
                    self.emit(format!("{} = select i1 {}, ptr {}, ptr {}", r, null, d, a));
                    r
                } else {
                    let ds = self.to_slot(d, &inner);
                    let slot = self.call("i64", "pl_unbox_or", &format!("ptr {}, i64 {}", a, ds));
                    self.from_slot(slot, &inner)
                }
            }
            "json_int" => self.call("i64", "pl_json_at_int", &format!("ptr {}, ptr {}", vs[1], a)),
            "json_float" => self.call("double", "pl_json_at_float", &format!("ptr {}, ptr {}", vs[1], a)),
            "json_bool" => self.truthy("pl_json_at_bool", &format!("ptr {}, ptr {}", vs[1], a)),
            _ if n.strip_prefix("json_").map_or(false, |w| crate::dates::JSON_WANTS.contains(&w)) => {
                let want = crate::dates::JSON_WANTS.iter().position(|w| *w == &n[5..]).unwrap();
                self.call("ptr", "pl_json_at_ptr", &format!("ptr {}, ptr {}, i32 {}", vs[1], a, want))
            }
            "in_zone" | "date_format" | "date_read" => self.call("ptr", &format!("pl_{}", n), &format!("ptr {}, ptr {}", a, vs[1])),
            _ if crate::types::date_unit(n).is_some() => {
                let unit = crate::types::date_unit(n).unwrap();
                if n.ends_with("_between") {
                    self.call("i64", "pl_time_between", &format!("ptr {}, ptr {}, i32 {}", a, vs[1], unit))
                } else {
                    self.call("ptr", "pl_time_add", &format!("ptr {}, i64 {}, i32 {}, i32 {}", a, vs[1], unit, n.ends_with("_before") as i32))
                }
            }
            "pattern_all" => self.call("ptr", "pl_pattern_all", &format!("ptr {}, ptr {}", a, vs[1])),
            "pattern_replace" => {
                let s = vs.iter().map(|v| format!("ptr {}", v)).collect::<Vec<_>>().join(", ");
                self.call("ptr", "pl_pattern_replace", &s)
            }
            "split" | "replace" => {
                let s = vs.iter().map(|v| format!("ptr {}", v)).collect::<Vec<_>>().join(", ");
                self.call("ptr", &format!("pl_{}", n), &s)
            }
            "join" => {
                let d = self.desc(at.as_ref().unwrap().arg(0));
                self.call("ptr", "pl_join", &format!("ptr {}, ptr {}, ptr {}", a, d, vs[1]))
            }
            "to_int" => match atn.as_str() {
                "Text" => self.call("i64", "pl_text_to_int", &format!("ptr {}", a)),
                "Float" => {
                    let r = self.t();
                    self.emit(format!("{} = fptosi double {} to i64", r, a));
                    r
                }
                _ => a,
            },
            "to_float" => {
                if let Some(cur) = atn.strip_prefix("Money:") {
                    let digits = self.types.currencies()[cur].1;
                    let (x, r) = (self.t(), self.t());
                    self.emit(format!("{} = sitofp i64 {} to double", x, a));
                    self.emit(format!("{} = fdiv double {}, {}", r, x, fconst(10f64.powi(digits as i32))));
                    return Ok(r);
                }
                if atn == "Text" {
                    return Ok(self.call("double", "pl_text_to_float", &format!("ptr {}", a)));
                }
                self.conv(a, at.as_ref().unwrap(), &fl)
            }
            "to_text" => {
                if atn == "Text" {
                    return Ok(a);
                }
                let at = at.unwrap();
                let s = self.to_slot(a, &at);
                let d = self.desc(&at);
                self.call("ptr", "pl_to_text", &format!("i64 {}, ptr {}", s, d))
            }
            "is_number" => self.truthy("pl_text_is_number", &format!("ptr {}", a)),
            "file_text" if self.private_fixture => {
                assert!(matches!(&args[0].k, Ex::Text(name) if name=="state.txt"));
                self.call("ptr","pl_test_state_read","")
            }
            "file_text" => self.call("ptr", "pl_file_read", &format!("ptr {}", a)),
            "file_exists" => self.truthy("pl_file_exists", &format!("ptr {}", a)),
            "arguments" => self.call("ptr", "pl_arguments", ""),
            "known" => {
                let s = self.to_slot(vs[1].clone(), &ts[1]);
                self.truthy("pl_map_has", &format!("ptr {}, i64 {}", a, s))
            }
            "kind_name" => self.call("ptr", "pl_kind_name", &format!("ptr {}", a)),
            "raise_record" => self.call("i64", "pl_raise_record", &format!("ptr {}, ptr {}", a, vs[1])),
            "catch_record" => {
                let Ex::Text(name) = &args[0].k else { unreachable!() };
                let id = self.types.kinds()[name].id.get();
                self.call("ptr", "pl_catch_record", &format!("i32 {}", id))
            }
            "error_kind" => self.call("ptr", "pl_error_kind", ""),
            "mfa_refresh" => {
                self.cdecls.insert("pl_mfa_refresh".into(), "declare i64 @pl_mfa_refresh(i32, i32)".into());
                let slots = format!("i32 {}, i32 {}", self.users["their.email"], self.users["their.role"]);
                self.call("i64", "pl_mfa_refresh", &slots)
            }
            "oidc_current" => {
                self.cdecls.insert("pl_oidc_current".into(), "declare i32 @pl_oidc_current()".into());
                self.truthy("pl_oidc_current", "")
            }
            "web_is" => self.truthy("pl_web_is", &format!("ptr {}, ptr {}", vs[0], vs[1])),
            "body_form_valid" | "body_form_has" | "body_form_value" => {
                let symbol = format!("pl_{}", n);
                let arg = if n == "body_form_valid" { String::new() } else { format!("ptr {}", a) };
                let ret = if n == "body_form_value" { "ptr" } else { "i32" };
                self.cdecls.insert(symbol.clone(), format!("declare {} @{}({})", ret, symbol, if arg.is_empty() { "" } else { "ptr" }));
                if ret == "ptr" { self.call(ret, &symbol, &arg) } else { self.truthy(&symbol, &arg) }
            }
            "form_value" => self.call("ptr", "pl_form_value", &format!("ptr {}", a)),
            "form_choice" => self.call("ptr", "pl_form_choice", &format!("ptr {}, ptr {}", a, vs[1])),
            "request_path" => self.call("ptr", "pl_request_path", ""),
            "request_body" => self.call("ptr", "pl_request_body", ""),
            "request_header" => self.call("ptr", "pl_request_header", &format!("ptr {}", a)),
            "web_signature" => self.truthy("pl_web_signature", &format!("ptr {}, ptr {}", a, vs[1])),
            "web_csrf" => self.truthy("pl_web_csrf", ""),
            "form_token" => self.call("ptr", "pl_current_form_token", ""),
            "visitor_zone" => self.call("ptr", "pl_visitor_zone", ""),
            "https" => {
                self.call("void", "pl_enable_https", &format!("ptr {}, ptr {}", a, vs[1]));
                "0".into()
            }
            "signin_allowed" => self.truthy("pl_signin_allowed", &format!("ptr {}", a)),
            "signin_result" => {
                self.call("void", "pl_signin_result", &format!("ptr {}, i1 {}", a, vs[1]));
                "0".into()
            }
            "web_status" => {
                self.call("void", "pl_web_status", &format!("i64 {}", a));
                "0".into()
            }
            "enable_uploads" => {
                self.call("void", "pl_enable_uploads", "");
                "0".into()
            }
            "has_upload" => self.truthy("pl_has_upload", &format!("ptr {}", a)),
            "keep_upload" => self.call("ptr", "pl_keep_upload", &format!("ptr {}, i64 {}, ptr {}", a, vs[1], vs[2])),
            "redirect" => {
                self.call("void", "pl_redirect", &format!("ptr {}", a));
                "0".into()
            }
            "new_visit" => {
                self.call("void", "pl_new_visit", "");
                "0".into()
            }
            "app_piece" => self.call("ptr", "pl_app_piece", &format!("ptr {}, ptr {}", a, vs[1])),
            "serve_files" => {
                self.call("void", "pl_serve_files", &format!("ptr {}", a));
                "0".into()
            }
            "app_name" => {
                self.call("void", "pl_app_name", &format!("ptr {}", a));
                "0".into()
            }
            "html" => {
                let at = at.unwrap();
                let text = if atn == "Text" {
                    a
                } else {
                    let s = self.to_slot(a, &at);
                    let d = self.desc(&at);
                    self.call("ptr", "pl_to_text", &format!("i64 {}, ptr {}", s, d))
                };
                self.call("ptr", "pl_html", &format!("ptr {}", text))
            }
            "fill" => {
                let d = self.desc(ts[1].arg(1));
                self.call("ptr", "pl_fill", &format!("ptr {}, ptr {}, ptr {}", a, vs[1], d))
            }
            "db_indexes" => {
                self.cdecls.insert("pl_db_indexes".into(), "declare i64 @pl_db_indexes(ptr, ptr, ptr)".into());
                self.call("i64", "pl_db_indexes", &format!("ptr {}, ptr {}, ptr {}", vs[0], vs[1], vs[2]))
            }
            "db_rows" | "db_keep" if self.private_fixture => {
                assert!(matches!(&args[0].k, Ex::Text(name) if name=="notes.db"));
                assert!(matches!(&args[1].k, Ex::Text(name) if name=="notes"));
                if n == "db_rows" { self.call("ptr","pl_test_notes_rows","") }
                else { self.call("i64","pl_test_notes_keep",&format!("ptr {}",vs[2])) }
            }
            "db_rows" => self.call("ptr", "pl_db_rows", &format!("ptr {}, ptr {}", vs[0], vs[1])),
            "db_keep_pair" => {
                self.cdecls.insert("pl_db_keep_pair".into(),"declare void @pl_db_keep_pair(ptr, ptr, ptr, ptr, ptr)".into());
                self.call("void","pl_db_keep_pair",&vs.iter().map(|v|format!("ptr {v}")).collect::<Vec<_>>().join(", "))
            }
            "db_keep" => self.call("i64", "pl_db_keep", &format!("ptr {}, ptr {}, ptr {}", vs[0], vs[1], vs[2])),
            "redis_get" | "redis_set" | "redis_delete" => {
                let symbol = format!("pl_{n}");
                let sig = ts.iter().map(llt).collect::<Vec<_>>().join(", ");
                self.cdecls.insert(symbol.clone(), format!("declare {} @{symbol}({sig})", llt(t)));
                let actual = ts.iter().zip(&vs).map(|(tp,v)| format!("{} {v}", llt(tp))).collect::<Vec<_>>().join(", ");
                self.call(llt(t), &symbol, &actual)
            }
            "db_query" | "db_page" => {
                let offset = if n == "db_page" { 4 } else { 2 };
                let sd = self.string("s");
                let values = self.call("ptr", "pl_list_of", &format!("ptr {}", sd));
                for (v, t2) in vs[offset..].iter().zip(ts[offset..].iter()) {
                    let s = self.to_slot(v.clone(), t2);
                    self.call("void", "pl_list_add", &format!("ptr {}, i64 {}", values,s));
                }
                let joined = ts[offset..].iter().map(|t2| self.types.desc(t2)).collect::<Vec<_>>().join(",");
                let descs = self.string(&joined);
                if n == "db_query" {
                    self.cdecls.insert("pl_db_query_at".into(), "declare ptr @pl_db_query_at(ptr, ptr, ptr, ptr, ptr, i32)".into());
                    let (source, line) = self.sql_site.clone();
                    let src = if source.is_empty() { &self.file } else { &source };
                    let name = basename(src).to_string();
                    let file = self.string(&name);
                    self.call("ptr", "pl_db_query_at", &format!("ptr {}, ptr {}, ptr {}, ptr {}, ptr {}, i32 {}",
                        vs[0], vs[1], values, descs, file, line))
                } else {
                    let mut passed=vs[..offset].to_vec();
                    passed.extend([values,descs]);
                    let passed=passed.iter().map(|x| format!("ptr {x}")).collect::<Vec<_>>().join(", ");
                    self.call("ptr", &format!("pl_{n}"), &passed)
                }
            }
            "now" => {
                let id = self.types.kinds()["moment"].id.get();
                self.call("ptr", "pl_now", &format!("i32 {}", id))
            }
            "timestamp" | "millis" | "exit_code" => self.call("i64", &format!("pl_{}", n), ""),
            "sin" | "cos" | "tan" => {
                let v = self.conv(a, at.as_ref().unwrap(), &fl);
                self.call("double", n, &format!("double {}", v))
            }
            "log" => {
                let v = self.conv(a, at.as_ref().unwrap(), &fl);
                self.call("double", "pl_log", &format!("double {}", v))
            }
            "random_float" => {
                let lo = self.conv(vs[0].clone(), &ts[0], &fl);
                let hi = self.conv(vs[1].clone(), &ts[1], &fl);
                self.call("double", "pl_random_float", &format!("double {}, double {}", lo, hi))
            }
            "code" => self.call("i64", "pl_code", &format!("ptr {}", a)),
            "char" => self.call("ptr", "pl_char", &format!("i64 {}", a)),
            "env" | "fetch" | "run_output" => self.call("ptr", &format!("pl_{}", n), &format!("ptr {}", a)),
            "run" => self.call("i64", "pl_run", &format!("ptr {}", a)),
            "position" => self.call("i64", "pl_position", &format!("ptr {}, ptr {}", a, vs[1])),
            "pad" | "pad_left" => {
                let text = if atn == "Text" {
                    a
                } else {
                    let at = at.unwrap();
                    let s = self.to_slot(a, &at);
                    let d = self.desc(&at);
                    self.call("ptr", "pl_to_text", &format!("i64 {}, ptr {}", s, d))
                };
                self.call("ptr", "pl_pad", &format!("ptr {}, i64 {}, i32 {}", text, vs[1], (n == "pad_left") as i32))
            }
            "repeat_text" => self.call("ptr", "pl_repeat_text", &format!("ptr {}, i64 {}", a, vs[1])),
            "thousands" if at.as_ref().unwrap().name().starts_with("Money:") => {
                let at = at.unwrap();
                let s = self.to_slot(a, &at);
                let d = self.desc(&at);
                let t = self.call("ptr", "pl_to_text", &format!("i64 {}, ptr {}", s, d));
                self.call("ptr", "pl_group_digits", &format!("ptr {}", t))
            }
            "thousands" | "bytes" | "percent" | "compact" => {
                let at = at.unwrap();
                let whole = at.name() == "Int";
                let mode = ["thousands", "bytes", "percent", "compact"].iter().position(|x| *x == n).unwrap();
                let (d, i) = if whole { ("0.0".to_string(), a) } else { (self.conv(a, &at, &fl), "0".to_string()) };
                self.call("ptr", "pl_format_number", &format!("double {}, i64 {}, i32 {}, i32 {}", d, i, whole as i32, mode))
            }
            "decimals" => {
                let v = self.conv(a, at.as_ref().unwrap(), &fl);
                self.call("ptr", "pl_decimals", &format!("double {}, i64 {}", v, vs[1]))
            }
            "api_resource" | "api_typed" | "api_owned" | "api_workspace" => a.clone(),
            "workspace_acl" => {
                let signature = vec!["ptr";12].join(", ");
                self.cdecls.insert("pl_workspace_acl".into(),format!("declare ptr @pl_workspace_acl({signature})"));
                let Ex::Var(var) = &args.last().unwrap().k else { unreachable!() };
                let slot = self.addr(var);
                let desc = self.desc(&ts[0]);
                let actual = vs[..vs.len()-1].iter().chain([&slot,&desc])
                    .map(|v| format!("ptr {v}")).collect::<Vec<_>>().join(", ");
                self.call("ptr", "pl_workspace_acl", &actual)
            }
            "owned_acl" => {
                self.cdecls.insert("pl_owned_acl".into(), "declare ptr @pl_owned_acl(ptr, ptr, ptr, ptr, ptr, ptr, ptr, ptr, ptr)".into());
                let desc = self.desc(&ts[0]);
                let actual = vs.iter().chain(std::iter::once(&desc))
                    .map(|v| format!("ptr {v}")).collect::<Vec<_>>().join(", ");
                self.call("ptr", "pl_owned_acl", &actual)
            }
            "to_json" | "api_data" => {
                let at = at.unwrap();
                let s = self.to_slot(a, &at);
                let d = self.desc(&at);
                self.call("ptr", "pl_to_json", &format!("i64 {}, ptr {}", s, d))
            }
            "api_schema" => {
                let doc = if let Some(arg) = args.first() {
                    let Ex::Text(version) = &arg.k else { unreachable!() };
                    &self.types.api_versions[version]
                } else { &self.types.api_schema };
                self.string(&doc.clone())
            },
            "fetch_with" => self.call("ptr", "pl_fetch_with", &format!("ptr {}, i64 {}, i64 {}", a, vs[1], vs[2])),
            "setting" => self.call("ptr", "pl_env", &format!("ptr {}", a)),
            "email" => {
                self.call("void", "pl_email", &format!("ptr {}, ptr {}, ptr {}", a, vs[1], vs[2]));
                "0".into()
            }
            "fetch_header" => self.call("ptr", "pl_fetch_header", &format!("ptr {}, i64 {}, i64 {}, ptr {}, ptr {}", a, vs[1], vs[2], vs[3], vs[4])),
            "post" | "post_with" | "post_header" => {
                let at = at.unwrap();
                let body = if atn == "Text" {
                    a
                } else {
                    let s = self.to_slot(a, &at);
                    let d = self.desc(&at);
                    self.call("ptr", "pl_to_json", &format!("i64 {}, ptr {}", s, d))
                };
                let mut opts = if n != "post" { format!(", i64 {}, i64 {}", vs[2], vs[3]) } else { String::new() };
                if n == "post_header" {
                    opts.push_str(&format!(", ptr {}, ptr {}", vs[4], vs[5]));
                }
                self.call("ptr", &format!("pl_{}", n), &format!("ptr {}, ptr {}, i32 {}{}", body, vs[1], if atn == "Text" { 2 } else { 1 }, opts))
            }
            "cancel_pending" => {
                let what = self.string(&en(&args[0]));
                self.call("void", "pl_job_cancel", &format!("ptr {}, ptr {}", a, what));
                "0".into()
            }
            "wait" => {
                let amount = self.conv(a, at.as_ref().unwrap(), &fl);
                let ms = self.t();
                let scale = match &args[1].k {
                    Ex::Num(n) => *n as f64,
                    _ => 1.0,
                };
                self.emit(format!("{} = fmul double {}, {}", ms, amount, fconst(scale)));
                let wait_fn = if self.cpu_physical_probe { "pl_probe_wait" } else { "pl_wait" };
                self.call("void", wait_fn, &format!("double {}", ms));
                "0".into()
            }
            _ => return Err(EngError::new(format!("internal: no code for {}", n), 0, "")),
        })
    }

    /// Append one value to the output line ("out") or to glued text ("cat").
    fn out_value(&mut self, kind: &str, v: String, t: &Ty) {
        match t.name() {
            "Int" => {
                self.call("void", &format!("pl_{}_int", kind), &format!("i64 {}", v));
            }
            "Float" => {
                self.call("void", &format!("pl_{}_float", kind), &format!("double {}", v));
            }
            "Text" => {
                self.call("void", &format!("pl_{}_text", kind), &format!("ptr {}", v));
            }
            "Bool" => {
                let r = self.t();
                let (yes, no) = (self.string("true"), self.string("false"));
                self.emit(format!("{} = select i1 {}, ptr {}, ptr {}", r, v, yes, no));
                self.call("void", &format!("pl_{}_text", kind), &format!("ptr {}", r));
            }
            _ => {
                let s = self.to_slot(v, t);
                let d = self.desc(t);
                self.call("void", &format!("pl_{}_value", kind), &format!("i64 {}, ptr {}", s, d));
            }
        }
    }

    fn glued(&mut self, parts: &[E]) -> Res<String> {
        let mut vals = Vec::new();
        for p in parts {
            let pt = self.ty(p);
            vals.push((pt, self.expr(p)?));
        }
        self.call("void", "pl_cat_begin", "");
        for (t, v) in vals {
            self.out_value("cat", v, &t);
        }
        Ok(self.call("ptr", "pl_cat_end", ""))
    }

    // ── statements ──

    fn write_target(&mut self, target: &E, v: String, vt: &Ty) -> Res<()> {
        let t = self.ty(target);
        let v = self.conv(v, vt, &t);
        match &target.k {
            Ex::Var(var) => {
                let a = self.addr(var);
                self.emit(format!("store {} {}, ptr {}", llt(&t), v, a));
            }
            Ex::Field { obj, field, kind, .. } => {
                let o = self.expr(obj)?;
                let k = kind.borrow().clone().unwrap();
                let fi = k.fields.iter().position(|f| f == field).unwrap();
                let s = self.to_slot(v, &t);
                self.call("void", "pl_obj_set", &format!("ptr {}, i32 {}, i32 {}, i64 {}", o, k.id.get(), fi, s));
            }
            Ex::Index { container, index, .. } => {
                let c = self.expr(container)?;
                match index {
                    None => {
                        let s = self.to_slot(v, &t);
                        self.call("void", "pl_list_set", &format!("ptr {}, i64 -1, i64 {}", c, s));
                    }
                    Some(i) => {
                        let slot = self.to_slot(v, &t);
                        let iv = self.expr(i)?;
                        let p = self.item_ptr(&c, &iv);
                        self.emit(format!("store i64 {}, ptr {}", slot, p));
                    }
                }
            }
            Ex::Lookup { table, key, .. } => {
                let m = self.expr(table)?;
                let kv = self.expr(key)?;
                let kt = self.ty(key);
                let k = self.to_slot(kv, &kt);
                let s = self.to_slot(v, &t);
                self.call("void", "pl_map_set", &format!("ptr {}, i64 {}, i64 {}", m, k, s));
            }
            _ => unreachable!(),
        }
        Ok(())
    }

    /// Item k (counted from 0) of a list, already known to be there.
    fn item_at(&mut self, lst: &str, k: &str) -> String {
        let (pi, items, p, r) = (self.t(), self.t(), self.t(), self.t());
        self.emit(format!("{} = getelementptr inbounds i8, ptr {}, i64 16", pi, lst));
        self.emit(format!("{} = load ptr, ptr {}", items, pi));
        self.emit(format!("{} = getelementptr inbounds i64, ptr {}, i64 {}", p, items, k));
        self.emit(format!("{} = load i64, ptr {}", r, p));
        r
    }

    /// Address of item i (counted from 1) of a list, after checking that the item is there.
    fn item_ptr(&mut self, lst: &str, i: &str) -> String {
        let (k, n, ok, items, p) = (self.t(), self.t(), self.t(), self.t(), self.t());
        self.emit(format!("{} = sub i64 {}, 1", k, i));
        self.emit(format!("{} = load i64, ptr {}", n, lst));
        self.emit(format!("{} = icmp ult i64 {}, {}", ok, k, n));
        let (good, bad) = (self.label("item.ok"), self.label("item.bad"));
        self.term(format!("br i1 {}, label %{}, label %{}, !prof !0", ok, good, bad));
        self.start(&bad);
        self.emit(format!("call void @pl_list_bad_index(ptr {}, i64 {})", lst, i));
        self.term("unreachable");
        self.start(&good);
        let pi = self.t();
        self.emit(format!("{} = getelementptr inbounds i8, ptr {}, i64 16", pi, lst));
        self.emit(format!("{} = load ptr, ptr {}", items, pi));
        self.emit(format!("{} = getelementptr inbounds i64, ptr {}, i64 {}", p, items, k));
        p
    }

    fn read_target(&mut self, target: &E) -> Res<String> {
        if let Ex::Lookup { .. } = &target.k {
            let s = self.lookup_slot(target, true)?;
            let t = self.ty(target);
            return Ok(self.from_slot(s, &t));
        }
        self.expr(target)
    }

    fn block(&mut self, body: &[S]) -> Res<()> {
        for s in body {
            if matches!(s.k, St::FuncDef(_) | St::Handler { .. })
                || (self.debug.is_none() && matches!(s.k, St::Persist(_)))
            {
                continue;
            }
            if s.line > 0 {
                if self.cpu {
                    let path = if s.file.is_empty() { self.file.clone() } else { s.file.clone() };
                    let file = self.string(&path);
                    let display = self.sig.as_ref().map(|s| s.display.clone()).unwrap_or_else(|| "<main>".into());
                    let function = self.string(&display);
                    let wait = matches!(&s.k, St::Eval(e) if matches!(&e.k, Ex::Builtin(n, _) if n == "wait"));
                    self.call("void", "pl_cpu_at", &format!("ptr {file}, i32 {}, ptr {function}, i32 {}", s.line, i32::from(wait)));
                }
                if let Some(record) = self.ownership.as_mut() {
                    record.runtime.insert("pl_line", RuntimeOwner::Tls("i32"));
                    if !self.one_file {
                        record.runtime.insert("pl_file", RuntimeOwner::Tls("ptr"));
                    }
                }
                self.emit(format!("store i32 {}, ptr @pl_line", s.line));
                if !self.one_file {
                    let f = basename(if s.file.is_empty() { &self.file } else { &s.file });
                    let g = self.string(&f);
                    self.emit(format!("store ptr {}, ptr @pl_file", g));
                }
                if self.debug.is_some() {
                    let path = if s.file.is_empty() { &self.file } else { &s.file };
                    let file = if self.parallel_debug {
                        std::fs::canonicalize(path).unwrap_or_else(|_| PathBuf::from(path))
                            .to_string_lossy().into_owned()
                    } else { basename(path) };
                    let file = self.string(&file);
                    let ours = s.file.is_empty() || s.file == self.file;
                    let reading = if ours {
                        "null".to_string()
                    } else {
                        let text = self.imported_readings.get(&(s.file.clone(), s.line)).cloned().unwrap_or_default();
                        self.string(&text)
                    };
                    self.call("void", "pl_debug_at", &format!("i32 {}, ptr {file}, i32 {}, ptr {reading}", s.line, i32::from(ours)));
                }
            }
            if self.profile_line == Some(s.line) && (s.file.is_empty() || s.file == self.file) {
                self.call("void", "pl_profile_snapshot", &format!("i32 {}", s.line));
            }
            self.stmt(s)?;
        }
        Ok(())
    }

    fn lp(&mut self, cont: &str, brk: &str, body: &Body) -> Res<()> {
        self.f.loops.push((cont.to_string(), brk.to_string(), self.f.tries));
        let b = body.borrow().clone();
        self.block(&b)?;
        self.f.loops.pop();
        Ok(())
    }

    /// Jumping out of "try" blocks: forget their error handlers.
    fn leave_tries(&mut self, depth: usize) {
        for _ in 0..self.f.tries.saturating_sub(depth) {
            self.call("void", "pl_try_pop", "");
        }
    }

    /// Go through a list (as it was at the start); body(next_label) is emitted for every item.
    fn each_item(&mut self, items: &str, el: &Ty, var: &E, body: &mut dyn FnMut(&mut Gen, &str) -> Res<()>) -> Res<()> {
        let n = self.call("i64", "pl_list_len", &format!("ptr {}", items));
        let ctr = self.t().replace("%t", "%item");
        self.alloca(&ctr, "i64");
        self.emit(format!("store i64 0, ptr {}", ctr));
        let (cond, step, done) = (self.label("item.cond"), self.label("item.next"), self.label("item.end"));
        self.start(&cond);
        let (i, c) = (self.t(), self.t());
        self.emit(format!("{} = load i64, ptr {}", i, ctr));
        self.emit(format!("{} = icmp slt i64 {}, {}", c, i, n));
        let body_label = self.label("item.body");
        self.term(format!("br i1 {}, label %{}, label %{}", c, body_label, done));
        self.start(&body_label);
        let pos = self.t();
        self.emit(format!("{} = add i64 {}, 1", pos, i));
        let got = self.t();
        let p = self.item_ptr(items, &pos); // the list may have shrunk meanwhile
        self.emit(format!("{} = load i64, ptr {}", got, p));
        let item = self.from_slot(got, el);
        self.write_target(var, item, el)?;
        body(self, &step)?;
        self.start(&step);
        let (i2, nx) = (self.t(), self.t());
        self.emit(format!("{} = load i64, ptr {}", i2, ctr));
        self.emit(format!("{} = add i64 {}, 1", nx, i2));
        self.emit(format!("store i64 {}, ptr {}", nx, ctr));
        self.term(format!("br label %{}", cond));
        self.start(&done);
        Ok(())
    }

    /// A list with the key of every item, for sorting and for "with the largest".
    fn keys_of(&mut self, items: &str, el: &Ty, var: &E, key: &E) -> Res<(String, Ty)> {
        let kt = self.ty(key);
        let d = self.desc(&kt);
        let keys = self.call("ptr", "pl_list_of", &format!("ptr {}", d));
        let (key2, kt2, keys2) = (key.clone(), kt.clone(), keys.clone());
        self.each_item(items, el, var, &mut |g: &mut Gen, _nxt: &str| -> Res<()> {
            let k = g.expr(&key2)?;
            let s = g.to_slot(k, &kt2);
            g.call("void", "pl_list_add", &format!("ptr {}, i64 {}", keys2, s));
            Ok(())
        })?;
        Ok((keys, kt))
    }

    fn counter_loop(&mut self, prefix: &str, init: &str) -> String {
        let ctr = self.t().replace("%t", prefix);
        self.alloca(&ctr, "i64");
        self.emit(format!("store i64 {}, ptr {}", init, ctr));
        ctr
    }

    fn advance(&mut self, ctr: &str, step: i64, cond: &str) {
        let (i2, nx) = (self.t(), self.t());
        self.emit(format!("{} = load i64, ptr {}", i2, ctr));
        self.emit(format!("{} = add i64 {}, {}", nx, i2, step));
        self.emit(format!("store i64 {}, ptr {}", nx, ctr));
        self.term(format!("br label %{}", cond));
    }

    fn cover_branch(&mut self, s: &S, taken: bool) {
        if matches!(self.coverage_preview, Some(CoveragePreview::Return | CoveragePreview::Statement)) { return; }
        if let Some(span) = s.authored_if.as_deref() {
            self.cover_point(s, span, if taken { TraceArm::Then } else { TraceArm::Else });
        }
    }

    fn cover_full_statement(&mut self, s: &S, arm: TraceArm) {
        if matches!(self.coverage_preview, Some(CoveragePreview::Statement | CoveragePreview::Source)) {
            if let Some(span) = crate::core::return_sites::lookup(s) {
                self.cover_point(s, &span, arm);
            }
        }
    }

    fn cover_point(&mut self, s: &S, span: &AuthoredSpan, arm: TraceArm) {
        let Some((prefix, points)) = &mut self.coverage else { return };
        let id = points.len();
        points.push((s.file.clone(), span.start, span.end, arm));
        let marker = format!("{prefix}coverage{id}");
        let format = self.string("%s\n");
        let marker = self.string(&marker);
        let old = self.t();
        let first = self.t();
        let log = self.label("coverage.log");
        let next = self.label("coverage.next");
        self.emit(format!("{old} = atomicrmw xchg ptr @pl.coverage.{id}, i8 1 monotonic"));
        self.emit(format!("{first} = icmp eq i8 {old}, 0"));
        self.term(format!("br i1 {first}, label %{log}, label %{next}"));
        self.start(&log);
        self.emit(format!("call i32 (i32, ptr, ...) @dprintf(i32 2, ptr {format}, ptr {marker})"));
        self.term(format!("br label %{next}"));
        self.start(&next);
    }

    fn stmt(&mut self, s: &S) -> Res<()> {
        if matches!(&s.k, St::Assign {expr, ..} | St::Eval(expr)
            if matches!(&expr.k, Ex::Builtin(n, _) if n == "db_query")) {
            self.sql_site = (s.file.clone(), s.line);
        }
        match &s.k {
            St::Assign { target, expr } => {
                if matches!(self.coverage_preview, Some(CoveragePreview::Statement | CoveragePreview::Source)) {
                    use crate::core::return_sites::{is_double, is_field_set, is_halve, is_read_file};
                    let arm = if is_read_file(s) { Some(TraceArm::ReadFile) }
                        else if is_double(s) { Some(TraceArm::Double) }
                        else if is_halve(s) {
                            let ty = self.ty(target);
                            let name = ty.name();
                            (matches!(&target.k, Ex::Var(_))
                                && (matches!(name, "Int" | "Float" | "Ratio")
                                    || name.starts_with("Money:") || name.starts_with("Exact:")))
                                .then_some(TraceArm::Halve)
                        }
                        else if matches!(&target.k, Ex::Field { .. }) && is_field_set(s) { Some(TraceArm::FieldSet) }
                        else { Some(TraceArm::Assign) };
                    if let Some(arm) = arm { self.cover_full_statement(s, arm); }
                }
                let v = self.expr(expr)?;
                let et = self.ty(expr);
                self.write_target(target, v, &et)?;
            }
            St::AddTo { target, expr, kind, .. } => {
                let (t, vt) = (self.ty(target), self.ty(expr));
                let kind = kind.borrow().clone();
                if kind == "list" {
                    if matches!(self.coverage_preview, Some(CoveragePreview::Statement | CoveragePreview::Source))
                        && crate::core::return_sites::is_authored_list_add(s) {
                        self.cover_full_statement(s, TraceArm::Add);
                    }
                    let lst = self.read_target(target)?;
                    let v = self.expr(expr)?;
                    let el = t.arg(0).clone();
                    let v = self.conv(v, &vt, &el);
                    let v = self.to_slot(v, &el);
                    if self.profile_line.is_some() {
                        let file = basename(if s.file.is_empty() { &self.file } else { &s.file });
                        let source = self.string(&file);
                        self.call("void", "pl_profile_add", &format!("ptr {lst}, i64 {v}, ptr {source}, i32 {}", s.line));
                    } else {
                        self.call("void", "pl_list_add", &format!("ptr {}, i64 {}", lst, v));
                    }
                    return Ok(());
                }
                if kind == "text" && target.var().is_some() {
                    // grows in place while nothing else holds it
                    let v = self.expr_s(expr, false)?;
                    let cur = self.expr_s(target, false)?;
                    let r = self.call("ptr", "pl_text_append", &format!("ptr {}, ptr {}", cur, v));
                    self.write_target(target, r, &text_t())?;
                    return Ok(());
                }
                if matches!(self.coverage_preview, Some(CoveragePreview::Statement | CoveragePreview::Source))
                    && crate::core::return_sites::is_authored_numeric_add(s) {
                    self.cover_full_statement(s, TraceArm::AddNumber);
                }
                let cur = self.read_target(target)?;
                let v = self.expr(expr)?;
                if kind == "text" {
                    let r = self.call("ptr", "pl_text_glue", &format!("ptr {}, ptr {}", cur, v));
                    self.write_target(target, r, &text_t())?;
                    return Ok(());
                }
                if t.name() == "Ratio" {
                    let v = self.conv(v, &vt, &ratio_t());
                    let r = self.call("ptr", "pl_ratio_op", &format!("ptr {}, ptr {}, i32 0", cur, v));
                    self.write_target(target, r, &t)?;
                    return Ok(());
                }
                let r = self.t();
                if t.name() == "Float" {
                    let v = self.conv(v, &vt, &float());
                    self.emit(format!("{} = fadd double {}, {}", r, cur, v));
                } else {
                    self.emit(format!("{} = add i64 {}, {}", r, cur, v));
                }
                self.write_target(target, r, &t)?;
            }
            St::Print(parts) => {
                if self.wasi_regions {
                    self.call("void", "pl_wasi_region_begin", "");
                }
                self.cover_full_statement(s, TraceArm::Print);
                let mut vals = Vec::new();
                for p in parts {
                    let pt = self.ty(p);
                    vals.push((pt, self.expr_s(p, false)?));
                }
                if self.wasi_regions {
                    self.call("void", "pl_wasi_region_end", "");
                }
                for (t, v) in vals {
                    self.out_value("out", v, &t);
                }
                self.call("void", "pl_out_print", "");
            }
            St::WriteFile { path, parts, append } => {
                let arm = if *append { TraceArm::AppendFile } else { TraceArm::WriteFile };
                self.cover_full_statement(s, arm);
                let p = self.expr(path)?;
                let text = self.glued(parts)?;
                if self.private_fixture {
                    assert!(!*append && matches!(&path.k,Ex::Text(name) if name=="state.txt"));
                    self.call("void","pl_test_state_write",&format!("ptr {}",text));
                } else {
                    self.call("void", "pl_file_write", &format!("ptr {}, ptr {}, i32 {}", p, text, *append as i32));
                }
            }
            St::CopyFile(xs) => {
                self.cover_full_statement(s, TraceArm::CopyFile);
                let a = self.expr(&xs[0])?;
                let b = self.expr(&xs[1])?;
                let size = self.expr(&xs[2])?;
                let limit = if xs.len() == 4 { self.expr(&xs[3])? } else { i64::MAX.to_string() };
                self.call("void", "pl_file_copy", &format!("ptr {}, ptr {}, i64 {}, i64 {}", a, b, size, limit));
            }
            St::DeleteFile(p) => {
                self.cover_full_statement(s, TraceArm::DeleteFile);
                let v = self.expr(p)?;
                self.call("void", "pl_file_delete", &format!("ptr {}", v));
            }
            St::Reply { parts, buttons } => {
                let mut vals = Vec::new();
                for p in parts {
                    let pt = self.ty(p);
                    vals.push((pt, self.expr(p)?));
                }
                let mut bs = Vec::new();
                for b in buttons {
                    bs.push(self.expr(b)?);
                }
                for (t, v) in vals {
                    self.out_value("out", v, &t);
                }
                for b in bs {
                    self.call("void", "pl_button", &format!("ptr {}", b));
                }
                self.call("void", "pl_out_reply", "");
            }
            St::Repeat { count, body } => {
                self.cover_full_statement(s, TraceArm::Repeat);
                let n = self.expr(count)?;
                let ctr = self.counter_loop("%rep", "0");
                let (cond, b, step, done) = (self.label("repeat.cond"), self.label("repeat.body"), self.label("repeat.next"), self.label("repeat.end"));
                self.start(&cond);
                let (i, c) = (self.t(), self.t());
                self.emit(format!("{} = load i64, ptr {}", i, ctr));
                self.emit(format!("{} = icmp slt i64 {}, {}", c, i, n));
                self.term(format!("br i1 {}, label %{}, label %{}", c, b, done));
                self.start(&b);
                self.lp(&step, &done, body)?;
                self.start(&step);
                self.advance(&ctr, 1, &cond);
                self.start(&done);
            }
            St::While { cond, body } => {
                use crate::core::return_sites::{loop_role, LoopRole};
                if matches!(self.coverage_preview, Some(CoveragePreview::Statement | CoveragePreview::Source)) {
                    if let Some(role) = loop_role(s) {
                        self.cover_full_statement(s, match role {
                            LoopRole::Until => TraceArm::Until,
                            LoopRole::While => TraceArm::While,
                        });
                    }
                }
                let (c_l, b, done) = (self.label("while.cond"), self.label("while.body"), self.label("while.end"));
                self.start(&c_l);
                let c = self.expr(cond)?;
                self.term(format!("br i1 {}, label %{}, label %{}", c, b, done));
                self.start(&b);
                self.lp(&c_l, &done, body)?;
                self.term(format!("br label %{}", c_l));
                self.start(&done);
            }
            St::ForEach { var, items, body, kind } => {
                self.cover_full_statement(s, TraceArm::ForEach);
                let mut it = self.expr(items)?;
                let kind = kind.borrow().clone();
                if kind == "text" {
                    it = self.call("ptr", "pl_letters", &format!("ptr {}", it));
                } else if kind == "map" {
                    it = self.call("ptr", "pl_map_keys", &format!("ptr {}", it));
                }
                let vt = self.ty(var);
                let ctr = self.counter_loop("%each", "0");
                let (cond, b, step, done) = (self.label("each.cond"), self.label("each.body"), self.label("each.next"), self.label("each.end"));
                self.start(&cond);
                let (i, n, c) = (self.t(), self.t(), self.t());
                self.emit(format!("{} = load i64, ptr {}", i, ctr));
                self.emit(format!("{} = call i64 @pl_list_len(ptr {})", n, it));
                self.emit(format!("{} = icmp slt i64 {}, {}", c, i, n));
                self.term(format!("br i1 {}, label %{}, label %{}", c, b, done));
                self.start(&b);
                let pos = self.t();
                self.emit(format!("{} = add i64 {}, 1", pos, i));
                let raw = self.item_at(&it, &i); // i is below the length, checked above
                let v = self.from_slot(raw, &vt);
                self.write_target(var, v, &vt)?;
                self.lp(&step, &done, body)?;
                self.start(&step);
                self.advance(&ctr, 1, &cond);
                self.start(&done);
            }
            St::ForRange { var, start, end, body, down } => {
                self.cover_full_statement(s, TraceArm::ForRange);
                let a = self.expr(start)?;
                let b = self.expr(end)?;
                let ctr = self.counter_loop("%count", &a);
                let stepv = if *down { -1 } else { 1 };
                let (cond, bl, step, done) = (self.label("count.cond"), self.label("count.body"), self.label("count.next"), self.label("count.end"));
                self.start(&cond);
                let (i, c) = (self.t(), self.t());
                self.emit(format!("{} = load i64, ptr {}", i, ctr));
                self.emit(format!("{} = icmp {} i64 {}, {}", c, if *down { "sge" } else { "sle" }, i, b));
                self.term(format!("br i1 {}, label %{}, label %{}", c, bl, done));
                self.start(&bl);
                self.write_target(var, i, &crate::types::int())?;
                self.lp(&step, &done, body)?;
                self.start(&step);
                self.advance(&ctr, stepv, &cond);
                self.start(&done);
            }
            St::If { cond, then, else_ } => {
                let c = self.expr(cond)?;
                let (yes, no, done) = (self.label("if.then"), self.label("if.else"), self.label("if.end"));
                self.term(format!("br i1 {}, label %{}, label %{}", c, yes, no));
                self.start(&yes);
                self.cover_branch(s, true);
                let t = then.borrow().clone();
                self.block(&t)?;
                self.term(format!("br label %{}", done));
                self.start(&no);
                self.cover_branch(s, false);
                let e = else_.borrow().clone().unwrap_or_default();
                self.block(&e)?;
                self.term(format!("br label %{}", done));
                self.start(&done);
            }
            St::Break | St::Continue => {
                let is_break = matches!(s.k, St::Break);
                self.cover_full_statement(s, if is_break { TraceArm::Break } else { TraceArm::Continue });
                let (cont, brk, depth) = self.f.loops.last().cloned().unwrap();
                self.leave_tries(depth);
                let target = if is_break { brk } else { cont };
                self.term(format!("br label %{}", target));
            }
            St::Try { body, .. } if is_as_one(s) => {
                // do the following as one change: keep what the names it can change hold, put it back if it fails
                let snap = self.call("ptr", "pl_snap_new", "");
                let func = self.sig.as_ref().map(|g| g.name.clone()).unwrap_or_default();
                let prog = self.prog.clone();
                let bd = body.borrow().clone();
                let mut kept = Vec::new();
                for v in as_one_names(&bd, &prog, &func) {
                    let t = self.ty(&v);
                    let val = self.expr(&v)?;
                    let slot = self.to_slot(val.clone(), &t);
                    let d = self.desc(&t);
                    self.call("void", "pl_snap_add", &format!("ptr {}, i64 {}, ptr {}", snap, slot, d));
                    kept.push((v, val, t));
                }
                let jb = self.call("ptr", "pl_try_push", "");
                let (r, c) = (self.t(), self.t());
                self.emit(format!("{} = call i32 @_setjmp(ptr {}) returns_twice", r, jb));
                self.emit(format!("{} = icmp eq i32 {}, 0", c, r));
                let (b, failed, done) = (self.label("one.body"), self.label("one.failed"), self.label("one.end"));
                self.term(format!("br i1 {}, label %{}, label %{}", c, b, failed));
                self.start(&b);
                self.f.tries += 1;
                self.block(&bd)?;
                self.f.tries -= 1;
                self.call("void", "pl_try_pop", "");
                self.term(format!("br label %{}", done));
                self.start(&failed);
                self.call("void", "pl_snap_restore", &format!("ptr {}", snap));
                for (v, val, t) in kept {
                    self.write_target(&v, val, &t)?;
                }
                self.call("void", "pl_fail_again", "");
                self.term("unreachable");
                self.start(&done);
            }
            St::Try { body, handler } => {
                self.cover_full_statement(s, TraceArm::Try);
                let jb = self.call("ptr", "pl_try_push", "");
                let (r, c) = (self.t(), self.t());
                self.emit(format!("{} = call i32 @_setjmp(ptr {}) returns_twice", r, jb));
                self.emit(format!("{} = icmp eq i32 {}, 0", c, r));
                let (b, failed, done) = (self.label("try.body"), self.label("try.failed"), self.label("try.end"));
                self.term(format!("br i1 {}, label %{}, label %{}", c, b, failed));
                self.start(&b);
                self.f.tries += 1;
                let bd = body.borrow().clone();
                self.block(&bd)?;
                self.f.tries -= 1;
                self.call("void", "pl_try_pop", "");
                self.term(format!("br label %{}", done));
                self.start(&failed);
                let h = handler.borrow().clone().unwrap_or_default();
                self.block(&h)?;
                self.term(format!("br label %{}", done));
                self.start(&done);
            }
            St::Eval(e) => {
                if let Ex::Builtin(name, _) = &e.k {
                    match name.as_str() {
                        "wait" => self.cover_full_statement(s, TraceArm::Wait),
                        "cancel_pending" => self.cover_full_statement(s, TraceArm::CancelPending),
                        _ => {}
                    }
                }
                self.expr(e)?;
            }
            St::Fail(parts, kind) => {
                self.cover_full_statement(s, TraceArm::Fail);
                let g = self.glued(parts)?;
                if kind.is_empty() {
                    self.call("void", "pl_raise", &format!("ptr {}", g));
                } else {
                    let k = self.string(kind);
                    self.call("void", "pl_raise_kind", &format!("ptr {}, ptr {}", g, k));
                }
                self.term("unreachable");
            }
            St::Exit => {
                self.call("void", "pl_exit", "");
                self.term("unreachable");
            }
            St::Return(e) => {
                if self.coverage_preview.is_some() {
                    if let Some(span) = crate::core::return_sites::lookup(s) {
                        self.cover_point(s, &span, TraceArm::Return);
                    }
                }
                let mut value = None;
                let mut rt = None;
                if let Some(e) = e {
                    let sig = self.sig.clone().unwrap();
                    let r = self.types.ret_type(&sig);
                    let v = self.expr(e)?;
                    let et = self.ty(e);
                    value = Some(self.conv(v, &et, &r));
                    rt = Some(r);
                }
                self.leave_tries(0);
                self.debug_leave();
                match value {
                    None => self.term("ret void"),
                    Some(v) => self.term(format!("ret {} {}", llt(rt.as_ref().unwrap()), v)),
                }
            }
            St::RemoveValue { items, value } => {
                self.cover_full_statement(s, TraceArm::Remove);
                let lst = self.expr(items)?;
                let el = self.ty(items).arg(0).clone();
                let v = self.expr(value)?;
                let vt = self.ty(value);
                let v = self.conv(v, &vt, &el);
                let v = self.to_slot(v, &el);
                let d = self.desc(&el);
                self.call("void", "pl_list_remove_value", &format!("ptr {}, i64 {}, ptr {}", lst, v, d));
            }
            St::RemoveAt { items, index } => {
                self.cover_full_statement(s, TraceArm::Remove);
                let l = self.expr(items)?;
                let i = self.expr(index)?;
                self.call("void", "pl_list_remove_at", &format!("ptr {}, i64 {}", l, i));
            }
            St::RemoveKey { table, key } => {
                self.cover_full_statement(s, TraceArm::Remove);
                let m = self.expr(table)?;
                let k = self.expr(key)?;
                let kt = self.ty(key);
                let k = self.to_slot(k, &kt);
                self.call("void", "pl_map_remove", &format!("ptr {}, i64 {}", m, k));
            }
            St::Sort { items, var, key, descending } => {
                self.cover_full_statement(s, TraceArm::Sort);
                let lst = self.expr(items)?;
                let el = self.ty(items).arg(0).clone();
                match key {
                    None => {
                        let d = self.desc(&el);
                        self.call("void", "pl_list_sort", &format!("ptr {}, ptr {}, i32 {}", lst, d, *descending as i32));
                    }
                    Some(key) => {
                        let (keys, kt) = self.keys_of(&lst, &el, var.as_ref().unwrap(), key)?;
                        let d = self.desc(&kt);
                        self.call("void", "pl_list_sort_by", &format!("ptr {}, ptr {}, ptr {}, i32 {}", lst, keys, d, *descending as i32));
                    }
                }
            }
            St::Reverse(items) => {
                self.cover_full_statement(s, TraceArm::Reverse);
                let l = self.expr(items)?;
                self.call("void", "pl_list_reverse", &format!("ptr {}", l));
            }
            St::Ask { prompt, target } => {
                let pt = self.ty(prompt);
                let mut p = self.expr(prompt)?;
                if pt.name() != "Text" {
                    let s = self.to_slot(p, &pt);
                    let d = self.desc(&pt);
                    p = self.call("ptr", "pl_to_text", &format!("i64 {}, ptr {}", s, d));
                }
                let t = self.ty(target);
                let (func, ret) = match t.name() {
                    "Text" => ("pl_ask_text", "ptr"),
                    "Int" => ("pl_ask_int", "i64"),
                    _ => ("pl_ask_float", "double"),
                };
                let r = self.call(ret, func, &format!("ptr {}", p));
                self.write_target(target, r, &t)?;
            }
            St::CallStmt(c) => {
                self.cover_full_statement(s, TraceArm::Call);
                self.call_fn(c)?;
            }
            St::FuncDef(_) | St::Handler { .. } | St::Persist(_) => {}
        }
        Ok(())
    }

    // ── functions and the module ──

    fn owns_expr(&self, e: &E, owner: Option<&Sig>, targets: &HashMap<String, Sig>) -> bool {
        let t = self.ty(e);
        match &e.k {
            Ex::Num(_) => t.name() == "Int",
            Ex::Text(_) => t.name() == "Text",
            Ex::Var(v) => owner.is_some_and(|owner| t.name() == "Int" && v.scope == "local"
                && v.func == owner.name && owner.params.contains(&v.name)),
            Ex::Bin(op, a, b) => op == "/" && t.name() == "Int"
                && [a, b].iter().all(|e| self.ty(e).name() == "Int" && self.owns_expr(e, owner, targets)),
            Ex::Call { func, args } => {
                let f = func.borrow();
                targets.get(&f.name).is_some_and(|s| std::rc::Rc::ptr_eq(s, &f))
                    && f.returns && matches!(t.name(), "Int" | "Text")
                    && args.len() == f.params.len()
                    && args.iter().zip(self.types.param_types(&f)).all(|(arg, pt)| {
                        pt.name() == "Int" && self.ty(arg).name() == "Int" && self.owns_expr(arg, owner, targets)
                    })
            }
            _ => false,
        }
    }

    fn owned_function(&mut self, sig: &Sig, targets: &HashMap<String, Sig>, linkage: &str) -> Res<Option<(String, UnitAbi, Ownership)>> {
        if self.cpu || self.http_probe || self.debug.is_some() || self.profile_line.is_some() || self.coverage.is_some()
            || self.coverage_preview.is_some() || !sig.returns || sig.dispatch.is_some() {
            return Ok(None);
        }
        {
            let body = sig.body.borrow();
            let [s] = body.as_slice() else { return Ok(None) };
            let St::Return(Some(e)) = &s.k else { return Ok(None) };
            let ret = self.types.ret_type(sig);
            if !matches!(ret.name(), "Int" | "Text") || ret.name() != self.ty(e).name()
                || !self.types.param_types(sig).iter().all(|p| p.name() == "Int")
                || !self.owns_expr(e, Some(sig), targets) {
                return Ok(None);
            }
        }
        self.ownership = Some(Ownership::default());
        let code = self.function_with_linkage(sig, linkage);
        let ownership = self.ownership.take().unwrap();
        let abi = UnitAbi(llt(&self.types.ret_type(sig)), self.types.param_types(sig).iter().map(llt).collect());
        Ok(Some((code?, abi, ownership)))
    }

    fn function(&mut self, sig: &Sig) -> Res<String> {
        self.function_with_linkage(sig, "internal")
    }

    fn function_with_linkage(&mut self, sig: &Sig, linkage: &str) -> Res<String> {
        let params = self.types.param_types(sig);
        let ret = if sig.returns { Some(self.types.ret_type(sig)) } else { None };
        let ps: Vec<String> = sig.params.iter().zip(params.iter()).map(|(n, t)| format!("{} %p.{}", llt(t), san(n))).collect();
        let header = format!(
            "define {} {} @{}({})",
            linkage,
            ret.as_ref().map(llt).unwrap_or("void"),
            self.function_symbol(sig),
            ps.join(", ")
        );
        self.f = Fn::new(header);
        self.f.volatile = walk(&sig.body.borrow()).iter().any(|s| matches!(s.k, St::Try { .. }));
        self.sig = Some((*sig).clone());
        let local_types = self.locals_by_owner.get(&sig.name).cloned().unwrap_or_default();
        for (name, t) in &local_types {
            self.alloca(&format!("%l.{}", san(name)), llt(t));
        }
        for (name, t) in sig.params.iter().zip(params.iter()) {
            self.emit(format!("store {} %p.{}, ptr %l.{}", llt(t), san(name), san(name)));
        }
        for (name, t) in &local_types {
            if !sig.params.contains(name) {
                let z = self.zero(t);
                self.emit(format!("store {} {}, ptr %l.{}", llt(t), z, san(name)));
            }
        }
        self.debug_frame(sig, &local_types);
        let b = sig.body.borrow().clone();
        self.block(&b)?;
        self.debug_leave();
        match &ret {
            None => self.term("ret void"),
            Some(ret) => {
                if let Some(rt) = local_types.get("result") {
                    let r = self.t();
                    self.emit(format!("{} = load {}, ptr %l.result", r, llt(rt)));
                    let v = self.conv(r, rt, ret);
                    self.term(format!("ret {} {}", llt(ret), v));
                } else {
                    let z = self.zero(ret);
                    self.term(format!("ret {} {}", llt(ret), z));
                }
            }
        }
        Ok(self.f.text())
    }

    /// The code of a function value: it gets the value itself (with the copied names) and its arguments.
    fn lambda_function(&mut self, lam: &E) -> Res<String> {
        let (name, params, body, captures) = match &lam.k {
            Ex::Lambda { name, params, body, captures } => (name, params, body, captures),
            _ => unreachable!(),
        };
        let ft = self.ty(lam);
        let ret = ft.arg(0).clone();
        let ps: String = params.iter().enumerate().map(|(k, n)| format!(", {} %p.{}", llt(ft.arg(k + 1)), san(n))).collect();
        let header = format!("define internal {} @plain.{}(ptr %env{})", llt(&ret), san(name), ps);
        self.f = Fn::new(header);
        self.sig = None;
        let local_types = self.locals_by_owner.get(name).cloned().unwrap_or_default();
        for (n, t) in &local_types {
            self.alloca(&format!("%l.{}", san(n)), llt(t));
        }
        for (k, n) in params.iter().enumerate() {
            self.emit(format!("store {} %p.{}, ptr %l.{}", llt(ft.arg(k + 1)), san(n), san(n)));
        }
        let copied: Vec<String> = captures.iter().map(|(inner, _)| inner.var().unwrap().name.clone()).collect();
        for (k, n) in copied.iter().enumerate() {
            let t = local_types[n].clone();
            let (p, v) = (self.t(), self.t());
            self.emit(format!("{} = getelementptr inbounds i64, ptr %env, i64 {}", p, k + 1));
            self.emit(format!("{} = load i64, ptr {}", v, p));
            let got = self.from_slot(v, &t);
            self.emit(format!("store {} {}, ptr %l.{}", llt(&t), got, san(n)));
        }
        for (n, t) in &local_types {
            if !params.contains(n) && !copied.contains(n) {
                let z = self.zero(t);
                self.emit(format!("store {} {}, ptr %l.{}", llt(t), z, san(n)));
            }
        }
        let r = self.expr(body)?;
        let bt = self.ty(body);
        let v = self.conv(r, &bt, &ret);
        self.term(format!("ret {} {}", llt(&ret), v));
        Ok(self.f.text())
    }

    /// Calls a C function with C types, or a Python function with JSON.
    fn foreign_function(&mut self, node: &E) -> String {
        let (name, lang, symbol, library, spec) = match &node.k {
            Ex::Foreign { name, lang, symbol, library, ret, .. } => (name, lang, symbol, library, ret),
            _ => unreachable!(),
        };
        let ft = self.ty(node);
        let ret = ft.arg(0).clone();
        let n = match &node.k {
            Ex::Foreign { params, .. } => params.len(),
            _ => 0,
        };
        let params: Vec<Ty> = (1..=n).map(|k| ft.arg(k).clone()).collect();
        let ps: String = params.iter().enumerate().map(|(k, t)| format!(", {} %p{}", llt(t), k)).collect();
        self.f = Fn::new(format!("define internal {} @plain.{}(ptr %env{})", llt(&ret), san(name), ps));
        self.sig = None;
        if lang == "C" {
            let ctype = |t: &Ty| match t.name() {
                "Int" => "i64",
                "Float" => "double",
                "Text" => "ptr",
                _ => "i32",
            };
            let mut args = Vec::new();
            for (k, t) in params.iter().enumerate() {
                let mut v = format!("%p{}", k);
                if t.name() == "Bool" {
                    let r = self.t();
                    self.emit(format!("{} = zext i1 {} to i32", r, v));
                    v = r;
                }
                args.push(format!("{} {}", ctype(t), v));
            }
            if !DECLS.contains(&format!("@{}(", symbol)) && !self.cdecls.contains_key(symbol) {
                let decl = format!(
                    "declare {} @{}({})",
                    ctype(&ret),
                    symbol,
                    params.iter().map(ctype).collect::<Vec<_>>().join(", ")
                );
                self.cdecls.insert(symbol.clone(), decl);
            }
            if !library.is_empty() && !self.links.contains(library) {
                self.links.push(library.clone());
            }
            let mut r = self.t();
            self.emit(format!("{} = call {} @{}({})", r, ctype(&ret), symbol, args.join(", ")));
            if ret.name() == "Bool" {
                let b = self.t();
                self.emit(format!("{} = icmp ne i32 {}, 0", b, r));
                r = b;
            } else if ret.name() == "Text" {
                r = self.call("ptr", "pl_strdup", &format!("ptr {}", r));
            }
            self.term(format!("ret {} {}", llt(&ret), r));
            return self.f.text();
        }
        let n = params.len();
        self.alloca("%args", &format!("[{} x ptr]", n));
        for (k, t) in params.iter().enumerate() {
            let s = self.to_slot(format!("%p{}", k), t);
            let d = self.desc(t);
            let j = self.call("ptr", "pl_to_json", &format!("i64 {}, ptr {}", s, d));
            let g = self.t();
            self.emit(format!("{} = getelementptr inbounds [{} x ptr], ptr %args, i64 0, i64 {}", g, n, k));
            self.emit(format!("store ptr {}, ptr {}", j, g));
        }
        let sym = self.string(symbol);
        let d = self.desc(&ret);
        let want = self.string(&spec_phrase(spec));
        let slot = self.call("i64", "pl_py_call", &format!("ptr {}, i32 {}, ptr %args, ptr {}, ptr {}", sym, n, d, want));
        let v = self.from_slot(slot, &ret);
        self.term(format!("ret {} {}", llt(&ret), v));
        self.f.text()
    }

    /// Background work, as the runtime calls it from its thread: the result as a slot.
    fn job_function(&mut self, lam: &E) -> String {
        let Ex::Lambda { name, .. } = &lam.k else { unreachable!() };
        if self.scalar_resume_probe && self.profile_line.is_none() && !self.cpu
            && self.debug.is_none() && self.coverage.is_none() && self.coverage_preview.is_none()
            && !self.timers.contains_key(name) && !is_web(&self.prog) && !is_bot(&self.prog)
        {
            if let Some(shape) = scalar_tail_shape::check(lam, self.types, &self.timers) {
                return self.scalar_job_function(name, shape);
            }
        }
        let name = san(name);
        let ret = self.ty(lam).arg(0).clone();
        self.f = Fn::new(format!("define internal i64 @plain.{}.job(ptr %env)", name));
        let r = self.t();
        self.emit(format!("{} = call {} @plain.{}(ptr %env)", r, llt(&ret), name));
        let out = self.to_slot(r, &ret);
        self.term(format!("ret i64 {}", out));
        self.f.text()
    }

    fn scalar_job_function(&mut self, name: &str, shape: scalar_tail_shape::Shape) -> String {
        if !self.cdecls.contains_key("pl_scalar_tail") {
            self.cdecls.insert("pl_scalar_tail".into(),
                "declare i64 @pl_scalar_tail(ptr, ptr, i64, i32, i32)".into());
            self.extra.push("define internal i64 @plain.scalar_finish(i64 %value, i64 %live) {\n  %sum = add i64 %value, %live\n  ret i64 %sum\n}".into());
        }
        let scalar_tail_shape::Shape { leaf, start, end, delay } = shape;
        let args = format!("ptr @plain.{leaf}, ptr @plain.scalar_finish, i64 %live, i32 {start}, i32 {end}");
        let call = if let Some(ms) = delay {
            self.cdecls.insert("pl_scalar_timer_tail".into(),
                "declare i64 @pl_scalar_timer_tail(ptr, ptr, i64, i32, i32, i64)".into());
            format!("@pl_scalar_timer_tail({args}, i64 {ms})")
        } else {
            format!("@pl_scalar_tail({args})")
        };
        format!("define internal i64 @plain.{}.job(ptr %env) {{\n  %capture = getelementptr inbounds i64, ptr %env, i64 1\n  %live = load i64, ptr %capture\n  %result = call i64 {call}\n  ret i64 %result\n}}", san(name))
    }

    /// The work for one item, as the runtime calls it from a thread: the item and the result as slots.
    fn slot_function(&mut self, lam: &E) -> String {
        let name = match &lam.k {
            Ex::Lambda { name, .. } => san(name),
            _ => unreachable!(),
        };
        let ft = self.ty(lam);
        let (ret, pt) = (ft.arg(0).clone(), ft.arg(1).clone());
        self.f = Fn::new(format!("define internal i64 @plain.{}.slot(ptr %env, i64 %item)", name));
        let v = self.from_slot("%item".into(), &pt);
        let r = self.t();
        self.emit(format!("{} = call {} @plain.{}(ptr %env, {} {})", r, llt(&ret), name, llt(&pt), v));
        let out = self.to_slot(r, &ret);
        self.term(format!("ret i64 {}", out));
        self.f.text()
    }

    fn owned_entry(&mut self, targets: &HashMap<String, Sig>) -> Res<Option<(String, UnitAbi, Ownership)>> {
        if !self.globals.is_empty() || !self.users.is_empty() || !self.types.settings.is_empty()
            || self.types.kinds().values().any(|k| k.name != "moment" || k.line != 0 || !k.file.is_empty())
            || self.cpu || self.profile_line.is_some() || self.debug.is_some()
            || self.coverage.is_some() || self.coverage_preview.is_some() || self.scalar_resume_probe || self.http_probe {
            return Ok(None);
        }
        for s in &self.prog {
            match &s.k {
                St::FuncDef(_) => (),
                St::Print(parts) if parts.iter().all(|e| self.owns_expr(e, None, targets)) => (),
                _ => return Ok(None),
            }
        }
        self.ownership = Some(Ownership::default());
        let code = self.main();
        let ownership = self.ownership.take().unwrap();
        if !self.cdecls.is_empty() || !self.links.is_empty() { return Ok(None); }
        Ok(Some((code?, UnitAbi("i32", vec!["i32", "ptr"]), ownership)))
    }

    fn main(&mut self) -> Res<String> {
        self.f = Fn::new("define i32 @main(i32 %argc, ptr %argv)".into());
        let top: Vec<S> = self.prog.iter().filter(|s| !matches!(s.k, St::FuncDef(_))).cloned().collect();
        self.f.volatile = walk(&top).iter().any(|s| matches!(s.k, St::Try { .. })) || is_web(&self.prog);
        self.sig = None;
        if let Some(record) = self.ownership.as_mut() {
            record.runtime.insert("pl_init", RuntimeOwner::Function(UnitAbi("void", vec!["i32", "ptr"])));
            record.runtime.insert("pl_file", RuntimeOwner::Tls("ptr"));
        }
        self.emit("call void @pl_init(i32 %argc, ptr %argv)");
        if self.cpu {
            self.emit("call void @pl_cpu_start()");
        }
        let kinds: Vec<Kind> = self.types.kinds().values().cloned().collect();
        if !kinds.is_empty() {
            let mut rows = Vec::new();
            for k in &kinds {
                let fields = self.types.kind_fields(k);
                let mut names = Vec::new();
                for (f, _) in &fields {
                    names.push(format!("ptr {}", self.string(&k.field_display[f])));
                }
                let mut descs = Vec::new();
                for (_, t) in &fields {
                    descs.push(format!("ptr {}", self.desc(t)));
                }
                let id = k.id.get();
                self.extra.push(format!("@pl.kind{}.fields = private constant [{} x ptr] [{}]", id, fields.len(), names.join(", ")));
                self.extra.push(format!("@pl.kind{}.descs = private constant [{} x ptr] [{}]", id, fields.len(), descs.join(", ")));
                let name = self.string(&k.name);
                let parent: i64 = if k.parent.is_empty() { -1 } else { self.types.kinds()[&k.parent].id.get() as i64 };
                rows.push(format!(
                    "{{ptr, i32, ptr, ptr, i32}} {{ptr {}, i32 {}, ptr @pl.kind{}.fields, ptr @pl.kind{}.descs, i32 {}}}",
                    name,
                    fields.len(),
                    id,
                    id,
                    parent
                ));
            }
            self.extra.push(format!("@pl.kinds = private constant [{} x {{ptr, i32, ptr, ptr, i32}}] [{}]", rows.len(), rows.join(", ")));
            if let Some(record) = self.ownership.as_mut() {
                record.runtime.insert("pl_register_kinds", RuntimeOwner::Function(UnitAbi("void", vec!["ptr", "i32"])));
            }
            self.emit(format!("call void @pl_register_kinds(ptr @pl.kinds, i32 {})", rows.len()));
        }
        let fname = self.string(&basename(&self.file));
        self.emit(format!("store ptr {}, ptr @pl_file", fname));
        if self.debug.is_none() {
            self.check_settings();
        }
        for (name, _, t) in self.globals.clone() {
            let local = self.main_locals.contains(&name);
            let place = if local { format!("%m.{}", san(&name)) } else { format!("@g.{}", san(&name)) };
            if local {
                self.alloca(&place, llt(&t));
            }
            let z = self.zero(&t);
            self.emit(format!("store {} {}, ptr {}", llt(&t), z, place));
        }
        if self.debug.is_some() {
            self.debug_setup();
            self.check_settings();
        }
        let setup: Vec<S> = self.prog.iter().filter(|s| !matches!(s.k, St::Handler { .. } | St::FuncDef(_))).cloned().collect();
        if let Some(db) = shared_database(&self.prog)? {
            self.cdecls.insert("pl_shared_bootstrap".into(), "declare void @pl_shared_bootstrap(ptr)".into());
            let db = self.string(&db);
            self.call("void", "pl_shared_bootstrap", &format!("ptr {}", db));
        }
        self.block(&setup)?;
        let handlers: Vec<S> = self.prog.iter().filter(|s| matches!(s.k, St::Handler { .. }) && !is_job(s)).cloned().collect();
        if !handlers.is_empty() {
            self.bot_loop(&handlers)?;
        }
        if self.debug.is_some() {
            self.call("void", "pl_debug_end", "");
        }
        self.term("ret i32 0");
        Ok(self.f.text())
    }

    fn check_settings(&mut self) {
        if self.types.settings.is_empty() { return; }
        let names: Vec<_> = self.types.settings.iter().map(|name| format!("ptr {}", self.string(name))).collect();
        let count = names.len();
        self.extra.push(format!("@pl.settings = private constant [{} x ptr] [{}]", count, names.join(", ")));
        self.emit(format!("call void @pl_check_settings(ptr @pl.settings, i32 {})", count));
    }

    /// A site: rule threads work on requests (runtime/web.c), job threads on the schedule; main waits.
    fn web_loop(&mut self, _handlers: &[S]) -> Res<()> {
        let jobs: Vec<S> = self.prog.iter().filter(|s| is_job(s)).cloned().collect();
        for (k, job) in jobs.iter().enumerate() {
            if let St::Handler { cond, .. } = &job.k {
                let (every, at, weekday) = job_timing(cond);
                self.emit(format!("call void @pl_schedule(i64 {}, i32 {}, i32 {}, ptr @pl.every.{})", every, at, weekday, k));
            }
        }
        if std::env::var("PLAIN_EXPERIMENTAL_OIDC").as_deref() == Ok("1") {
            let source = self.string(include_str!("../../runtime/oidc_worker.py"));
            let slots = format!("ptr {}, i32 {}, i32 {}", source, self.users["their.email"], self.users["their.role"]);
            self.cdecls.insert("pl_enable_oidc".into(), "declare void @pl_enable_oidc(ptr, i32, i32)".into());
            self.call("void", "pl_enable_oidc", &slots);
        }
        if std::env::var("PLAIN_PRIVATE_MFA_REFRESH").as_deref() == Ok("1") {
            self.cdecls.insert("pl_mfa_enable".into(), "declare void @pl_mfa_enable()".into());
            self.call("void", "pl_mfa_enable", "");
        }
        self.emit("call void @pl_web_serve(ptr @pl.rules)".to_string());
        Ok(())
    }

    /// every 5 minutes, …: what a job thread runs (runtime/web.c takes the lock and reports a failure).
    fn every_function(&mut self, k: usize, job: &S) -> Res<String> {
        self.f = Fn::new(format!("define internal void @pl.every.{}()", k));
        let body = match &job.k {
            St::Handler { body, .. } => body.borrow().clone(),
            _ => unreachable!(),
        };
        self.f.volatile = walk(&body).iter().any(|s| matches!(s.k, St::Try { .. }));
        self.sig = None;
        self.emit(format!("store i32 {}, ptr @pl_line", job.line));
        self.block(&body)?;
        self.term("ret void");
        Ok(self.f.text())
    }

    /// A site's rules, as each rule thread calls them for its request: the first rule that matches runs, after taking
    /// the lock for what it may change (core::rule_kinds). A failing rule gives 500 (runtime/web.c).
    fn rules_function(&mut self, handlers: &[S]) -> Res<String> {
        self.f = Fn::new("define internal void @pl.rules()".into());
        let bodies: Vec<S> = handlers
            .iter()
            .flat_map(|h| match &h.k {
                St::Handler { body, .. } => body.borrow().clone(),
                _ => vec![],
            })
            .collect();
        self.f.volatile = walk(&bodies).iter().any(|s| matches!(s.k, St::Try { .. }));
        self.sig = None;
        for (name, _, t) in self.temps.clone() {
            let ty = llt(&t);
            self.alloca(&format!("%r.{}", san(&name)), &ty);
            let z = self.zero(&t);
            self.emit(format!("store {} {}, ptr %r.{}", ty, z, san(&name)));
        }
        for (h, kind) in handlers.iter().zip(self.kinds.clone()) {
            // the first rule that matches wins
            self.emit(format!("store i32 {}, ptr @pl_line", h.line));
            let (cond, body) = match &h.k {
                St::Handler { cond, body } => (cond, body.borrow().clone()),
                _ => unreachable!(),
            };
            let c = self.expr(cond)?;
            let (b, nxt) = (self.label("rule.body"), self.label("rule"));
            self.term(format!("br i1 {}, label %{}, label %{}", c, b, nxt));
            self.start(&b);
            self.call("void", "pl_rules_lock", &format!("i32 {}", kind));
            self.block(&body)?;
            self.term("ret void");
            self.start(&nxt);
        }
        self.term("ret void");
        Ok(self.f.text())
    }

    fn bot_loop(&mut self, handlers: &[S]) -> Res<()> {
        let users = self.types.variables("user");
        let mut names = Vec::new();
        let mut descs = Vec::new();
        for (name, _, _) in &users {
            names.push(format!("ptr {}", self.string(&name["their.".len()..])));
        }
        for (_, _, t) in &users {
            descs.push(format!("ptr {}", self.desc(t)));
        }
        self.extra.push(format!("@pl.user_names = private constant [{} x ptr] [{}]", names.len(), names.join(", ")));
        self.extra.push(format!("@pl.user_descs = private constant [{} x ptr] [{}]", descs.len(), descs.join(", ")));
        let web = is_web(&self.prog);
        self.emit(format!(
            "call void @pl_{}_start(i32 {}, ptr @pl.user_names, ptr @pl.user_descs)",
            if web { "web" } else { "bot" },
            descs.len()
        ));
        let persist = self.prog.iter().find(|s| matches!(s.k, St::Persist(_))).cloned();
        if let Some(p) = persist {
            let mut rows = Vec::new();
            let stored = if shared_database(&self.prog)?.is_some() { vec![] } else { stored_lists(&self.prog) };
            for (name, _, t) in self.globals.clone() {
                if stored.contains(&name) || self.temp_names.contains(&name) {
                    continue;
                }
                let s = self.string(&name);
                let d = self.desc(&t);
                rows.push(format!("{{ptr, ptr, ptr}} {{ptr {}, ptr {}, ptr @g.{}}}", s, d, san(&name)));
            }
            self.extra.push(format!("@pl.persist = private constant [{} x {{ptr, ptr, ptr}}] [{}]", rows.len(), rows.join(", ")));
            let path = match &p.k {
                St::Persist(e) => self.expr(e)?,
                _ => unreachable!(),
            };
            self.emit(format!("call void @pl_persist(ptr {}, ptr @pl.persist, i32 {})", path, rows.len()));
        }
        if web {
            let f = if handlers[0].file.is_empty() { self.file.clone() } else { handlers[0].file.clone() };
            let f = if f.is_empty() { "site".to_string() } else { f };
            let b = basename(&f);
            let app = match b.rfind('.') {
                Some(i) if i > 0 => b[..i].to_string(),
                _ => b,
            };
            let s = self.string(&app);
            self.emit(format!("call void @pl_web_name(ptr {})", s));
            return self.web_loop(handlers);
        }
        let (poll, stop) = (self.label("bot.poll"), self.label("bot.stop"));
        self.start(&poll);
        let got = self.truthy("pl_bot_next", "");
        let first = self.label("rule");
        self.term(format!("br i1 {}, label %{}, label %{}", got, first, stop));
        self.start(&first);
        for h in handlers {
            // the first rule that matches wins
            self.emit(format!("store i32 {}, ptr @pl_line", h.line));
            let (cond, body) = match &h.k {
                St::Handler { cond, body } => (cond, body.borrow().clone()),
                _ => unreachable!(),
            };
            let c = self.expr(cond)?;
            let (b, nxt) = (self.label("rule.body"), self.label("rule"));
            self.term(format!("br i1 {}, label %{}, label %{}", c, b, nxt));
            self.start(&b);
            self.block(&body)?;
            self.term(format!("br label %{}", poll));
            self.start(&nxt);
        }
        self.term(format!("br label %{}", poll));
        self.start(&stop);
        Ok(())
    }

    fn module(&mut self) -> Res<String> {
        if std::env::var("PLAIN_EXPERIMENTAL_OIDC").as_deref() == Ok("1")
            && (!cfg!(target_os = "linux") || !is_web(&self.prog)
                || !self.prog.iter().any(|s| matches!(s.k, St::Handler { .. }) && &*s.file == "accounts.eng")
                || !self.users.contains_key("their.email") || !self.users.contains_key("their.role")) {
            return Err(EngError::new("The OIDC preview needs a native Linux app with accounts.", 0, &self.file));
        }
        if std::env::var("PLAIN_EXPERIMENTAL_OIDC").as_deref() == Ok("1")
            && walk(&self.prog).iter().any(|s| matches!(s.k, St::Persist(_))) {
            return Err(EngError::new("The OIDC preview does not support remember everything.", 0, &self.file));
        }
        if self.cpu_physical_probe {
            assert!(self.cpu, "physical probe requires CPU hooks");
            self.cdecls.insert("pl_probe_wait".into(), "declare void @pl_probe_wait(double)".into());
        }
        if self.timer_enabled && self.debug.is_none() && !self.cpu
            && self.profile_line.is_none() && self.coverage.is_none() {
            for lam in background_lambdas(&self.prog) {
                if let (Ex::Lambda { name, .. }, Some(ms)) = (&lam.k, timer_shape::delay(&lam, self.types)) {
                    self.timers.insert(name.clone(), ms);
                }
            }
        }
        if self.nested_cancel.is_some() {
            let candidates: Vec<_> = background_lambdas(&self.prog).into_iter().filter(|lam| {
                matches!(&lam.k, Ex::Lambda { name,.. } if !self.timers.contains_key(name))
                    && scalar_tail_shape::check(lam,self.types,&self.timers).is_some_and(|shape| shape.delay.is_some())
            }).collect();
            let candidate = match candidates.as_slice() {
                [candidate] if self.prog.iter().filter(|s| matches!(&s.k,
                    St::Assign { target,expr } if target.var().is_some_and(|v|v.scope=="global")
                    && matches!(&expr.k, Ex::Background(lam) if std::rc::Rc::ptr_eq(lam,candidate)))).count()==1 => candidate,
                _ => return Err(EngError::new("Private timer cancellation needs exactly one direct nested timer parent.",0,&self.file)),
            };
            if let Ex::Lambda { name,.. } = &candidate.k { self.nested_cancel_name=Some(name.clone()); }
        }
        if self.deadline_ms.is_some() {
            let eligible: Vec<_> = background_lambdas(&self.prog).into_iter()
                .filter_map(|lam| timer_shape::budget(&lam,self.types).map(|(a,b)|(lam,a,b))).collect();
            let [(candidate,first,second)] = eligible.as_slice() else {
                return Err(EngError::new("The deadline preview needs exactly one direct two-wait background task.",0,&self.file));
            };
            if self.prog.iter().filter(|s| matches!(&s.k,
                     St::Assign { target, expr } if target.var().is_some_and(|v|v.scope=="global")
                        && matches!(&expr.k, Ex::Background(lam) if std::rc::Rc::ptr_eq(lam,candidate)))).count()!=1 {
                return Err(EngError::new("The deadline preview needs exactly one direct two-wait background task.",0,&self.file));
            }
            self.deadline_shape=Some((candidate.clone(),*first,*second));
        }
        let mut fns = Vec::new();
        for s in self.prog.clone() {
            if let St::FuncDef(sig) = &s.k {
                fns.push(self.function(sig)?);
            }
        }
        for lam in lambdas_in(&self.prog.clone()) {
            fns.push(self.lambda_function(&lam)?);
        }
        for lam in parallel_lambdas(&self.prog.clone()) {
            fns.push(self.slot_function(&lam));
        }
        for lam in background_lambdas(&self.prog.clone()) {
            fns.push(self.job_function(&lam));
            let Ex::Lambda { name, .. } = &lam.k else { unreachable!() };
            if self.timers.contains_key(name) {
                fns.push(format!("define internal i64 @plain.{}.timer_capture(ptr %env) {{\n  %slot = getelementptr inbounds i64, ptr %env, i64 1\n  %value = load i64, ptr %slot\n  ret i64 %value\n}}", san(name)));
            }
        }
        for node in foreign_in(&self.prog.clone()) {
            fns.push(self.foreign_function(&node));
        }
        let main = self.main()?;
        if is_web(&self.prog) {
            let handlers: Vec<S> = self.prog.iter().filter(|s| matches!(s.k, St::Handler { .. }) && !is_job(s)).cloned().collect();
            fns.push(self.rules_function(&handlers)?);
            let jobs: Vec<S> = self.prog.iter().filter(|s| is_job(s)).cloned().collect();
            for (k, job) in jobs.iter().enumerate() {
                fns.push(self.every_function(k, job)?);
            }
        }
        let mut out = vec!["; generated by engc from Plain source; link with runtime/*.c and -lgc".to_string()];
        out.extend(self.links.iter().map(|l| format!("; plain-link: {}", l)));
        out.push(String::new());
        for (name, _, t) in &self.globals {
            if self.main_locals.contains(name) {
                continue;
            }
            let init = match t.name() {
                n if n.starts_with("Money:") => "0",
                "Int" => "0",
                "Float" => "0.0",
                "Bool" => "false",
                _ => "null",
            };
            out.push(format!("@g.{} = internal global {} {}", san(name), llt(t), init));
        }
        if let Some((_, points)) = &self.coverage {
            out.extend((0..points.len()).map(|id| format!("@pl.coverage.{id} = internal global i8 0")));
        }
        for (s, g) in &self.strings {
            let mut data = s.as_bytes().to_vec();
            data.push(0);
            let enc: String = data
                .iter()
                .map(|&b| if (32..127).contains(&b) && b != b'"' && b != b'\\' { (b as char).to_string() } else { format!("\\{:02X}", b) })
                .collect();
            out.push(format!("{} = private unnamed_addr constant [{} x i8] c\"{}\"", g, data.len(), enc));
        }
        out.extend(self.extra.iter().cloned());
        if self.cpu {
            out.push("declare void @pl_cpu_start()".into());
            out.push("declare void @pl_cpu_at(ptr, i32, ptr, i32)".into());
        }
        let main = if self.cpu_physical_probe {
            let mut main = main;
            let mut addrs = Vec::new();
            let mut labels = Vec::new();
            for (i, body) in fns.iter_mut().chain(std::iter::once(&mut main)).enumerate() {
                let (header, rest) = body.split_once(" {").expect("generated function header");
                let name = header.split_once('@').unwrap().1.split_once('(').unwrap().0;
                let label = format!("@pl.probe.name.{i}");
                out.push(format!("{label} = private constant [{} x i8] c\"{name}\\00\"", name.len()+1));
                addrs.push(format!("ptr @{name}"));
                labels.push(format!("ptr {label}"));
                *body = format!(r#"{header} noinline optnone uwtable "disable-tail-calls"="true" {{{rest}"#);
            }
            let n = addrs.len();
            out.push(format!("@pl_probe_count = constant i64 {n}"));
            out.push(format!("@pl_probe_addrs = constant [{n} x ptr] [{}]", addrs.join(", ")));
            out.push(format!("@pl_probe_names = constant [{n} x ptr] [{}]", labels.join(", ")));
            main
        } else { main };
        out.push(String::new());
        if !self.timers.is_empty() {
            out.push("declare ptr @pl_job_start_timer(ptr, ptr, ptr, i64)".into());
        }
        out.push(DECLS.trim_end_matches('\n').to_string());
        if self.debug.is_some() {
            out.extend(["declare void @pl_debug_begin(ptr, i32, ptr, i32)",
                        "declare void @pl_debug_enter(ptr, ptr, i32)",
                        "declare void @pl_debug_leave()",
                        "declare void @pl_debug_at(i32, ptr, i32, ptr)",
                        "declare void @pl_debug_end()"].map(String::from));
        }
        out.extend(self.cdecls.values().cloned());
        out.push(String::new());
        out.extend(fns);
        out.push(main);
        out.push(String::new());
        out.push("!0 = !{!\"branch_weights\", i32 2000, i32 1}".into());
        out.push(String::new());
        Ok(out.join("\n"))
    }
}

/// The function values of work done at the same time, in a fixed order.
fn parallel_lambdas(prog: &[S]) -> Vec<E> {
    let mut out: Vec<E> = Vec::new();
    let mut seen = HashSet::new();
    for s in walk(prog) {
        for top in stmt_exprs(&s) {
            let mut all = Vec::new();
            walk_expr(&top, &mut all);
            for e in all {
                if let Ex::Parallel { value, keep, .. } = &e.k {
                    for l in [value, keep].into_iter().flatten() {
                        if let Ex::Lambda { name, .. } = &l.k {
                            if seen.insert(name.clone()) {
                                out.push(l.clone());
                            }
                        }
                    }
                }
            }
        }
    }
    out
}

/// The exact value of a decimal as Python writes it ("0.1", "1e-05", "1.5e+17"), in lowest terms, if it fits.
fn exact_of(text: &str) -> Option<(i64, i64)> {
    let (mant, exp) = match text.split_once('e') {
        Some((m, e)) => (m, e.parse::<i32>().ok()?),
        None => (text, 0),
    };
    let neg = mant.starts_with('-');
    let mant = mant.trim_start_matches('-');
    let (whole, frac) = mant.split_once('.').unwrap_or((mant, ""));
    let mut num: i128 = format!("{}{}", whole, frac).parse().ok()?;
    let mut den: i128 = 1;
    let shift = exp - frac.len() as i32;
    for _ in 0..shift.max(0) {
        num = num.checked_mul(10)?;
    }
    for _ in 0..(-shift).max(0) {
        den = den.checked_mul(10)?;
    }
    let (mut a, mut b) = (num, den);
    while b != 0 {
        let t = a % b;
        a = b;
        b = t;
    }
    if a > 1 {
        num /= a;
        den /= a;
    }
    if neg {
        num = -num;
    }
    if num.abs() >= 1i128 << 63 || den >= 1i128 << 63 {
        return None;
    }
    Some((num as i64, den as i64))
}

/// The function values of background work, in a fixed order.
fn background_lambdas(prog: &[S]) -> Vec<E> {
    let mut out: Vec<E> = Vec::new();
    let mut seen = HashSet::new();
    for s in walk(prog) {
        for top in stmt_exprs(&s) {
            let mut all = Vec::new();
            walk_expr(&top, &mut all);
            for e in all {
                if let Ex::Background(work) = &e.k {
                    if let Ex::Lambda { name, .. } = &work.k {
                        if seen.insert(name.clone()) {
                            out.push(work.clone());
                        }
                    }
                }
            }
        }
    }
    out
}

const SCALAR_PREVIEW_ENV: &str = "PLAIN_EXPERIMENTAL_SCALAR_STEPS";

const NESTED_CANCEL_ENV: &str = "PLAIN_EXPERIMENTAL_NESTED_CANCEL";

fn nested_cancel_mode(file: &str) -> Res<Option<NestedCancel>> {
    match std::env::var(NESTED_CANCEL_ENV).as_deref() {
        Ok("parent-only") => Ok(Some(NestedCancel::ParentOnly)),
        Ok("propagate") => Ok(Some(NestedCancel::Propagate)),
        Ok("0") | Err(std::env::VarError::NotPresent) => Ok(None),
        _ => Err(EngError::new(format!("{NESTED_CANCEL_ENV} must be 0, parent-only, or propagate."),0,file)),
    }
}

fn configure_nested_cancel(gen: &mut Gen<'_>, prog: &[S], file: &str) -> Res<()> {
    gen.nested_cancel = nested_cancel_mode(file)?;
    if gen.nested_cancel.is_some() {
        if !(gen.scalar_resume_probe && gen.timer_enabled) {
            return Err(EngError::new("Nested cancellation preview needs both scalar steps and timer previews.",0,file));
        }
        cancel_effect::check(prog,file)?;
    }
    Ok(())
}

fn scalar_preview(prog: &[S], file: &str, unsupported: bool) -> Res<bool> {
    let enabled = match std::env::var(SCALAR_PREVIEW_ENV).as_deref() {
        Ok("1") => true,
        Ok("0") | Err(std::env::VarError::NotPresent) => false,
        _ => return Err(EngError::new(format!("{SCALAR_PREVIEW_ENV} must be 0 or 1."), 0, file)),
    };
    if nested_cancel_mode(file)?.is_some() && !enabled {
        return Err(EngError::new("Nested cancellation preview needs both scalar steps and timer previews.",0,file));
    }
    if enabled && (unsupported || !cfg!(target_os = "linux") || is_web(prog) || is_bot(prog)) {
        return Err(EngError::new("Scalar steps preview requires an uninstrumented native Linux console build.", 0, file));
    }
    Ok(enabled)
}

fn configure_deadline(gen: &mut Gen<'_>, prog: &[S], file: &str, unsupported: bool) -> Res<()> {
    let raw = match std::env::var("PLAIN_EXPERIMENTAL_TASK_TIMEOUT_MS") {
        Ok(raw) => raw,
        Err(std::env::VarError::NotPresent) => return Ok(()),
        _ => return Err(EngError::new("The deadline preview timeout is a whole number from 1 to 60000 milliseconds.",0,file)),
    };
    let ms = raw.parse::<i64>().ok().filter(|x| (1..=60_000).contains(x));
    if raw.len()>5 || !raw.bytes().all(|b|b.is_ascii_digit()) || ms.is_none() {
        return Err(EngError::new("The deadline preview timeout is a whole number from 1 to 60000 milliseconds.",0,file));
    }
    if unsupported || !gen.timer_enabled || gen.scalar_resume_probe || gen.nested_cancel.is_some() {
        return Err(EngError::new("The deadline preview requires a native Linux timer build without other task previews.",0,file));
    }
    if gen.http_probe {
        return Err(EngError::new("Task deadline and HTTP previews cannot be combined.", 0, file));
    }
    cancel_effect::check(prog,file)?;
    gen.deadline_ms=ms;
    Ok(())
}

pub fn emit(prog: &[S], types: &Types, file: &str) -> Res<String> {
    let mut gen = Gen::new(prog, types, file);
    let list_profile = std::env::var_os("PLAIN_LIST_PROFILE_LINE").is_some_and(|p| !p.is_empty());
    gen.scalar_resume_probe = scalar_preview(prog, file, list_profile)?;
    configure_nested_cancel(&mut gen,prog,file)?;
    configure_deadline(&mut gen,prog,file,list_profile)?;
    gen.module()
}

#[cfg(test)]
pub(crate) fn verify_owned_fixture(prog: &[S], types: &Types, file: &str, expected_leaf: &str) -> Res<()> {
    let targets: HashMap<String, Sig> = prog.iter().filter_map(|s| match &s.k {
        St::FuncDef(sig) => Some((sig.name.clone(), sig.clone())), _ => None,
    }).collect();
    let leaf = targets.values().find(|s| s.name.starts_with("score_")).unwrap();
    let caller = targets.values().find(|s| s.name.starts_with("total_")).unwrap();
    let whole = emit(prog, types, file)?;
    let mut g = Gen::new(prog, types, file);
    let (body, abi, owner) = g.owned_function(leaf, &targets, "internal")?.unwrap();
    assert_eq!(body, Gen::new(prog, types, file).function(leaf)?);
    assert_eq!(owner.runtime["pl_div"], RuntimeOwner::Function(UnitAbi("i64", vec!["i64", "i64"])));
    assert_eq!(owner.runtime["pl_file"], RuntimeOwner::Tls("ptr"));
    assert!(owner.strings.values().any(|s| s == expected_leaf));
    let (_, _, caller_owner) = g.owned_function(caller, &targets, "internal")?.unwrap();
    assert_eq!(caller_owner.imports[&format!("plain.{}", leaf.name)], abi);
    assert_eq!(whole, emit(prog, types, file)?);
    Ok(())
}


pub(crate) fn emit_private_fixture(prog: &[S], types: &Types, file: &str) -> Res<String> {
    let mut g=Gen::new(prog,types,file);
    g.private_fixture=true;
    g.http_probe=false;
    Ok(g.module()? + "\ndeclare ptr @pl_test_notes_rows()\ndeclare i64 @pl_test_notes_keep(ptr)\ndeclare ptr @pl_test_state_read()\ndeclare void @pl_test_state_write(ptr)\n")
}

// ───────────── building ─────────────

fn which(tool: &str) -> bool {
    std::env::var_os("PATH").is_some_and(|p| std::env::split_paths(&p).any(|d| d.join(tool).is_file()))
}

fn hash(parts: &[&str]) -> String {
    let mut h: u64 = 0xcbf29ce484222325;
    for p in parts {
        for b in p.bytes().chain(std::iter::once(0)) {
            h ^= b as u64;
            h = h.wrapping_mul(0x100000001b3);
        }
    }
    format!("{:016x}", h)
}

/// The C compiler and the garbage collector a native build uses. A release of plain carries its own next to the
/// plain command (lib/plain/zig: Zig's C compiler and linker with the C library of each platform; lib/plain/gc: the
/// Boehm GC built for it), so building programs needs nothing else on the computer. Without them (plain built from
/// the source) it is the computer's clang and libgc.
struct Toolchain {
    cc: Vec<String>,
    gc: Option<PathBuf>, // the folder with include/gc.h and lib/libgc.a
}

impl Toolchain {
    fn find() -> Toolchain {
        let home = std::env::var_os("PLAIN_HOME").filter(|p| !p.is_empty()).map(|p| {
            let root = PathBuf::from(p);
            let bundled = root.join("lib/plain");
            if bundled.is_dir() { bundled } else { root }
        }).or_else(|| {
            let exe = std::env::current_exe().ok()?.canonicalize().ok()?;
            Some(exe.parent()?.parent()?.join("lib").join("plain"))
        });
        if let Some(home) = home {
            let zig = home.join("zig").join(if cfg!(windows) { "zig.exe" } else { "zig" });
            let gc = home.join("gc");
            if zig.is_file() && gc.join("lib").join("libgc.a").is_file() {
                let mut cc = vec![zig.to_string_lossy().to_string(), "cc".into()];
                if cfg!(target_os = "macos") {
                    // Named, not native: Zig then links with the macOS libraries it carries and never looks for
                    // Xcode's, so a Mac without Xcode builds programs too.
                    cc.extend(["-target".into(), format!("{}-macos", std::env::consts::ARCH)]);
                }
                return Toolchain { cc, gc: Some(gc) };
            }
        }
        Toolchain { cc: vec!["clang".into()], gc: None }
    }

    fn command(&self) -> Command {
        let mut c = Command::new(&self.cc[0]);
        c.args(&self.cc[1..]);
        if let Some(gc) = &self.gc {
            c.arg("-I").arg(gc.join("include")).arg("-Wno-unused-command-line-argument");
        }
        c
    }

    /// What tells cached runtimes of different toolchains apart.
    fn key(&self) -> String {
        format!("{} {} {}", env!("CARGO_PKG_VERSION"), self.cc.join(" "), self.gc.as_ref().map(|g| g.to_string_lossy().to_string()).unwrap_or_default())
    }
}

fn run(cmd: &mut Command) -> Res<()> {
    let status = cmd.status().map_err(|e| {
        if e.kind() == std::io::ErrorKind::NotFound {
            EngError::new(
                "Building a program needs a C compiler, and I can't find one. Install a Plain release with its bundled toolchain, or install clang and the Boehm GC (on Ubuntu or Debian: sudo apt install clang libgc-dev; on macOS: xcode-select --install and brew install bdw-gc).",
                0,
                "",
            )
        } else {
            EngError::new(format!("I couldn't run {:?}: {}", cmd.get_program(), e), 0, "")
        }
    })?;
    if !status.success() {
        return Err(EngError::new("The C compiler (clang) failed while building the program.", 0, ""));
    }
    Ok(())
}

/// The compiled runtime, cached in the temp folder by a hash of its sources.
fn shared_database(prog: &[S]) -> Res<Option<String>> {
    let memories: Vec<&S> = prog.iter().filter(|s| matches!(s.k, St::Persist(_))).collect();
    let Some((selected, target)) = memories.iter().find_map(|s| match &s.k {
        St::Persist(e) => match &e.k {
            Ex::Text(t) if t.starts_with("postgresql://") || t.starts_with("postgres://") => Some((s, t)),
            _ => None,
        },
        _ => None,
    }) else { return Ok(None) };
    if memories.len() != 1 || !is_web(prog) || !cfg!(target_os = "linux")
        || prog.iter().any(|s| is_job(s)) || stored_lists(prog).is_empty() {
        return Err(EngError::new("Shared PostgreSQL memory needs one native Linux app with a kept list and no schedules.",
                                selected.line, &selected.file));
    }
    for s in walk(prog) {
        for root in stmt_exprs(&s) {
            let mut exprs = Vec::new();
            walk_expr(&root, &mut exprs);
            for expr in exprs {
                if let Ex::Builtin(name, args) = &expr.k {
                    if name == "workspace_acl" {
                        return Err(EngError::new("Shared PostgreSQL memory does not support workspaces.", s.line, &s.file));
                    }
                    if matches!(name.as_str(), "db_query" | "db_keep_pair" | "enable_uploads") {
                        return Err(EngError::new("Shared PostgreSQL memory does not support raw SQL, paired SQLite writes or uploads.",
                                                s.line, &s.file));
                    }
                    if matches!(name.as_str(), "db_rows" | "db_keep")
                        && !matches!(&args[0].k, Ex::Text(t) if t == target) {
                        return Err(EngError::new("Use the same literal PostgreSQL database for shared memory and app queries.",
                                                s.line, &s.file));
                    }
                }
            }
        }
    }
    Ok(Some(target.clone()))
}

fn is_web(prog: &[S]) -> bool {
    prog.iter().any(|s| crate::parser::is_web_rule(s))
}

struct NativeFlags {
    app: Vec<&'static str>,
    runtime: Vec<&'static str>,
    link: Vec<&'static str>,
}

fn native_flags(tc: &Toolchain, profile: Option<&str>) -> NativeFlags {
    if profile == Some("debug") {
        return NativeFlags { app: vec!["-O0", "-g"], runtime: vec!["-O0", "-g"], link: vec![] };
    }
    if profile == Some("cpu-physical") {
        return NativeFlags { app: vec!["-O2"], runtime: vec!["-O2"], link: vec![] };
    }
    let mut flags = NativeFlags { app: vec!["-O3"], runtime: vec!["-O2"], link: vec![] };
    if tc.gc.is_none() && which("ld.lld") {
        flags.app.push("-flto");
        flags.runtime.push("-flto");
        flags.link.push("-fuse-ld=lld");
    }
    flags
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum NativeRuntime {
    Stock,
    ScalarSteps,
    ChannelSteps,
    TaskDeadline,
    ParallelDebug,
}

impl NativeRuntime {
    fn flags(self) -> &'static [&'static str] {
        match self {
            Self::Stock => &[],
            Self::TaskDeadline => &["-DPLAIN_PRIVATE_TASK_DEADLINE"],
            Self::ScalarSteps => &["-DPLAIN_PRIVATE_SCALAR_STEPS"],
            Self::ChannelSteps => &["-DPLAIN_PRIVATE_SCALAR_STEPS", "-DPLAIN_PRIVATE_CHANNEL_STEPS"],
            Self::ParallelDebug => &["-DPLAIN_PRIVATE_PARALLEL_DEBUG"],
        }
    }

    fn extra_source(self) -> Option<(&'static str, &'static str)> {
        match self {
            Self::Stock | Self::TaskDeadline => None,
            Self::ParallelDebug => Some(("parallel_debug.h", include_str!("../../runtime/parallel_debug.h"))),
            Self::ScalarSteps | Self::ChannelSteps => Some(("scalar_step.h", include_str!("../../runtime/scalar_step.h"))),
        }
    }
}

// One plan drives both cache fingerprinting and C compilation. A default
// rebuild is intentional: RUNTIME's embedded core.c contains the guarded
// implementation, even though its preprocessed stock code is unchanged.
fn runtime_mode_sources(mode: NativeRuntime) -> Vec<(&'static str, &'static str)> {
    let mut runtime = RUNTIME.to_vec();
    runtime.extend(mode.extra_source());
    if mode == NativeRuntime::ChannelSteps {
        runtime.push(("channel_step.h", include_str!("../../runtime/channel_step.h")));
    }
    runtime
}

fn runtime_objects(tc: &Toolchain, bot: bool, net: bool, web: bool, db: bool, py: bool, debug: bool,
                   profile: Option<&str>, flags: &NativeFlags, mode: NativeRuntime, http_probe: bool, redis: bool) -> Res<Vec<PathBuf>> {
    let mut runtime = runtime_mode_sources(mode);
    let mfa = web && std::env::var("PLAIN_PRIVATE_MFA_REFRESH").as_deref() == Ok("1");
    runtime.push(("account_factor_ui.h", include_str!("../../runtime/account_factor_ui.h")));
    if mfa {
        if !cfg!(target_os = "linux") {
            return Err(EngError::new("The private account authority requires native Linux.", 0, ""));
        }
        runtime.extend([
            ("account_app.c", include_str!("../../runtime/account_app.c")),
            ("account_transport.c", include_str!("../../runtime/account_transport.c")),
            ("account_transport.h", include_str!("../../runtime/account_transport.h")),
            ("account_app.h", include_str!("../../runtime/account_app.h")),
        ]);
    }
    if redis { runtime.push(("redis.c", include_str!("../../runtime/redis.c"))); }
    if http_probe {
        runtime.extend([
            ("http_preview.h", include_str!("../../runtime/http_preview.h")),
            ("http_preview.inc", include_str!("../../runtime/http_preview.inc")),
        ]);
    }
    if profile == Some("cpu") {
        runtime.push(("cpu_profile.c", include_str!("../../runtime/cpu_profile.c")));
    } else if profile == Some("cpu-physical") {
        runtime.push(("cpu_physical.c", include_str!("../../runtime/cpu_physical.c")));
    }
    let mut parts: Vec<&str> = runtime.iter().flat_map(|(n, s)| [*n, *s]).collect();
    parts.push(profile.unwrap_or("default"));
    if http_probe { parts.push("private-http-v2"); }
    if mfa { parts.push("private-account-runtime-v1"); }
    parts.extend(flags.runtime.iter().copied());
    parts.extend(mode.flags().iter().copied());
    let key = tc.key();
    parts.push(&key);
    let cache = std::env::temp_dir().join(format!("plain-runtime-rs-{}", hash(&parts)));
    std::fs::create_dir_all(&cache).map_err(|e| EngError::new(e.to_string(), 0, ""))?;
    for (name, src) in runtime {
        let p = cache.join(name);
        if let Some(dir) = p.parent() {
            let _ = std::fs::create_dir_all(dir);
        }
        if !p.exists() {
            std::fs::write(&p, src).map_err(|e| EngError::new(e.to_string(), 0, ""))?;
        }
    }
    let mut sources: Vec<&str> = CORE_SOURCES.to_vec();
    if profile == Some("cpu") {
        sources.push("cpu_profile.c");
    } else if profile == Some("cpu-physical") {
        sources.push("cpu_physical.c");
    }
    if net || bot || web {
        sources.push("net.c");
    }
    if bot || web {
        sources.push("telegram.c"); // visitors keep "their ..." the same way bot users do
    }
    if web {
        sources.push("web.c");
        if mfa { sources.extend(["account_app.c", "account_transport.c"]); }
    }
    if redis { sources.push("redis.c"); }
    if db {
        sources.push("db.c");
    }
    if py {
        sources.push("python.c");
    }
    if debug {
        sources.push("debug.c");
    }
    let mut objs = Vec::new();
    for name in sources {
        let obj = cache.join(format!("{}.o", &name[..name.len() - 2]));
        if !obj.exists() {
            let tmp = cache.join(format!("{}.{}.tmp", &name[..name.len() - 2], std::process::id()));
            let mut cmd = tc.command();
            cmd.args(&flags.runtime).args(mode.flags());
            if http_probe && matches!(name, "core.c" | "net.c") { cmd.arg("-DPL_HTTP_PRIVATE"); }
            if mfa { cmd.arg("-DPL_ACCOUNT_RUNTIME"); }
            cmd.args(["-c", "-DPLAIN_TELEGRAM"]).arg(cache.join(name)).arg("-o").arg(&tmp);
            run(&mut cmd)?;
            std::fs::rename(&tmp, &obj).map_err(|e| EngError::new(e.to_string(), 0, ""))?;
        }
        objs.push(obj);
    }
    Ok(objs)
}

pub fn temp_dir(tag: &str) -> PathBuf {
    let nanos = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(0);
    let d = std::env::temp_dir().join(format!("plain-{}-{}-{}", tag, std::process::id(), nanos));
    let _ = std::fs::create_dir_all(&d);
    d
}

/// What a program can't do on other platforms: (a call that shows it, what it does).
const PLATFORM_LIMITS: &[(&str, &str)] = &[
    ("call i64 @pl_sock_", "use loopback sockets"),
    ("call ptr @pl_sock_", "use loopback sockets"),
    ("call ptr @pl_fetch", "fetch pages from the network"),
    ("call ptr @pl_post", "send to the network"),
    ("call void @pl_email(", "send email"),
    ("call void @pl_web_serve(", "serve a site"),
    ("call i32 @pl_bot_next(", "answer messages"),
    ("call ptr @pl_db_page(", "use a database"),
    ("call ptr @pl_db_query_at(", "use a database"),
    ("call ptr @pl_db_rows(", "use a database"),
    (" @pl_redis_", "use Redis"),
    ("call i64 @pl_py_call(", "call Python"),
    ("call i64 @pl_run(", "run other programs"),
    ("call ptr @pl_run_output(", "run other programs"),
    ("; plain-link: ", "call C libraries"),
];
const WASI_LIMITS: &[(&str, &str)] = &[
    ("call i64 @pl_db_indexes(", "use a database"),
    ("call i64 @pl_db_keep(", "use a database"),
    ("call void @pl_db_keep_pair(", "use a database"),
];
const WASM_SOURCES: [&str; 11] = ["core.c", "text.c", "list.c", "map.c", "files.c", "json.c", "crypto.c", "pattern.c", "time.c", "jsonpath.c", "wasm/sjlj.c"];

/// The LLVM IR made for Linux, adjusted for another platform, or an error if the program can't run there.
fn platform_ir(ir: &str, target: &str) -> Res<String> {
    let extra = if target == "wasm" { WASI_LIMITS } else { &[] };
    for (call, what) in PLATFORM_LIMITS.iter().chain(extra) {
        if ir.contains(call) {
            let name = if target == "windows" { "Windows" } else { "WebAssembly" };
            let hint = if target == "windows" && cfg!(windows) {
                " Build this program on Linux or macOS."
            } else {
                " Build it without --target to run it on this computer."
            };
            return Err(EngError::new(format!(
                "This program can't be built for {name}: it would {what}, and {name} programs can't.{hint}"
            ), 0, ""));
        }
    }
    if target == "windows" {
        // MinGW's _setjmp also takes a frame; none means longjmp jumps without unwinding
        let mut out = String::with_capacity(ir.len());
        let mut rest = ir;
        while let Some(i) = rest.find("@_setjmp(ptr %") {
            let start = i + "@_setjmp(ptr ".len();
            let end = start + rest[start..].find(')').unwrap();
            out.push_str(&rest[..end]);
            out.push_str(", ptr null)");
            rest = &rest[end + 1..];
        }
        out.push_str(rest);
        return Ok(out.replace("declare i32 @_setjmp(ptr)", "declare i32 @_setjmp(ptr, ptr)"));
    }
    Ok(ir
        .replace("@_setjmp(", "@setjmp(")
        .replace(" thread_local ", " ")
        .replace("define i32 @main(i32 %argc, ptr %argv)", "define i32 @__main_argc_argv(i32 %argc, ptr %argv)"))
}

const WINDOWS_SOURCES: [&str; 10] = ["core.c", "text.c", "list.c", "map.c", "files.c", "json.c", "crypto.c", "pattern.c", "time.c", "jsonpath.c"];

/// Use the bundled Zig and GC on Windows, or the existing MinGW cross toolchain.
fn build_windows(ir: &str, output: &Path, debug: bool) -> Res<()> {
    let tc = if cfg!(windows) { Toolchain::find() } else {
        Toolchain { cc: vec!["clang".into()], gc: None }
    };
    let bundled = tc.gc.is_some();
    let gc = tc.gc.clone().or_else(|| std::env::var_os("PLAIN_WINDOWS_GC").map(PathBuf::from))
        .filter(|p| p.join("lib/libgc.a").is_file());
    let Some(gc) = gc else {
        return Err(EngError::new(
            "To build for Windows I need the Boehm GC built for MinGW-w64: set PLAIN_WINDOWS_GC to the folder that has include/gc.h and lib/libgc.a (see SPEC section 12).",
            0,
            "",
        ));
    };
    let toolchain = tc.key();
    let gc_path = gc.to_string_lossy();
    let tls = if bundled { "-fno-emulated-tls" } else { "-femulated-tls" };
    let parts: Vec<&str> = RUNTIME.iter().flat_map(|(n, s)| [*n, *s])
        .chain([gc_path.as_ref(), &toolchain, tls]).collect();
    let cache = std::env::temp_dir().join(format!("plain-runtime-rs-windows-{}", hash(&parts)));
    for (name, src) in RUNTIME {
        let p = cache.join(name);
        if let Some(dir) = p.parent() {
            let _ = std::fs::create_dir_all(dir);
        }
        if !p.exists() {
            std::fs::write(&p, src).map_err(|e| EngError::new(e.to_string(), 0, ""))?;
        }
    }
    // The cross toolchain uses emulated TLS with GNU ld. Zig supplies native TLS and UCRT's setjmp.
    let target = if bundled { ["-target", "x86_64-windows-gnu"].as_slice() } else { ["--target=x86_64-w64-mingw32"].as_slice() };
    let flags = [tls, "-D__USE_MINGW_ANSI_STDIO=1", "-DGC_WIN32_PTHREADS", "-O2"];
    let mut objs = Vec::new();
    for name in WINDOWS_SOURCES.into_iter().chain(debug.then_some("debug.c")) {
        let obj = cache.join(format!("{}.o", &name[..name.len() - 2]));
        if !obj.exists() {
            let tmp = cache.join(format!("{}.{}.tmp", name, std::process::id()));
            run(tc.command().args(target).args(flags).arg("-I").arg(gc.join("include"))
                .arg("-I").arg(&cache).arg("-c").arg(cache.join(name)).arg("-o").arg(&tmp))?;
            std::fs::rename(&tmp, &obj).map_err(|e| EngError::new(e.to_string(), 0, ""))?;
        }
        objs.push(obj);
    }
    let dir = temp_dir("build");
    let ll = dir.join("out.ll");
    let ir = if bundled { std::borrow::Cow::Owned(ir.replace("@_setjmp(", "@__intrinsic_setjmpex(")) }
        else { std::borrow::Cow::Borrowed(ir) };
    std::fs::write(&ll, ir.as_bytes()).map_err(|e| EngError::new(e.to_string(), 0, ""))?;
    let r = run(tc.command()
        .args(target)
        .args(flags)
        .arg("-Wno-override-module")
        .arg(&ll)
        .args(&objs)
        .arg("-L")
        .arg(gc.join("lib"))
        .args(["-static", "-lgc", "-lbcrypt", "-lpthread", "-lm", "-o"])
        .arg(output));
    let _ = std::fs::remove_dir_all(&dir);
    r
}

// LLVM 19 switched from the bundled old helpers to the wasi-libc ABI.
fn wasi_setjmp() -> Res<(String, Option<PathBuf>)> {
    fn driver(option: &str) -> Option<String> {
        let out = Command::new("clang").args(["--target=wasm32-wasi", "-L/usr/lib/wasm32-wasi", option])
            .output().ok()?;
        out.status.success().then(|| String::from_utf8_lossy(&out.stdout).trim().to_string())
    }
    let hint = || EngError::new("To build for WebAssembly, use a Clang driver with a matching WASI SDK.", 0, "");
    let version = driver("-dumpversion").ok_or_else(hint)?;
    let major: u32 = version.split('.').next().and_then(|p| p.parse().ok()).ok_or_else(hint)?;
    if major < 19 {
        return Ok((version, None));
    }
    let archive = driver("-print-file-name=libsetjmp.a").ok_or_else(hint)?;
    let archive = PathBuf::from(archive);
    if !archive.is_file() {
        return Err(EngError::new("WebAssembly builds with Clang 19 or later need wasi-libc's libsetjmp.a for this target.", 0, ""));
    }
    Ok((version, Some(archive)))
}

/// Build for another platform: "wasm" gives a WebAssembly (WASI) program, run with wasmtime, wasmer or node.
fn build_for(ir: &str, target: &str, output: &Path, regions: bool) -> Res<()> {
    let ir = platform_ir(ir, target)?;
    if target == "windows" {
        return build_windows(&ir, output, false);
    }
    let (version, setjmp) = wasi_setjmp()?;
    let mut parts: Vec<&str> = RUNTIME.iter().flat_map(|(n, s)| [*n, *s]).collect();
    parts.push(&version);
    let archive_path = setjmp.as_ref().map(|p| p.to_string_lossy());
    if let Some(path) = &archive_path {
        parts.push(path);
    }
    if regions {
        parts.push("wasi-regions-v1");
    }
    let cache = std::env::temp_dir().join(format!("plain-runtime-rs-{}-{}", target, hash(&parts)));
    for (name, src) in RUNTIME {
        let p = cache.join(name);
        if let Some(dir) = p.parent() {
            let _ = std::fs::create_dir_all(dir);
        }
        if !p.exists() {
            std::fs::write(&p, src).map_err(|e| EngError::new(e.to_string(), 0, ""))?;
        }
    }
    let mut flags: Vec<String> = [
        "--target=wasm32-wasi",
        "-nostdlibinc",
        "-isystem",
        "/usr/include/wasm32-wasi",
        "-mllvm",
        "-wasm-enable-sjlj",
        "-mexception-handling",
        "-O2",
    ]
    .iter()
    .map(|s| s.to_string())
    .chain(["-I".to_string(), cache.join("wasm").to_string_lossy().to_string(), "-I".to_string(), cache.to_string_lossy().to_string()])
    .collect();
    if regions {
        flags.push("-DPLAIN_WASI_REGIONS".into());
    }
    let mut objs = Vec::new();
    for name in WASM_SOURCES {
        let base = name.rsplit('/').next().unwrap();
        let obj = cache.join(format!("{}.o", &base[..base.len() - 2]));
        if !obj.exists() {
            let tmp = cache.join(format!("{}.{}.tmp", base, std::process::id()));
            run(Command::new("clang").args(&flags).arg("-c").arg(cache.join(name)).arg("-o").arg(&tmp))?;
            std::fs::rename(&tmp, &obj).map_err(|e| EngError::new(e.to_string(), 0, ""))?;
        }
        objs.push(obj);
    }
    let dir = temp_dir("build");
    let ll = dir.join("out.ll");
    std::fs::write(&ll, &ir).map_err(|e| EngError::new(e.to_string(), 0, ""))?;
    let r = run(Command::new("clang")
        .args(&flags)
        .arg("-Wno-override-module")
        .arg(&ll)
        .args(&objs)
        .args(setjmp)
        .args(["-L/usr/lib/wasm32-wasi", "-lm", "-o"])
        .arg(output));
    let _ = std::fs::remove_dir_all(&dir);
    r
}

pub fn build_target(prog: &[S], types: &Types, file: &str, output: &Path, target: &str) -> Res<()> {
    scalar_preview(prog, file, true)?;
    let mut gen = Gen::new(prog, types, file);
    gen.http_probe = false;
    configure_deadline(&mut gen,prog,file,true)?;
    gen.timer_enabled = false;
    if target == "wasm" {
        gen.wasi_regions = wasi_regions::enabled(prog, types, file)?;
        if gen.wasi_regions {
            for symbol in ["pl_wasi_region_begin", "pl_wasi_region_end"] {
                gen.cdecls.insert(symbol.into(), format!("declare void @{symbol}()"));
            }
        }
    }
    build_for(&gen.module()?, target, output, gen.wasi_regions)
}

pub fn build(prog: &[S], types: &Types, file: &str, output: &Path) -> Res<()> {
    build_profile(prog, types, file, output, None, None)
}

pub fn build_profile(prog: &[S], types: &Types, file: &str, output: &Path, profile: Option<&str>, cache: Option<&str>) -> Res<()> {
    let mut gen = Gen::new(prog, types, file);
    gen.http_probe &= matches!(profile, None | Some("release"));
    if profile == Some("debug") {
        gen.timer_enabled = false;
    }
    let list_profile = std::env::var_os("PLAIN_LIST_PROFILE_LINE").filter(|point| !point.is_empty());
    gen.scalar_resume_probe = scalar_preview(prog, file, !matches!(profile, None | Some("release")) || list_profile.is_some())?;
    configure_nested_cancel(&mut gen,prog,file)?;
    if matches!(profile, Some("cpu" | "cpu-physical")) {
        if !cfg!(target_os = "linux") || is_web(prog) || is_bot(prog) {
            return Err(EngError::new("CPU profiling requires a native Linux console program.", 0, file));
        }
        if list_profile.is_some() {
            return Err(EngError::new("Use only one profiler at a time.", 0, file));
        }
        gen.cpu = true;
        gen.cpu_physical_probe = profile == Some("cpu-physical");
    }
    if let Some(point) = list_profile {
        let point = point.to_str().unwrap_or("");
        let line = point.parse::<u32>().unwrap_or(0);
        if !cfg!(target_os = "linux") || !point.bytes().all(|b| b.is_ascii_digit()) || point.len() > 9 || line == 0 {
            return Err(EngError::new("List profiling needs a positive Linux source line (1 to 999999999).", 0, ""));
        }
        gen.profile_line = Some(line);
        gen.cdecls.insert("pl_profile_snapshot".into(), "declare void @pl_profile_snapshot(i32)".into());
        gen.cdecls.insert("pl_profile_add".into(), "declare void @pl_profile_add(ptr, i64, ptr, i32)".into());
    }
    let deadline_unsupported = !matches!(profile,None|Some("release")) || gen.profile_line.is_some();
    configure_deadline(&mut gen,prog,file,deadline_unsupported)?;
    let ir = gen.module()?;
    if gen.deadline_ms.is_some() {
        build_native_mode(prog, &ir, output, false, profile, None, NativeRuntime::TaskDeadline)
    } else if gen.scalar_resume_probe {
        // No sharing with ordinary application-cache entries in the preview.
        build_native_mode(prog, &ir, output, false, profile, None, NativeRuntime::ScalarSteps)
    } else {
        build_native(prog, &ir, output, false, profile, cache)
    }
}

// Declaration order preserves v1's else-before-then sorting.
#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd)]
pub(crate) enum TraceArm {
    Else,
    Then,
    Return,
    Print,
    Assign,
    Remove,
    Fail,
    Repeat,
    ForEach,
    Until,
    While,
    WriteFile,
    ReadFile,
    Add,
    Double,
    Break,
    Continue,
    ForRange,
    Sort,
    Reverse,
    Try,
    FieldSet,
    AppendFile,
    CopyFile,
    DeleteFile,
    AddNumber,
    Call,
    Wait,
    Halve,
    CancelPending,
}

#[derive(Clone, Copy)]
pub(crate) enum CoveragePreview {
    Return,
    Statement,
    Source,
}

impl TraceArm {
    pub(crate) fn is_branch(self) -> bool {
        matches!(self, Self::Else | Self::Then)
    }

    pub(crate) fn label(self) -> &'static str {
        match self {
            Self::Else => "else",
            Self::Then => "then",
            Self::Return => "return",
            Self::Print => "print",
            Self::Assign => "assign",
            Self::Remove => "remove",
            Self::Fail => "fail",
            Self::Repeat => "repeat",
            Self::ForEach => "for_each",
            Self::Until => "until",
            Self::While => "while",
            Self::WriteFile => "write_file",
            Self::ReadFile => "read_file",
            Self::Add => "add",
            Self::Double => "double",
            Self::Break => "break",
            Self::Continue => "continue",
            Self::ForRange => "for_range",
            Self::Sort => "sort",
            Self::Reverse => "reverse",
            Self::Try => "try",
            Self::FieldSet => "set_field",
            Self::AppendFile => "append_file",
            Self::CopyFile => "copy_file",
            Self::DeleteFile => "delete_file",
            Self::AddNumber => "add_number",
            Self::Call => "call",
            Self::Wait => "wait",
            Self::Halve => "halve",
            Self::CancelPending => "cancel_pending",
        }
    }
}

pub(crate) type TracePoint = (String, (u32, u32), (u32, u32), TraceArm);

pub(crate) fn build_coverage(prog: &[S], types: &Types, file: &str, output: &Path,
                             marker: &str) -> Res<Vec<TracePoint>> {
    scalar_preview(prog, file, true)?;
    let mut gen = Gen::new(prog, types, file);
    gen.coverage = Some((marker.to_string(), Vec::new()));
    gen.cdecls.insert("dprintf".into(), "declare i32 @dprintf(i32, ptr, ...)".into());
    let ir = gen.module()?;
    build_native(prog, &ir, output, false, None, None)?;
    Ok(gen.coverage.take().unwrap().1)
}

pub(crate) fn build_statement_coverage(prog: &[S], types: &Types, file: &str, output: &Path,
                             marker: &str, preview: CoveragePreview) -> Res<Vec<TracePoint>> {
    scalar_preview(prog, file, true)?;
    let mut gen = Gen::new(prog, types, file);
    gen.coverage_preview = Some(preview);
    gen.coverage = Some((marker.to_string(), Vec::new()));
    gen.cdecls.insert("dprintf".into(), "declare i32 @dprintf(i32, ptr, ...)".into());
    let ir = gen.module()?;
    build_native(prog, &ir, output, false, None, None)?;
    Ok(gen.coverage.take().unwrap().1)
}

pub fn build_debug(prog: &[S], types: &Types, file: &str, source: &str, output: &Path) -> Res<()> {
    let parallel_debug = match std::env::var("PLAIN_EXPERIMENTAL_PARALLEL_DEBUG").as_deref() {
        Ok("0") | Err(std::env::VarError::NotPresent) => false,
        Ok("1") if cfg!(target_os="linux") && !is_web(prog) && !is_bot(prog) => true,
        Ok("1") => return Err(EngError::new("Parallel debugging preview requires a native Linux console program.",0,file)),
        _ => return Err(EngError::new("PLAIN_EXPERIMENTAL_PARALLEL_DEBUG must be 0 or 1.",0,file)),
    };
    if parallel_debug {
        let task_flags = [SCALAR_PREVIEW_ENV, "PLAIN_EXPERIMENTAL_TIMER",
            "PLAIN_EXPERIMENTAL_CHANNELS", NESTED_CANCEL_ENV];
        let active = task_flags.iter().any(|flag| std::env::var_os(flag).is_some_and(|v| v != "0"))
            || std::env::var_os("PLAIN_EXPERIMENTAL_TASK_TIMEOUT_MS").is_some()
            || std::env::var("PLAIN_EXPERIMENTAL_HTTP").as_deref() == Ok("1")
            || ["PLAIN_LIST_PROFILE_LINE","PLAIN_UNIT_COVERAGE"].iter()
                .any(|flag| std::env::var_os(flag).is_some_and(|v| !v.is_empty()));
        if active {
            return Err(EngError::new("Parallel debugging preview does not combine with other task or instrumentation previews.",0,file));
        }
    }
    scalar_preview(prog, file, true)?;
    let mut lines: Vec<_> = source.split('\n').map(|s| (s.trim().to_string(), String::new())).collect();
    let mut gen = Gen::new(prog, types, file);
    gen.http_probe = false;
    // Preserve full paths: two modules may share a basename and line number.
    for (path, _, _, rows) in crate::explain::readings(prog, types, file).0 {
        for (line, reading) in rows {
            let text = if path == file {
                let Some((_, text)) = (line as usize).checked_sub(1).and_then(|i| lines.get_mut(i)) else { continue };
                text
            } else {
                gen.imported_readings.entry((path.clone(), line)).or_default()
            };
            if !text.is_empty() { text.push('\n'); }
            text.push_str(&reading);
        }
    }
    gen.debug = Some(lines);
    gen.parallel_debug = parallel_debug;
    gen.main_locals.clear();
    // The reference debugger can see the most recent values of rule temporaries. In this build
    // rule bodies are serialized by the runtime, so those names can use regular global storage.
    gen.globals = types.variables("global");
    gen.temps.clear();
    let ir = gen.module()?;
    if parallel_debug {
        build_native_mode(prog, &ir, output, true, Some("debug"), None, NativeRuntime::ParallelDebug)
    } else {
        build_native(prog, &ir, output, true, Some("debug"), None)
    }
}

fn build_native(prog: &[S], ir: &str, output: &Path, debug: bool, profile: Option<&str>, _cache: Option<&str>) -> Res<()> {
    build_native_mode(prog, ir, output, debug, profile, _cache, NativeRuntime::Stock)
}

// Explicit mode for tests without setting a process-global environment variable.
#[cfg(test)]
fn build_private_scalar(prog: &[S], types: &Types, file: &str, output: &Path, timer: bool) -> Res<()> {
    if !cfg!(target_os = "linux") || is_web(prog) || is_bot(prog) {
        return Err(EngError::new("Private scalar steps are limited to Linux console builds.", 0, file));
    }
    let mut gen = Gen::new(prog, types, file);
    gen.scalar_resume_probe = true;
    gen.timer_enabled = timer;
    // Do not involve the application-object cache in the private preview.
    build_native_mode(prog, &gen.module()?, output, false, None, None, NativeRuntime::ScalarSteps)
}

#[cfg(test)]
fn build_private_nested_cancel(prog: &[S], types: &Types, file: &str, output: &Path, policy: NestedCancel) -> Res<String> {
    if !cfg!(target_os="linux") || is_web(prog) || is_bot(prog) {
        return Err(EngError::new("Private scalar steps are limited to Linux console builds.",0,file));
    }
    cancel_effect::check(prog,file)?;
    let mut gen=Gen::new(prog,types,file);
    gen.scalar_resume_probe=true;
    gen.timer_enabled=true;
    gen.nested_cancel=Some(policy);
    let ir=gen.module()?;
    build_native_mode(prog,&ir,output,false,None,None,NativeRuntime::ScalarSteps)?;
    Ok(ir)
}

#[cfg(all(test,target_os="linux"))]
#[test]
#[ignore = "requires native Clang, LLD and Boehm GC"]
fn authored_nested_cancel_acceptance() {
    let dir=temp_dir("nested-cancel-acceptance");
    for (file, src, policy, expected) in [
        ("nested.eng",include_str!("../../tests/nested.eng"),NestedCancel::ParentOnly,"13\ncancelled\ncancelled\n14\ncancelled\n"),
        ("full_capacity.eng",include_str!("../../tests/full_capacity.eng"),NestedCancel::Propagate,include_str!("../../tests/full_capacity.expected")),
    ] {
        let p=crate::compile_source(src,file).unwrap();
        let binary=dir.join(file.replace(".eng",""));
        let ir=build_private_nested_cancel(&p.prog,&p.types,file,&binary,policy).unwrap();
        assert_eq!(ir.matches(&format!("call ptr @{}(",policy.entry())).count(),1);
        assert_eq!(ir.matches("call i64 @pl_scalar_timer_tail(").count(),1);
        let out=Command::new("timeout").args(["5s",binary.to_str().unwrap()])
            .envs([("PLAIN_WORKERS","1"),("PLAIN_QUEUE_LIMIT","0")]).output().unwrap();
        assert!(out.status.success(),"{:?}",out);
        assert_eq!(out.stdout,expected.as_bytes());
        assert!(out.stderr.is_empty(),"{:?}",out);
    }
    let file="rolled_back.eng";
    let p=crate::compile_source(include_str!("../../tests/rolled_back.eng"),file).unwrap();
    let binary=dir.join("not-built");
    let e=build_private_nested_cancel(&p.prog,&p.types,file,&binary,NestedCancel::Propagate).unwrap_err();
    assert!(e.message.contains("Cancellation effects could not be proven"));
    assert!(!binary.exists());
    let _=std::fs::remove_dir_all(dir);
}

pub(crate) fn build_channel_ir(ir: &str, output: &Path) -> Res<()> {
    build_native_mode(&[], ir, output, false, None, None, NativeRuntime::ChannelSteps)
}

fn build_native_mode(prog: &[S], ir: &str, output: &Path, debug: bool, profile: Option<&str>,
                     _cache: Option<&str>, mode: NativeRuntime) -> Res<()> {
    build_native_units(prog, ir, output, debug, profile, _cache, mode, None)
}

type PartitionRequest<'a> = (&'a Path, &'a [(String, String)], &'a mut Vec<bool>);

fn build_native_units(prog: &[S], ir: &str, output: &Path, debug: bool, profile: Option<&str>,
                      _cache: Option<&str>, mode: NativeRuntime,
                      _partitions: Option<PartitionRequest<'_>>) -> Res<()> {
    if cfg!(windows) {
        return build_windows(&platform_ir(ir, "windows")?, output, debug);
    }
    let bot = is_bot(prog);
    let tc = Toolchain::find();
    let flags = native_flags(&tc, profile);
    let dir = temp_dir("build");
    let ll = dir.join("out.ll");
    std::fs::write(&ll, &ir).map_err(|e| EngError::new(e.to_string(), 0, ""))?;
    let preview = ir.contains("call ptr @pl_job_start_http_probe(");
    let net = preview || ["call ptr @pl_fetch", "call ptr @pl_post", "call void @pl_email("].iter().any(|call| ir.contains(call));
    let web = is_web(prog);
    let workspace = ir.contains("call ptr @pl_workspace_acl(");
    let db = workspace || ir.contains("call ptr @pl_db_page(") || ir.contains("call ptr @pl_db_query_at(") || ir.contains("call ptr @pl_db_rows(");
    let py = ir.contains("call i64 @pl_py_call(");
    let redis = workspace || ir.contains(" @pl_redis_");
    let objs = runtime_objects(&tc, bot && !web, net, web, db, py, debug, profile, &flags, mode, preview, redis)?;
    let mut cmd = tc.command();
    let mut inputs = Vec::new();
    #[cfg(target_os = "linux")]
    if let Some((root, units, trace)) = _partitions.filter(|_| {
        mode == NativeRuntime::Stock && tc.gc.is_none() && !debug && profile.is_none() && !bot && !net && !web && !db && !py && !redis
            && !ir.contains("; plain-link: ")
    }) {
        let prepared: Option<Vec<(PathBuf, bool)>> = units.iter().enumerate().map(|(i, (text, abi))| {
            let ll = dir.join(format!("partition-{i}.ll"));
            std::fs::write(&ll, text).ok()?;
            let salt = format!("{:?}", ("typed-partition-v1", abi, &flags.app, &flags.runtime, &flags.link));
            crate::object_cache::partition_input(&ll, &salt, &flags.app, &objs, root, i)
        }).collect();
        if let Some(prepared) = prepared {
            for (obj, hit) in prepared {
                inputs.push(obj);
                trace.push(hit);
            }
        }
    }
    if inputs.is_empty() {
        #[cfg(target_os = "linux")]
        let ll = _cache.filter(|_| tc.gc.is_none() && !debug).and_then(|inputs| {
            let salt = format!("{:?}", (inputs, profile, &flags.app, &flags.runtime, &flags.link));
            crate::object_cache::application_input(&ll, &salt, &flags.app, &objs)
        }).unwrap_or(ll);
        inputs.push(ll);
    }
    cmd.args(&flags.app).args(&flags.link);
    cmd.arg("-Wno-override-module").args(&inputs).args(&objs).arg("-o").arg(output);
    match &tc.gc {
        Some(gc) => {
            cmd.arg(gc.join("lib").join("libgc.a")).arg("-lpthread");
            if cfg!(target_os = "linux") {
                cmd.arg("-ldl"); // the GC finds the libraries a program loaded
            }
        }
        None => {
            cmd.arg("-lgc");
        }
    }
    cmd.arg("-lm");
    if (bot || net || web || db) && cfg!(target_os = "linux") {
        cmd.arg("-ldl"); // libcurl and SQLite are loaded when first needed (runtime/libs.h)
    }
    for line in ir.lines() {
        if let Some(lib) = line.strip_prefix("; plain-link: ") {
            let lib = lib.strip_prefix("lib").unwrap_or(lib);
            cmd.arg(format!("-l{}", lib.split(".so").next().unwrap_or(lib)));
        }
    }
    let r = run(&mut cmd);
    if let Some(name) = profile.filter(|name| !matches!(*name, "cpu" | "cpu-physical") && !debug && r.is_ok()) {
        let link = if flags.link.is_empty() { "default".to_owned() } else { flags.link.join(" ") };
        eprintln!("profile {name}: app {}; runtime {}; link {link}", flags.app.join(" "), flags.runtime.join(" "));
    }
    let _ = std::fs::remove_dir_all(&dir);
    r
}

fn render_owned(code: &str, extra: &[String], owner: &Ownership) -> String {
    let mut lines = vec!["source_filename = \"plain-rust-owned-unit\"".to_owned()];
    for (sym, UnitAbi(ret, args)) in &owner.imports {
        lines.push(format!("declare hidden {ret} @{sym}({})", args.join(", ")));
    }
    for (sym, kind) in &owner.runtime {
        lines.push(match kind {
            RuntimeOwner::Tls(ty) => format!("@{sym} = external thread_local global {ty}"),
            RuntimeOwner::Function(UnitAbi(ret, args)) => format!("declare {ret} @{sym}({})", args.join(", ")),
        });
    }
    for (sym, value) in &owner.strings {
        let mut bytes = value.as_bytes().to_vec();
        bytes.push(0);
        let enc = bytes.iter().map(|b| format!("\\{b:02X}")).collect::<String>();
        lines.push(format!("{sym} = private constant [{} x i8] c\"{enc}\"", bytes.len()));
    }
    lines.extend(extra.iter().cloned());
    lines.push(code.to_owned());
    lines.push(String::new());
    lines.join("\n")
}

fn private_units(prog: &[S], types: &Types, file: &str) -> Res<Option<Vec<(String, String)>>> {
    let sigs: Vec<_> = prog.iter().filter_map(|s| match &s.k {
        St::FuncDef(sig) => Some(sig.clone()), _ => None,
    }).collect();
    let targets: HashMap<_, _> = sigs.iter().map(|s| (s.name.clone(), s.clone())).collect();
    if targets.len() != sigs.len() || sigs.len() > 15 { return Ok(None); }
    let mut owned_slots = Vec::new();
    let mut names = HashMap::new();
    let mut counts = HashMap::new();
    for sig in &sigs {
        let origin = sig.origin.as_ref().unwrap_or(sig);
        let identity = (origin.file.clone(), origin.line, format!("{:?}", origin.pattern));
        let index = counts.entry(identity.clone()).or_insert(0usize);
        let slot = (identity, *index);
        *index += 1;
        let abi = UnitAbi(llt(&types.ret_type(sig)), types.param_types(sig).iter().map(llt).collect());
        let id = crate::packages::sha256(format!("{:?}", (&slot, abi)).as_bytes());
        names.insert(sig.name.clone(), format!("plain.part.{id}"));
        owned_slots.push((slot, sig.clone()));
    }
    owned_slots.sort_by(|(a, _), (b, _)| a.cmp(b));
    let mut g = Gen::new(prog, types, file);
    g.partition_names = Some(names.clone());
    let Some((code, abi, owner)) = g.owned_entry(&targets)? else { return Ok(None) };
    let mut units = vec![("main".to_owned(), render_owned(&code, &g.extra, &owner), abi, owner)];
    for (_, s) in &owned_slots {
        let mut g = Gen::new(prog, types, file);
        g.partition_names = Some(names.clone());
        let Some((code, abi, owner)) = g.owned_function(s, &targets, "hidden")? else { return Ok(None) };
        if !g.extra.is_empty() || !g.cdecls.is_empty() || !g.links.is_empty() { return Ok(None); }
        units.push((g.function_symbol(s), render_owned(&code, &[], &owner), abi, owner));
    }
    let exports: HashMap<_, _> = units.iter().map(|(s, _, abi, _)| (s.clone(), abi.clone())).collect();
    if units.iter().any(|(_, _, _, own)| own.imports.iter().any(|(s, a)| exports.get(s) != Some(a))) {
        return Ok(None);
    }
    Ok(Some(units.into_iter().map(|(s, ir, abi, own)| {
        (ir, format!("{:?}", (s, abi, own.imports, own.runtime)))
    }).collect()))
}

pub(crate) fn build_incremental(prog: &[S], types: &Types, file: &str, output: &Path, root: &Path)
    -> Res<Vec<bool>> {
    if std::env::var_os("PLAIN_EXPERIMENTAL_TASK_TIMEOUT_MS").is_some()
        || std::env::var("PLAIN_EXPERIMENTAL_HTTP").as_deref() == Ok("1")
        || std::env::var("PLAIN_EXPERIMENTAL_PARALLEL_DEBUG").is_ok_and(|v| !v.is_empty() && v != "0") {
        build(prog, types, file, output)?;
        return Ok(Vec::new());
    }
    let ir = emit(prog, types, file)?;
    let mut hits = Vec::new();
    let units = if cfg!(target_os = "linux") && std::env::var_os(SCALAR_PREVIEW_ENV).is_none()
        && std::env::var_os("PLAIN_LIST_PROFILE_LINE").is_none()
        && std::env::var_os("PLAIN_EXPERIMENTAL_TIMER").is_none()
        && std::env::var_os(NESTED_CANCEL_ENV).is_none()
        && std::env::var_os("PLAIN_EXPERIMENTAL_CHANNELS").is_none() {
        private_units(prog, types, file)?
    } else { None };
    let request = units.as_deref().map(|units| (root, units, &mut hits));
    build_native_units(prog, &ir, output, false, None, None, NativeRuntime::Stock, request)?;
    Ok(hits)
}

// Deliberately narrow timer preview for background lambdas after type checking. A match returns milliseconds; the result is always
// the sole copied Int capture (environment slot 1), never a fresh evaluation.
mod scalar_tail_shape {
    use super::*;

    pub(super) struct Shape {
        pub(super) leaf: String,
        pub(super) start: u32,
        pub(super) end: u32,
        pub(super) delay: Option<i64>,
    }

    fn local(expr: &E, owner: &str, name: &str) -> bool {
        expr.var().is_some_and(|v| v.scope == "local" && v.func == owner && v.name == name)
    }

    fn direct(lam: &E, types: &Types) -> Option<Sig> {
        let Ex::Lambda { name, params, captures, body } = &lam.k else { return None };
        let [(inner, outer)] = captures.as_slice() else { return None };
        let Ex::Call { func, args } = &body.k else { return None };
        let [arg] = args.as_slice() else { return None };
        let sig = func.borrow();
        if !params.is_empty() || !local(arg, name, &inner.var()?.name)
            || types.of(outer).name() != "Int" || sig.params.len() != 1 || !sig.returns
            || sig.dispatch.is_some() || !sig.member_of.borrow().is_empty()
            || sig.part || sig.uses_bot.get() || types.ret_type(&sig).name() != "Int"
            || types.param_types(&sig)[0].name() != "Int" {
            return None;
        }
        Some((*sig).clone())
    }

    pub(super) fn check(lam: &E, types: &Types, timers: &IndexMap<String, i64>) -> Option<Shape> {
        let parent = direct(lam, types)?;
        let stmts = parent.body.borrow();
        let [first, last] = stmts.as_slice() else { return None };
        let St::Assign { target, expr } = &first.k else { return None };
        let Ex::Background(child) = &expr.k else { return None };
        let St::Return(Some(result)) = &last.k else { return None };
        let Ex::Bin(op, await_expr, live) = &result.k else { return None };
        let Ex::Await(job) = &await_expr.k else { return None };
        let target_name = &target.var()?.name;
        if op != "+" || !local(target, &parent.name, target_name)
            || !local(job, &parent.name, target_name) || !local(live, &parent.name, &parent.params[0])
            || types.of(await_expr).name() != "Int" || types.of(result).name() != "Int" {
            return None;
        }
        let leaf = direct(child, types)?;
        let Ex::Lambda { name, captures, .. } = &child.k else { return None };
        let [(_, outer)] = captures.as_slice() else { return None };
        if !local(outer, &parent.name, &parent.params[0]) {
            return None;
        }
        let delay = timers.get(name).copied();
        if delay.is_none() {
            let stmts = leaf.body.borrow();
            let [stmt] = stmts.as_slice() else { return None };
            let St::Return(Some(result)) = &stmt.k else { return None };
            let Ex::Bin(op, left, right) = &result.k else { return None };
            if op != "+" || !local(left, &leaf.name, &leaf.params[0])
                || !matches!(&right.k, Ex::Num(_)) || types.of(right).name() != "Int" {
                return None;
            }
        }
        Some(Shape { leaf: leaf.name.clone(), start: first.line, end: last.line, delay })
    }

    #[cfg(test)]
    fn fixture(src: &str, scalar: bool, timer: bool) -> String {
        let p = crate::compile_source(src, "scalar_nested_timer.eng").unwrap();
        let mut gen = Gen::new(&p.prog, &p.types, "scalar_nested_timer.eng");
        gen.scalar_resume_probe = scalar;
        gen.timer_enabled = timer;
        gen.module().unwrap()
    }

    #[test]
    fn worker_only_fixture() {
        let src = include_str!("../../tests/scalar_nested_timer.eng");
        let ordinary = fixture(src, false, true);
        let stepped = fixture(src, true, true);
        assert_eq!(fixture(src, false, false), fixture(src, true, false));
        assert!(!ordinary.contains("pl_scalar_tail") && !ordinary.contains("pl_scalar_timer_tail"));
        assert!(stepped.matches("call i64 @pl_scalar_timer_tail(").count() == 1);
        assert!(stepped.contains("i64 %live, i32 6, i32 7, i64 2000)"));
        fn normal_parent(ir: &str) -> &str {
            ir.split_once("define internal i64 @plain.parent").unwrap().1
                .split_once("\n}").unwrap().0
        }
        assert_eq!(normal_parent(&ordinary), normal_parent(&stepped));
        let twice = src.replacen("wait 2000 milliseconds.", "wait 1 millisecond.\n  wait 1 millisecond.", 1);
        assert_eq!(fixture(&twice, false, true), fixture(&twice, true, true));
        let immediate = src.replacen("wait 2000 milliseconds.\n  give back the number.",
                                    "give back the number + 1.", 1);
        assert_eq!(fixture(&immediate, true, false).matches("call i64 @pl_scalar_tail(").count(), 1);
    }
}

#[cfg(all(test, target_os = "linux"))]
#[test]
#[ignore = "requires native clang, Boehm GC development files, and coreutils"]
fn scalar_pool_original_acceptance() {
    use std::io::{BufRead, BufReader, Read};
    use std::process::Stdio;
    use std::time::{Duration, Instant};

    let file = "scalar_pool_criterion.eng";
    let p = crate::compile_source(include_str!("../../tests/scalar_pool_criterion.eng"), file).unwrap();
    let dir = temp_dir("scalar-pool-acceptance");
    let stock = dir.join("stock");
    let preview = dir.join("preview");
    let mut stock_gen = Gen::new(&p.prog, &p.types, file);
    stock_gen.timer_enabled = true;
    let stock_ir = stock_gen.module().unwrap();
    assert!(!stock_ir.contains("call i64 @pl_scalar_timer_tail("));
    build_native(&p.prog, &stock_ir, &stock, false, None, None).unwrap();
    build_private_scalar(&p.prog, &p.types, file, &preview, true).unwrap();

    let check = |binary: &Path| {
        let start = Instant::now();
        let mut child = Command::new("timeout")
            .args(["9s", "stdbuf", "-oL"]).arg(binary)
            .envs([("PLAIN_WORKERS", "1"), ("PLAIN_QUEUE_LIMIT", "0"), ("GC_MARKERS", "1")])
            .stdout(Stdio::piped()).spawn().unwrap();
        let mut read = BufReader::new(child.stdout.take().unwrap());
        let mut out = String::new();
        read.read_line(&mut out).unwrap();
        let first = start.elapsed();
        read.read_to_string(&mut out).unwrap();
        assert!(child.wait().unwrap().success(), "{binary:?}");
        let printed: Vec<u32> = out.lines().map(|s| s.parse().unwrap()).collect();
        let expected: Vec<u32> = std::iter::once(2001).chain(1..=1000)
            .chain(std::iter::once(2000)).collect();
        assert_eq!(printed, expected, "{binary:?}");
        first
    };
    let first_stock = check(&stock);
    let first_preview = check(&preview);
    assert!(first_stock >= Duration::from_millis(1800), "stock unexpectedly deferred: {first_stock:?}");
    assert!(first_preview < Duration::from_millis(1500), "preview did not run the ready sibling before the nested timer: {first_preview:?}");
    std::fs::remove_dir_all(dir).unwrap();
}

mod timer_shape {
    use super::*;

    pub(super) fn delay(lam: &E, types: &Types) -> Option<i64> {
        let Ex::Lambda { name, params, captures, body } = &lam.k else { return None };
        let [(inner, outer)] = captures.as_slice() else { return None };
        let Ex::Call { func, args } = &body.k else { return None };
        let [arg] = args.as_slice() else { return None };
        let v = arg.var()?;
        if !params.is_empty() || v.scope != "local" || &v.func != name || v.name != inner.var()?.name
            || types.of(arg).name() != "Int" || types.of(outer).name() != "Int" {
            return None;
        }
        let sig = func.borrow();
        let [param] = sig.params.as_slice() else { return None };
        if sig.dispatch.is_some() || !sig.member_of.borrow().is_empty()
            || !sig.returns || sig.part || sig.uses_bot.get() || types.ret_type(&sig).name() != "Int"
            || types.param_types(&sig)[0].name() != "Int" {
            return None;
        }
        let stmts = sig.body.borrow();
        let [first, last] = stmts.as_slice() else { return None };
        let (St::Eval(wait), St::Return(Some(result))) = (&first.k, &last.k) else { return None };
        let r = result.var()?;
        if r.scope != "local" || r.func != sig.name || &r.name != param { return None; }
        let Ex::Builtin(op, operands) = &wait.k else { return None };
        let [amount, scale] = operands.as_slice() else { return None };
        let (Ex::Num(n), Ex::Num(unit)) = (&amount.k, &scale.k) else { return None };
        if op != "wait" || !matches!(unit, 1 | 1000) { return None; }
        let ms = n.checked_mul(*unit)?;
        (1..=60_000).contains(&ms).then_some(ms)
    }

    pub(super) fn budget(lam: &E, types: &Types) -> Option<(i64,i64)> {
        let Ex::Lambda { name, params, captures, body } = &lam.k else { return None };
        let [(inner, outer)] = captures.as_slice() else { return None };
        let Ex::Call { func, args } = &body.k else { return None };
        let [arg] = args.as_slice() else { return None };
        let v = arg.var()?;
        if !params.is_empty() || v.scope != "local" || &v.func != name || v.name != inner.var()?.name
            || types.of(arg).name() != "Int" || types.of(outer).name() != "Int" {
            return None;
        }
        let sig = func.borrow();
        let [param] = sig.params.as_slice() else { return None };
        if sig.dispatch.is_some() || !sig.member_of.borrow().is_empty()
            || !sig.returns || sig.part || sig.uses_bot.get() || types.ret_type(&sig).name() != "Int"
            || types.param_types(&sig)[0].name() != "Int" {
            return None;
        }
        let stmts = sig.body.borrow();
        let [first, second, last] = stmts.as_slice() else { return None };
        let (St::Eval(a), St::Eval(b), St::Return(Some(result))) = (&first.k, &second.k, &last.k) else { return None };
        let r = result.var()?;
        if r.scope != "local" || r.func != sig.name || &r.name != param { return None; }
        let delay = |wait: &E| -> Option<i64> {
            let Ex::Builtin(op, operands) = &wait.k else { return None };
            let [amount, scale] = operands.as_slice() else { return None };
            let (Ex::Num(n), Ex::Num(unit)) = (&amount.k, &scale.k) else { return None };
            if op != "wait" || !matches!(unit, 1 | 1000) { return None; }
            let ms = n.checked_mul(*unit)?;
            (1..=60_000).contains(&ms).then_some(ms)
        };
        Some((delay(a)?,delay(b)?))
    }

    #[cfg(test)]
    fn probe(duration: &str, result: &str, arg: &str) -> Option<i64> {
        let src = format!("to find the delayed of a number\n  wait {duration}.\n  give back {result}.\nthat's all.\nset seed to 10.\nset timer to the delayed of {arg}, in the background.\nsay the result of timer.\n");
        let (mut prog, funcs) = crate::parser::parse_program(&src, "timer.eng", &mut crate::Lexicon::load(), false).unwrap();
        let types = crate::types::check(&mut prog, &funcs).unwrap();
        let jobs = background_lambdas(&prog);
        assert_eq!(jobs.len(), 1);
        delay(&jobs[0], &types)
    }

    #[test]
    fn captured_int() {
        assert_eq!(probe("1 millisecond", "the number", "seed"), Some(1));
        assert_eq!(probe("60 seconds", "the number", "seed"), Some(60000));
    }

    #[test]
    fn fallback() {
        for d in ["0 seconds", "60001 milliseconds", "0.5 seconds", "the number seconds", "1 second.\n  wait 1 second"] {
            assert_eq!(probe(d, "the number", "seed"), None, "{d}");
        }
        assert_eq!(probe("1 second", "the number + 1", "seed"), None);
        assert_eq!(probe("1 second", "the number", "10"), None);
    }
}


#[cfg(test)]
#[test]
fn private_physical_cpu_emit() {
    let Some(dir) = std::env::var_os("PLAIN_PRIVATE_PROBE_TEST_DIR") else { return; };
    let dir = std::path::PathBuf::from(dir);
    let src = std::fs::read_to_string(dir.join("case.eng")).unwrap();
    let p = crate::compile_source(&src, "case.eng").unwrap();
    for (name, cpu, physical) in [("ordinary", false, false), ("profile", true, false), ("physical", true, true)] {
        let mut gen = Gen::new(&p.prog, &p.types, "case.eng");
        gen.cpu = cpu;
        gen.cpu_physical_probe = physical;
        std::fs::write(dir.join(format!("{name}-rust.ll")), gen.module().unwrap()).unwrap();
    }
}


#[cfg(all(test, target_os = "linux"))]
#[test]
fn private_http_literal_emit() {
    let fixture = include_str!("../../tests/fixtures/http_literal_probe.eng");
    let expected = include_str!("../../tests/fixtures/http_literal_probe.ir");
    let verify = |source: &str, selected: bool, instrumented: bool| {
        let p = crate::compile_source(source, "case.eng").unwrap();
        let emit_with = |probe| {
            let mut gen = Gen::new(&p.prog, &p.types, "case.eng");
            gen.http_probe = probe;
            if instrumented { gen.profile_line = Some(2); }
            gen.module().unwrap()
        };
        let stock = emit_with(false);
        let opted = emit_with(true);
        if !selected {
            assert_eq!(stock, opted);
            return;
        }
        assert!(!stock.contains("pl_job_start_http_probe"));
        let lines: Vec<_> = opted.lines().filter(|line| line.contains("pl_job_start_http_probe")).collect();
        let abi: Vec<_> = expected.lines().collect();
        assert_eq!(lines.len(), abi.len());
        for (line, fragment) in lines.iter().zip(abi) { assert!(line.contains(fragment), "{line}"); }
        if let Some(dir) = std::env::var_os("PLAIN_PRIVATE_PROBE_TEST_DIR") {
            let dir = std::path::PathBuf::from(dir);
            std::fs::write(dir.join("http-stock-rust.ll"), stock).unwrap();
            std::fs::write(dir.join("http-opt-rust.ll"), opted).unwrap();
        }
    };
    verify(fixture, true, false);
    verify(fixture, false, true);
    verify(&fixture.replace(", in the background.", ".").replace("the result of job", "job"), false, false);
    verify(&fixture.replace("127.0.0.1", "example.test"), false, false);
    verify(&fixture.replace(":8123/", ":08123/"), false, false);
    verify(&fixture.replace(":8123/", ":65536/"), false, false);
    verify(&fixture.replace("into page.", "into page, trying 2 times."), false, false);
    verify(&fixture.replace("into page.", "into page, with the header \"X-Test\" set to \"probe\"."), false, false);
}

#[cfg(all(test, target_os = "linux"))]
#[test]
fn private_http_native_control() {
    let Some(dir) = std::env::var_os("PLAIN_PRIVATE_HTTP_NATIVE_DIR") else { return; };
    let dir = std::path::PathBuf::from(dir);
    let src = std::fs::read_to_string(dir.join("case.eng")).unwrap();
    let p = crate::compile_source(&src, "case.eng").unwrap();
    let mut gen = Gen::new(&p.prog, &p.types, "case.eng");
    gen.http_probe = std::env::var_os("PLAIN_PRIVATE_HTTP_NATIVE_ON").is_some();
    let ir = gen.module().unwrap();
    assert_eq!(ir.matches("call ptr @pl_job_start_http_probe(").count(), if gen.http_probe { 2 } else { 0 });
    std::fs::write(dir.join("rust.ll"), &ir).unwrap();
    build_native(&p.prog, &ir, &dir.join("case"), false, None, None).unwrap();
}


#[cfg(test)]
#[test]
fn local_slot_index_preserves_owner_type_and_order() {
    let src = r#"to find the zephyrcount of a number
  set zebra to the number + 1.
  set aardvark to zebra + 10.
  give back aardvark.
that's all.
to find the zephyrdecorate of a text
  set zebra to the text and then "!".
  set aardvark to zebra and then "?".
  give back aardvark.
that's all.
set amount to 2.
set transform to a function that turns zebra into zebra + amount.
say transform applied to 4.
say the zephyrcount of 2.
say the zephyrdecorate of "ok".
"#;
    let p = crate::compile_source(src, "locals.eng").unwrap();
    let mut gen = Gen::new(&p.prog, &p.types, "locals.eng");
    let old = p.types.variables("local");
    let owners: HashSet<_> = old.iter().map(|(_, f, _)| f.as_str()).collect();
    assert_eq!(owners.len(), 3);
    assert_eq!(gen.locals_by_owner.len(), owners.len());
    for owner in owners {
        let slots = &gen.locals_by_owner[owner];
        let expected: Vec<_> = old.iter().filter(|(_, f, _)| f == owner)
            .map(|(n, _, t)| (n.as_str(), p.types.words(t))).collect();
        let actual: Vec<_> = slots.iter().map(|(n,t)| (n.as_str(),p.types.words(t))).collect();
        assert_eq!(actual, expected);
    }
    let ir = gen.module().unwrap();
    assert!(ir.contains("%l.zebra = alloca i64"));
    assert!(ir.contains("%l.zebra = alloca ptr"));
}
