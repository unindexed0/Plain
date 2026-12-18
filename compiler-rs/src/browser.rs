//! Browser-only console target. Real checked Core in, a capability-free Wasm module out.
use crate::core::{Ex, St, E, S};
use crate::syntax::{EngError, Res};
use crate::types::{Ty, Types};
use serde_json::{json, Value};
use std::collections::HashMap;

const FILE: &str = "program.eng";
const MAX_SOURCE: usize = 8 * 1024;
const MAX_CONSOLE_OUTPUT: usize = 64 * 1024;

fn problem(line: u32, message: &str) -> EngError {
    EngError::new(message, line, FILE)
}

fn action(source: &str, mode: u32) -> Res<Value> {
    if source.len() > MAX_SOURCE {
        return Err(problem(0, "The offline editor accepts at most 8192 UTF-8 bytes."));
    }
    // Match the parser's physical sentence boundaries, not lines or raw substrings.
    for sentence in crate::syntax::split_sentences(source, FILE)? {
        if crate::parser::starts_with_word(&sentence.text, &["use"]) {
            return Err(problem(sentence.line, "Offline programs cannot use other files or packages."));
        }
    }
    let p = crate::compile_source(source, FILE)?;
    match mode {
        0 => Ok(json!({"ok": true})),
        1 => Ok(json!({"ok": true, "explain": crate::explain::explain(&p.prog, &p.types, FILE)})),
        2 => {
            let mut emit = Emitter { types: &p.types, code: vec![], texts: vec![],
                vars: HashMap::new(), locals: 0 };
            if let Err(err)=emit.body(&p.prog) { return interpret(&p.prog).ok_or(err); }
            let wasm = emit.finish();
            Ok(json!({"ok": true, "wasm": wasm, "texts": emit.texts}))
        }
        _ => Err(problem(0, "Unknown offline compiler action.")),
    }
}

fn uint(out: &mut Vec<u8>, mut n: usize) {
    while n >= 128 {
        out.push((n as u8 & 127) | 128);
        n >>= 7;
    }
    out.push(n as u8);
}

fn signed(out: &mut Vec<u8>, mut n: i64) {
    loop {
        let b = (n as u8) & 127;
        n >>= 7;
        if (n == 0 && b & 64 == 0) || (n == -1 && b & 64 != 0) {
            out.push(b);
            break;
        }
        out.push(b | 128);
    }
}

fn section(out: &mut Vec<u8>, kind: u8, data: &[u8]) {
    out.push(kind);
    uint(out, data.len());
    out.extend_from_slice(data);
}

struct Emitter<'a> {
    types: &'a Types,
    code: Vec<u8>,
    texts: Vec<String>,
    vars: HashMap<String, usize>,
    locals: usize, // All locals are signed 64-bit; booleans exist only on the stack.
}

impl Emitter<'_> {
    fn local(&mut self) -> usize {
        let old = self.locals;
        self.locals += 1;
        old
    }

    fn op(&mut self, opcode: u8, index: usize) {
        self.code.push(opcode);
        uint(&mut self.code, index);
    }

    fn int(&mut self, value: i64) {
        self.code.push(0x42);
        signed(&mut self.code, value);
    }

    fn name(&self, e: &E, name: &str) -> bool {
        matches!(self.types.of(e), Ty::C(t) if t.name == name)
    }

    fn unsupported(line: u32) -> EngError {
        problem(line, "The offline Run target supports only a subset of whole-number, list, and function programs. No files, network, foreign code or input.")
    }

    fn integer(&mut self, e: &E, line: u32) -> Res<()> {
        if !self.name(e, "Int") {
            return Err(Self::unsupported(line));
        }
        match &e.k {
            Ex::Num(n) => self.int(*n),
            Ex::Var(v) if v.scope == "global" => {
                let id = *self.vars.get(&v.name).ok_or_else(|| Self::unsupported(line))?;
                self.op(0x20, id);
            }
            Ex::Bin(op, l, r) if matches!(op.as_str(), "/" | "%") => {
                // Native signed division truncates toward zero and wraps MIN / -1.
                // Wasm i64.div_s would trap for that input; explicitly preserve native behavior.
                let a = self.local();
                let b = self.local();
                self.integer(l, line)?;
                self.op(0x21, a);
                self.integer(r, line)?;
                self.op(0x22, b);
                self.code.extend_from_slice(&[0x50, 0x04, 0x40, 0x41]);
                signed(&mut self.code, -i64::from(line)); // Negative text indices carry the authored arithmetic-error line.
                self.op(0x10, 1);
                self.code.push(0x0b);
                self.op(0x20, b);
                self.int(-1);
                self.code.extend_from_slice(&[0x51, 0x04, 0x7e]);
                self.int(0);
                if op == "/" {
                    self.op(0x20, a);
                    self.code.push(0x7d);
                }
                self.code.push(0x05);
                self.op(0x20, a);
                self.op(0x20, b);
                self.code.push(if op == "/" { 0x7f } else { 0x81 });
                self.code.push(0x0b);
            }
            Ex::Bin(op, l, r) => {
                let ins = match op.as_str() {
                    "+" => 0x7c, "-" => 0x7d, "*" => 0x7e,
                    _ => return Err(Self::unsupported(line)),
                };
                self.integer(l, line)?;
                self.integer(r, line)?;
                self.code.push(ins);
            }
            _ => return Err(Self::unsupported(line)),
        }
        Ok(())
    }

    fn condition(&mut self, e: &E, line: u32) -> Res<()> {
        match &e.k {
            Ex::Truth | Ex::BoolLit(true) => self.code.extend_from_slice(&[0x41, 1]),
            Ex::BoolLit(false) => self.code.extend_from_slice(&[0x41, 0]),
            Ex::Logic(op, args) if op == "not" && args.len() == 1 => {
                self.condition(&args[0], line)?;
                self.code.push(0x45);
            }
            Ex::Logic(op, args) if matches!(op.as_str(), "and" | "or") && !args.is_empty() => {
                self.condition(&args[0], line)?;
                for arg in &args[1..] {
                    self.code.extend_from_slice(&[0x04, 0x7f]);
                    if op == "and" {
                        self.condition(arg, line)?;
                        self.code.extend_from_slice(&[0x05, 0x41, 0]);
                    } else {
                        self.code.extend_from_slice(&[0x41, 1, 0x05]);
                        self.condition(arg, line)?;
                    }
                    self.code.push(0x0b);
                }
            }
            Ex::Cmp { op, left, right, .. } => {
                let ins = match op.as_str() {
                    "==" => 0x51, "!=" => 0x52, "<" => 0x53,
                    ">" => 0x55, "<=" => 0x57, ">=" => 0x59,
                    _ => return Err(Self::unsupported(line)),
                };
                self.integer(left, line)?;
                self.integer(right, line)?;
                self.code.push(ins);
            }
            _ => return Err(Self::unsupported(line)),
        }
        Ok(())
    }

    fn body(&mut self, body: &[S]) -> Res<()> {
        for s in body {
            let line = s.line;
            match &s.k {
                St::Assign { target, expr } => {
                    let Ex::Var(v) = &target.k else { return Err(Self::unsupported(line)); };
                    if v.scope != "global" || !self.name(target, "Int") {
                        return Err(Self::unsupported(line));
                    }
                    self.integer(expr, line)?;
                    let id = if let Some(&id) = self.vars.get(&v.name) { id } else {
                        let id = self.local();
                        self.vars.insert(v.name.clone(), id);
                        id
                    };
                    self.op(0x21, id);
                }
                St::Print(parts) => {
                    for part in parts {
                        if let Ex::Text(text) = &part.k {
                            // Native console prints C strings.
                            let text = text.split('\0').next().unwrap_or_default();
                            let id = self.texts.len();
                            self.code.push(0x41);
                            signed(&mut self.code, id as i64);
                            self.texts.push(text.to_owned());
                            self.op(0x10, 1);
                        } else {
                            self.integer(part, line)?;
                            self.op(0x10, 0);
                        }
                    }
                    self.op(0x10, 2);
                }
                St::If { cond, then, else_ } => {
                    self.condition(cond, line)?;
                    self.code.extend_from_slice(&[0x04, 0x40]);
                    let before = self.vars.clone();
                    self.body(&then.borrow())?;
                    self.vars.clone_from(&before);
                    if let Some(other) = &*else_.borrow() {
                        self.code.push(0x05);
                        self.body(other)?;
                        self.vars.clone_from(&before);
                    }
                    self.code.push(0x0b);
                }
                St::While { cond, body } => {
                    self.code.extend_from_slice(&[0x02, 0x40, 0x03, 0x40]);
                    self.condition(cond, line)?;
                    self.code.extend_from_slice(&[0x45, 0x0d, 1]);
                    let before = self.vars.clone();
                    self.body(&body.borrow())?;
                    self.vars = before;
                    self.code.extend_from_slice(&[0x0c, 0, 0x0b, 0x0b]);
                }
                St::Repeat { count, body } => {
                    let left = self.local();
                    self.integer(count, line)?;
                    self.op(0x21, left);
                    self.code.extend_from_slice(&[0x02, 0x40, 0x03, 0x40]);
                    self.op(0x20, left);
                    self.int(0);
                    self.code.extend_from_slice(&[0x57, 0x0d, 1]);
                    let before = self.vars.clone();
                    self.body(&body.borrow())?;
                    self.vars = before;
                    self.op(0x20, left);
                    self.int(1);
                    self.code.push(0x7d);
                    self.op(0x21, left);
                    self.code.extend_from_slice(&[0x0c, 0, 0x0b, 0x0b]);
                }
                _ => return Err(Self::unsupported(line)),
            }
        }
        Ok(())
    }

    fn finish(&mut self) -> Vec<u8> {
        let mut module = b"\0asm\x01\0\0\0".to_vec();
        section(&mut module, 1, &[3, 0x60, 1, 0x7e, 0, 0x60, 1, 0x7f, 0, 0x60, 0, 0]);
        let mut imports = vec![3];
        for (index, name) in [b"number".as_slice(), b"text", b"line"].into_iter().enumerate() {
            imports.extend_from_slice(&[4, b'h', b'o', b's', b't', name.len() as u8]);
            imports.extend_from_slice(name);
            imports.extend_from_slice(&[0, index as u8]); // Function and its signature.
        }
        section(&mut module, 2, &imports);
        section(&mut module, 3, &[1, 2]); // One () -> () function.
        section(&mut module, 7, &[1, 3, b'r', b'u', b'n', 0, 3]);
        let mut body = vec![1];
        uint(&mut body, self.locals);
        body.push(0x7e);
        body.append(&mut self.code);
        body.push(0x0b);
        let mut code = vec![1];
        uint(&mut code, body.len());
        code.append(&mut body);
        section(&mut module, 10, &code);
        module
    }
}

#[cfg(all(target_arch = "wasm32", target_os = "unknown"))]
mod interface {
    use super::*;
    use std::cell::RefCell;

    thread_local! {
        static INPUT: RefCell<[u8; MAX_SOURCE]> = const { RefCell::new([0; MAX_SOURCE]) };
        static OUTPUT: RefCell<Vec<u8>> = const { RefCell::new(Vec::new()) };
    }

    #[no_mangle]
    pub extern "C" fn plain_browser_input() -> *mut u8 {
        INPUT.with(|p| p.borrow_mut().as_mut_ptr())
    }

    #[no_mangle]
    pub extern "C" fn plain_browser_request(size: usize, mode: u32) -> usize {
        let result = INPUT.with(|p| {
            let p = p.borrow();
            let source = p.get(..size).and_then(|b| std::str::from_utf8(b).ok())
                .ok_or_else(|| problem(0, "Invalid or oversized UTF-8 program."))?;
            action(source, mode)
        });
        let result = result.unwrap_or_else(|error| {
            json!({"ok": false, "line": error.line, "message": error.message})
        });
        OUTPUT.with(|p| {
            let bytes = serde_json::to_vec(&result).expect("JSON values serialize");
            let size = bytes.len();
            *p.borrow_mut() = bytes;
            size
        })
    }

    #[no_mangle]
    pub extern "C" fn plain_browser_output() -> *const u8 {
        OUTPUT.with(|p| p.borrow().as_ptr())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn authored_frontend_and_target() {
        let source = "set total to 3.\nrepeat 2 times:\n  set total to total plus 4.\nsay \"Total: \" and then total.\n";
        assert_eq!(action(source, 0).unwrap()["ok"], true);
        assert!(action(source, 1).unwrap()["explain"].as_str().unwrap().contains("total"));
        let artifact = action(source, 2).unwrap();
        assert_eq!(artifact["wasm"][0], 0);
        assert_eq!(artifact["texts"][0], "Total: ");
        assert!(action("say \"valid\". use \"outside.eng\".", 0).unwrap_err().message.contains("cannot use"));
        assert!(action("write \"bad\" to file \"target\".", 2).is_err());
    }
}

// The fallback executes checked Core inside the same import-free, memory-capped
// Wasm instance. No source-to-JS bridge, ambient I/O, or calls to host libraries.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Currency {
    Dollars,
    Euros,
    Yen,
}

impl Currency {
    fn unit(self) -> &'static str {
        match self {
            Self::Dollars => "dollars",
            Self::Euros => "euros",
            Self::Yen => "yen",
        }
    }

    fn scale(self) -> i64 {
        if self == Self::Yen { 1 } else { 100 }
    }
}

type Frame = HashMap<String,Datum>;
#[derive(Clone)]
enum Datum {
    Money(i64, Currency), MoneyPart(i64, i64, Currency),
    JsonBool(bool), JsonDecimal(f64), Ratio(i64, i64), Decimal(f64), Int(i64), Text(String), List(Vec<Datum>), Record(crate::core::Kind, Frame), Closure(E,Frame),
}
use Datum::*;
fn key(e:&E)->Option<String>{
    if let Ex::Var(v)=&e.k {Some(v.name.clone())} else {None}
}
fn number(d:Datum)->Option<i64>{if let Int(n)=d {Some(n)}else{None}}
fn condition(d: Datum) -> Option<bool> {
    match d {
        JsonBool(value) => Some(value),
        Int(value) => Some(value != 0),
        _ => None,
    }
}
fn list(d:Datum)->Option<Vec<Datum>>{if let List(l)=d{Some(l)}else{None}}
fn ratio_parts(d: Datum) -> Option<(i128, i128)> {
    match d {
        Ratio(n, d) => Some((n.into(), d.into())),
        Int(n) if n != i64::MIN => Some((n.into(), 1)),
        _ => None,
    }
}

fn exact_text(n: i64, d: i64) -> String {
    let mut prime = d;
    for factor in [2, 5] {
        while prime % factor == 0 {
            prime /= factor;
        }
    }
    if prime != 1 {
        return format!("{n}/{d}");
    }
    let sign = if n < 0 { "-" } else { "" };
    let n = i128::from(n).abs();
    let d = i128::from(d);
    let mut text = format!("{sign}{}", n / d);
    let mut rem = n % d;
    if rem != 0 {
        text.push('.');
    }
    while rem != 0 {
        let digit = rem * 10;
        text.push((b'0' + (digit / d) as u8) as char);
        rem = digit % d;
    }
    text
}

fn away(n: i128, d: i128) -> i128 {
    n / d + if (n % d).abs() * 2 >= d { n.signum() } else { 0 }
}

fn show(d:Datum)->Option<String>{
    Some(match d{
        Money(n, currency) => {
            let unit = currency.unit();
            if currency.scale() == 1 {
                format!("{n} {unit}")
            } else {
                let sign = if n < 0 { "-" } else { "" };
                let magnitude = n.unsigned_abs();
                format!("{sign}{}.{:02} {unit}", magnitude / 100, magnitude % 100)
            }
        }
        MoneyPart(..) => return None,
        Ratio(n, d) => exact_text(n, d),
        Decimal(n) if n.abs() < 1e6 && (n * 2.).fract() == 0. => crate::pyfmt::float_repr(n),
        Decimal(_) => return None,
        JsonBool(v)=>v.to_string(),JsonDecimal(v)=>format!("{v:.1}"),Int(n)=>n.to_string(),Text(t)=>t,Closure(..)=>"function".into(),
        Record(..)=>return None,
        List(l)=>{
            if l.is_empty(){return None}
            let mut s=String::new();
            let n=l.len();
            for(i,item) in l.into_iter().enumerate(){
                if i>0{s.push_str(if i+1==n{" and "}else{", "})}
                s.push_str(&show(item)?);
            }
            s
        }
    })
}
// The offline subset reads complete JSON documents but never reserializes a
// selected fragment. Keep both scan work and recursion bounded before parsing.
fn json_ws(s: &str) -> &str {
    s.trim_start_matches([' ', '\r', '\n', '\t'])
}

fn json_token<'a, T: serde_core::Deserialize<'a>>(s: &'a str) -> Option<(T, &'a str)> {
    let mut tokens = serde_json::Deserializer::from_str(s).into_iter::<T>();
    let value = tokens.next()?.ok()?;
    Some((value, json_ws(s.get(tokens.byte_offset()..)?)))
}

fn json_raw(s: &str) -> Option<(&str, &str)> {
    let (value, rest) = json_token::<&serde_json::value::RawValue>(s)?;
    Some((value.get(), rest))
}

fn json_member(s: &str) -> Option<(String, &str, &str)> {
    let (key, rest) = json_token::<String>(s)?;
    let (value, rest) = json_raw(json_ws(rest.strip_prefix(':')?))?;
    Some((key, value, rest))
}

// The caller validates the entire document first, so an absent segment is
// distinct from a malformed document or a denied browser capability.
fn json_path_segment<'a>(fragment: &'a str, part: &str) -> Option<&'a str> {
    if let Some(array) = fragment.strip_prefix('[') {
        if part.is_empty() || part.len() > 9 || !part.bytes().all(|b| b.is_ascii_digit()) {
            return None;
        }
        let index = part.parse::<usize>().ok()?.checked_sub(1)?;
        let mut tail = json_ws(array);
        for _ in 0..index {
            tail = json_ws(json_raw(tail)?.1.strip_prefix(',')?);
        }
        Some(json_raw(tail)?.0)
    } else {
        let mut tail = json_ws(fragment.strip_prefix('{')?);
        while !tail.starts_with('}') {
            let (key, value, rest) = json_member(tail)?;
            if key == part {
                return Some(value);
            }
            tail = json_ws(rest.strip_prefix(',')?);
        }
        None
    }
}

// None means the preview does not implement the operation in this case.
// Err is a Plain error detected on validated input, not a preview limitation.
fn json_preview(raw: &str, path: &str, op: &str) -> Option<Result<Datum, String>> {
    if raw.len() > 4096 || path.len() > 4096 || path.contains('\0') {
        return None;
    }
    // Validate both UTF-8 string decoding and the structural budget, skipping
    // complete string tokens before counting braces and brackets.
    let mut cursor = raw;
    let mut containers = 0;
    loop {
        let boundary = cursor.find('"').unwrap_or(cursor.len());
        containers += cursor[..boundary].bytes().filter(|b| matches!(b, b'{' | b'[')).count();
        if containers > 32 { return None; }
        if boundary == cursor.len() { break; }
        let (text, rest) = json_token::<String>(&cursor[boundary..])?;
        if text.contains('\0') { return None; }
        cursor = rest;
    }
    let (mut fragment, rest) = json_raw(json_ws(raw))?;
    if !rest.is_empty() { return None; }
    if !path.is_empty() {
        for part in path.split('.') {
            match json_path_segment(fragment, part) {
                Some(value) => fragment = value,
                None if op == "json_shape" => return Some(Ok(Text("missing".into()))),
                None => return None,
            }
        }
    }
    if op == "json_int" {
        return match fragment.parse::<i64>() {
            Ok(value) => Some(Ok(Int(value))),
            Err(_) if fragment.as_bytes().first().is_some_and(|b| *b == b'-' || b.is_ascii_digit()) => {
                Some(Err(format!(
                    "At \"{path}\" there is {fragment}, which is not a whole number."
                )))
            }
            Err(_) => None,
        };
    }
    let value = match op {
        "json_bool" => Some(JsonBool(fragment.parse().ok()?)),
        "json_float" => {
            let n: f64 = fragment.parse().ok()?;
            // Limit preview display to values formatted identically by both
            // native frontends; other decimals are not implemented here.
            if !n.is_finite() || n.abs() >= 1e6 || n.fract().abs() != 0.5 {
                return None;
            }
            Some(JsonDecimal(n))
        }
        "json_shape" => Some(Text(match fragment.as_bytes().first()? {
            b'{' => "object", b'[' => "list", b'"' => "text", b't'|b'f' => "yes/no", b'n' => "nothing", _ => "number",
        }.into())),
        "json_items" => {
            let mut tail = json_ws(fragment.strip_prefix('[')?);
            let mut items = Vec::new();
            while !tail.starts_with(']') {
                if items.len() == 64 { return None; }
                let (value, rest) = json_raw(tail)?;
                items.push(Text(value.into()));
                if rest.starts_with(']') { break; }
                tail = json_ws(rest.strip_prefix(',')?);
            }
            Some(List(items))
        }
        "json_text" => Some(Text(serde_json::from_str(fragment).ok()?)),
        "json_json" => Some(Text(fragment.to_owned())),
        "json_keys" => {
            let mut tail = json_ws(fragment.strip_prefix('{')?);
            let mut keys = Vec::new();
            while !tail.starts_with('}') {
                let (key, _, rest) = json_member(tail)?;
                keys.push(Text(key));
                if rest.starts_with('}') { break; }
                tail = json_ws(rest.strip_prefix(',')?);
            }
            Some(List(keys))
        }
        _ => None,
    };
    Some(Ok(value?))
}

#[derive(Default)]
struct CoreRun {
    line: std::cell::Cell<u32>,
    division_by_zero: std::cell::Cell<Option<u32>>,
    output_limit: std::cell::Cell<bool>,
    pending_json_error: std::cell::RefCell<Option<(u32, String)>>,
    caught_json_error: std::cell::RefCell<Option<String>>,
    exact_limit: std::cell::Cell<Option<u32>>,
    money_limit: std::cell::Cell<Option<u32>>,
}

impl CoreRun {
fn money_too_large(&self) -> Option<Datum> {
    self.money_limit.set(Some(self.line.get()));
    None
}

fn money(&self, cents: i128, currency: Currency) -> Option<Datum> {
    match i64::try_from(cents) {
        Ok(cents) => Some(Money(cents, currency)),
        Err(_) => self.money_too_large(),
    }
}

fn money_part(&self, mut n: i128, mut d: i128, currency: Currency) -> Option<Datum> {
    if d == 0 {
        self.division_by_zero.set(Some(self.line.get()));
        return None;
    }
    if d < 0 {
        n = -n;
        d = -d;
    }
    let (mut a, mut b) = (n.abs(), d);
    while b != 0 {
        (a, b) = (b, a % b);
    }
    match (i64::try_from(n / a), i64::try_from(d / a)) {
        (Ok(n), Ok(d)) if n != i64::MIN => Some(MoneyPart(n, d, currency)),
        _ => self.money_too_large(),
    }
}

fn exact_too_large(&self) -> Option<Datum> {
    self.exact_limit.set(Some(self.line.get()));
    None
}

fn ratio_op(&self, op: &str, left: Datum, right: Datum) -> Option<Datum> {
    let (a, b) = ratio_parts(left)?;
    let (c, d) = ratio_parts(right)?;
    // Components exclude i64::MIN, so even the sum of two cross products fits i128.
    let (mut n, mut q) = match op {
        "+" => (a * d + c * b, b * d),
        "-" => (a * d - c * b, b * d),
        "*" => (a * c, b * d),
        "/" => (a * d, b * c),
        _ => return None,
    };
    if q == 0 {
        self.division_by_zero.set(Some(self.line.get()));
        return None;
    }
    if q < 0 {
        n = -n;
        q = -q;
    }
    let (mut x, mut y) = (n.abs(), q);
    while y != 0 {
        (x, y) = (y, x % y);
    }
    match (i64::try_from(n / x), i64::try_from(q / x)) {
        (Ok(n), Ok(d)) if n != i64::MIN => Some(Ratio(n, d)),
        _ => self.exact_too_large(),
    }
}

fn invoke(&self, d:Datum,args:Vec<Datum>)->Option<Datum>{
    let Closure(e,mut f)=d else{return None};
    let Ex::Lambda{params,body,..}=&e.k else{return None};
    if args.len()!=params.len(){return None}
    f.extend(params.iter().cloned().zip(args));
    self.eval(body,&mut f)
}
fn eval(&self, e:&E,f:&mut Frame)->Option<Datum>{
    Some(match &e.k{
        Ex::Builtin(op,args) if matches!(op.as_str(), "json_text" | "json_json" | "json_keys" | "json_bool" | "json_int" | "json_float" | "json_shape" | "json_items") && args.len() == 2 => {
            let Text(path) = self.eval(&args[0], f)? else { return None; };
            let Text(raw) = self.eval(&args[1], f)? else { return None; };
            match json_preview(&raw, &path, op)? {
                Ok(value) => value,
                Err(message) => {
                    self.pending_json_error.replace(Some((self.line.get(), message)));
                    return None;
                }
            }
        }
        Ex::ErrorText => Text(self.caught_json_error.borrow().as_ref()?.clone()),
        Ex::Builtin(op, args) if op == "error_kind" && args.is_empty()
            && self.caught_json_error.borrow().is_some() => Text("json".into()),
        Ex::ToMoney { expr, currency, digits, source, cents, .. } => {
            let currency = match (currency.as_str(), *digits) {
                ("usd", 2) => Currency::Dollars,
                ("eur", 2) => Currency::Euros,
                ("jpy", 0) => Currency::Yen,
                _ => return None,
            };
            match source.borrow().as_str() {
                "written" => Money(cents.get(), currency),
                "int" => {
                    let n = i128::from(number(self.eval(expr, f)?)?);
                    self.money(n * i128::from(currency.scale()), currency)?
                }
                _ => return None,
            }
        }
        Ex::Builtin(op, args) if op == "sum" && args.len() == 1 => {
            let values = list(self.eval(&args[0], f)?)?;
            let Money(_, currency) = *values.first()? else { return None; };
            let mut total = 0_i128;
            for value in values {
                let Money(cents, unit) = value else { return None; };
                if unit != currency { return None; }
                total += i128::from(cents);
            }
            self.money(total, currency)?
        }
        Ex::Builtin(op, args) if op == "pad" && args.len() == 2 => {
            let Text(mut text) = self.eval(&args[0], f)? else { return None; };
            let width = number(self.eval(&args[1], f)?)?;
            if !text.is_ascii() || !(0..=1024).contains(&width) { return None; }
            let extra = (width as usize).saturating_sub(text.len());
            text.extend(std::iter::repeat_n(' ', extra));
            Text(text)
        }
        Ex::Builtin(op, args) if op == "to_json" && args.len() == 1 => {
            let Money(n, currency) = self.eval(&args[0], f)? else { return None; };
            let scale = currency.scale();
            // Stay in the fixed-spelling intersection of Python JSON and the native writer.
            if n.unsigned_abs() > 99999999 || (n != 0 && n % (scale * 10) == 0) { return None; }
            Text(crate::pyfmt::float_repr(n as f64 / scale as f64))
        }
        Ex::Dec(n) => Decimal(*n),
        Ex::Builtin(op, args) if op == "to_exact" && args.len() == 1 => {
            let value = self.eval(&args[0], f)?;
            let parts = match value {
                Int(n) if n != i64::MIN => Some((n, 1)),
                Int(_) => return None,
                Ratio(n, d) => Some((n, d)),
                Decimal(n) if matches!(&args[0].k, Ex::Dec(_)) => {
                    crate::llvm::exact_of(&crate::pyfmt::float_repr(n))
                }
                Text(text) => {
                    // Reject syntax outside the preview's bounded decimal input subset.
                    if text.len() > 17 || !text.bytes().any(|b| b.is_ascii_digit())
                        || !text.bytes().all(|b| b.is_ascii_digit() || b == b'.')
                        || text.matches('.').count() > 1 {
                        return None;
                    }
                    crate::llvm::exact_of(&text)
                }
                _ => return None,
            };
            match parts {
                Some((n, d)) => Ratio(n, d),
                None => return self.exact_too_large(),
            }
        }
        Ex::Builtin(op, args) if op == "to_float" && args.len() == 1 => {
            let Ratio(n, d) = self.eval(&args[0], f)? else { return None; };
            if n.abs() > 999999 || !matches!(d, 1 | 2) {
                return None;
            }
            Decimal(n as f64 / d as f64)
        }
        Ex::Builtin(op, args) if op == "decimals" && args.len() == 2 => {
            let Ratio(n, d) = self.eval(&args[0], f)? else { return None; };
            let places = number(self.eval(&args[1], f)?)?.clamp(0, 18) as usize;
            let scale = 10_i128.pow(places as u32);
            let q = away(i128::from(n) * scale, i128::from(d));
            let mag = q.abs();
            let sign = if q < 0 { "-" } else { "" };
            Text(if places == 0 {
                q.to_string()
            } else {
                format!("{sign}{}.{:0places$}", mag / scale, mag % scale)
            })
        }
        Ex::Builtin(op, args) if matches!(op.as_str(), "round" | "round_up" | "round_down") && args.len() == 1 => {
            match self.eval(&args[0], f)? {
                MoneyPart(n, d, currency) => {
                    let (n, d) = (i128::from(n), i128::from(d));
                    let (q, r) = (n / d, n % d);
                    let cents = match op.as_str() {
                        "round_up" => q + i128::from(r > 0),
                        "round_down" => q - i128::from(r < 0),
                        _ => away(n, d),
                    };
                    self.money(cents, currency)?
                }
                Ratio(n, d) if op == "round" && n.abs() <= (1_i64 << 53) => {
                    // The reference rounds through a binary64 intermediate.
                    Int(i64::try_from(away(n.into(), d.into())).ok()?)
                }
                _ => return None,
            }
        }
        Ex::Num(n)=>Int(*n), Ex::Text(t)=>Text(t.clone()),
        Ex::Var(v)=>f.get(&v.name)?.clone(),
        Ex::ListLit(xs)=>List(xs.iter().map(|x|self.eval(x,f)).collect::<Option<_>>()?),
        // Only fully initialized records with scalar fields. No inheritance,
        // default initialization, field assignment or command dispatch here.
        Ex::New(kind, values) if kind.parent.is_empty() && kind.members.is_empty()
            && values.len() == kind.fields.len() => {
            let mut fields = Frame::new();
            for (field, value) in values {
                if !kind.fields.contains(field) { return None; }
                let value = self.eval(value, f)?;
                if !matches!(value, Int(_) | Text(_) | Money(..)) || fields.insert(field.clone(), value).is_some() {
                    return None;
                }
            }
            Record(kind.clone(), fields)
        }
        Ex::Field { obj, field, kind, .. } => {
            let Record(actual, fields) = self.eval(obj, f)? else { return None; };
            if !std::rc::Rc::ptr_eq(&actual, kind.borrow().as_ref()?) { return None; }
            fields.get(field)?.clone()
        }
        Ex::Bin(op,l,r)=>{
            let a = self.eval(l, f)?;
            let b = self.eval(r, f)?;
            match (&a, &b, op.as_str()) {
                (Money(a, c), Money(b, d), op @ ("+" | "-")) if c == d => {
                    let (a, b) = (i128::from(*a), i128::from(*b));
                    return self.money(if op == "+" { a + b } else { a - b }, *c);
                }
                (Money(a, c), Int(b), "*") | (Int(b), Money(a, c), "*") => {
                    return self.money(i128::from(*a) * i128::from(*b), *c);
                }
                (Money(a, c), Int(b), "/") => {
                    return self.money_part(i128::from(*a), i128::from(*b), *c);
                }
                (Money(a, c), Decimal(b), op @ ("*" | "/")) if matches!(&r.k, Ex::Dec(_)) => {
                    let (coeff, digits) = crate::types::decimal_parts(*b);
                    if !(0..=9).contains(&digits) { return None; }
                    let scale = 10_i128.pow(digits as u32);
                    return if op == "*" {
                        self.money_part(i128::from(*a).checked_mul(coeff)?, scale, *c)
                    } else {
                        self.money_part(i128::from(*a).checked_mul(scale)?, coeff, *c)
                    };
                }
                _ => {}
            }
            if matches!(a, Ratio(..)) || matches!(b, Ratio(..)) {
                return self.ratio_op(op, a, b);
            }
            if let (Decimal(x), Decimal(y)) = (&a, &b) {
                return (op == "+").then(|| Decimal(x + y));
            }
            let a = number(a)?;
            let b = number(b)?;
            Int(match op.as_str(){
                "+"=>a.wrapping_add(b),"-"=>a.wrapping_sub(b),"*"=>a.wrapping_mul(b),
                "/" | "%" => {
                    if b == 0 {
                        self.division_by_zero.set(Some(self.line.get()));
                        return None;
                    }
                    if op == "/" { a.wrapping_div(b) } else { a.wrapping_rem(b) }
                },
                _=>return None
            })
        }
        Ex::Cmp{op,left,right,..}=>{
            let a=self.eval(left,f)?;
            let b=self.eval(right,f)?;
            Int(match (a,b){
                (Text(x), Text(y)) if op == "==" && !x.contains('\0') && !y.contains('\0') => x == y,
                (Text(x),Text(y)) if op=="starts" && x.is_ascii() && y.is_ascii()=>x.to_lowercase().starts_with(&y.to_lowercase()),
                (Money(a, c), Money(b, d)) if c == d && op == "==" => a == b,
                (Ratio(n, d), Int(k)) | (Int(k), Ratio(n, d)) if op == "==" && k != i64::MIN => d == 1 && n == k,
                (Ratio(a, b), Ratio(c, d)) if op == "==" => a == c && b == d,
                (Decimal(a), Decimal(b)) if op == "!=" => a != b,
                (Int(x),Int(y))=>match op.as_str(){
                    "=="=>x==y,">"=>x>y,">="=>x>=y,"<"=>x<y,"<="=>x<=y,_=>return None
                },_=>return None
            } as i64)
        }
        Ex::Builtin(name, args) if name == "length" && args.len() == 1 => {
            Int(list(self.eval(&args[0], f)?)?.len() as i64)
        }
        Ex::Builtin(name,args) if name=="largest"=>{
            Int(list(self.eval(args.first()?,f)?)?.into_iter().map(number).collect::<Option<Vec<_>>>()?.into_iter().max()?)
        }
        Ex::Call{func,args}=>{
            let fun=func.borrow();
            let mut frame=Frame::new();
            for (p,a) in fun.params.iter().zip(args){frame.insert(p.clone(),self.eval(a,f)?);}
            let line = self.line.get();
            let result = self.block(&fun.body.borrow(), &mut frame, &mut String::new(), false);
            self.line.set(line);
            result??
        }
        Ex::Lambda{captures,..}=>{
            let mut frame=Frame::new();
            for (inner,outer) in captures{frame.insert(key(inner)?,self.eval(outer,f)?);}
            Closure(e.clone(),frame)
        }
        Ex::Apply{func,args}=>self.invoke(self.eval(func,f)?,args.iter().map(|x|self.eval(x,f)).collect::<Option<_>>()?)?,
        Ex::Comprehension{var,items,expr,cond}=>{
            let mut result=vec![];
            let mut local=f.clone();
            for d in list(self.eval(items,f)?)?{
                local.insert(key(var)?,d.clone());
                if let Some(c)=cond{if !condition(self.eval(c,&mut local)?)?{continue}}
                result.push(if let Some(x)=expr{self.eval(x,&mut local)?}else{d});
            }
            List(result)
        }
        // Sequential reference semantics, not a browser thread pool.
        Ex::Parallel{items,value,keep}=>{
            let mut result=vec![];
            for d in list(self.eval(items,f)?)?{
                if let Some(k)=keep{if !condition(self.invoke(self.eval(k,f)?,vec![d.clone()])?)?{continue}}
                result.push(if let Some(v)=value{self.invoke(self.eval(v,f)?,vec![d])?}else{d});
            }
            List(result)
        }
        _=>return None
    })
}
fn block(&self, body:&[S],f:&mut Frame,out:&mut String,console:bool)->Option<Option<Datum>>{
    for s in body{
        self.line.set(s.line);
        match &s.k{
            St::FuncDef(_)=>{},
            St::Assign{target,expr}=>{let d=self.eval(expr,f)?;f.insert(key(target)?,d);}
            St::AddTo{target,expr,..}=>{
                let a = self.eval(target, f)?;
                let b = self.eval(expr, f)?;
                let value = if matches!(a, Ratio(..)) || matches!(b, Ratio(..)) {
                    self.ratio_op("+", a, b)?
                } else {
                    Int(number(a)?.wrapping_add(number(b)?))
                };
                f.insert(key(target)?, value);
            }
            St::Print(parts) if console=>{
                let mut line=String::new();
                for p in parts{
                    let t=show(self.eval(p,f)?)?;
                    if !t.is_empty() && !line.is_empty() && !line.ends_with([' ','\n','\r','\t','(','[']) && !t.starts_with([' ','\n','\r','\t','.',',','!','?',';',':',')',']']){line.push(' ')}
                    line.push_str(&t);
                }
                if out.len() + line.len() >= MAX_CONSOLE_OUTPUT {
                    self.output_limit.set(true);
                    return None;
                }
                out.push_str(&line);out.push('\n');
            }
            St::While{cond,body}=>while { self.line.set(s.line); condition(self.eval(cond,f)?)? } {
                if let Some(d)=self.block(&body.borrow(),f,out,console)?{return Some(Some(d))}
            },
            St::If{cond,then,else_}=>{
                let other=else_.borrow();
                let yes=then.borrow();
                let arm=if condition(self.eval(cond,f)?)?{yes.as_slice()}else{other.as_deref().unwrap_or_default()};
                if let Some(d)=self.block(arm,f,out,console)?{return Some(Some(d))}
            }
            St::ForEach{var,items,body,..}=>{
                for d in list(self.eval(items,f)?)?{
                    f.insert(key(var)?,d);
                    if let Some(d)=self.block(&body.borrow(),f,out,console)?{return Some(Some(d))}
                }
            }
            St::Try { body, handler } if !crate::core::is_as_one(s) => {
                match self.block(&body.borrow(), f, out, console) {
                    Some(Some(d)) => return Some(Some(d)),
                    Some(None) => {}
                    None => {
                        let (_, message) = self.pending_json_error.take()?;
                        self.caught_json_error.replace(Some(message));
                        if let Some(arm) = handler.borrow().as_ref() {
                            if let Some(d) = self.block(arm, f, out, console)? {
                                return Some(Some(d));
                            }
                        }
                    }
                }
            }
            St::Return(Some(x))=>return Some(Some(self.eval(x,f)?)),
            _=>return None
        }
    }
    Some(None)
}
}

fn interpret(body: &[S]) -> Option<Value> {
    let mut out = String::new();
    let run = CoreRun::default();
    if run.block(body, &mut Frame::new(), &mut out, true).is_some() {
        Some(json!({"ok": true, "console": out}))
    } else {
        if run.output_limit.get() {
            return Some(json!({
                "ok": true, "console": out,
                "runtime_error": "The program exceeded the output limit."
            }));
        }
        if let Some((line, message)) = run.pending_json_error.take() {
            return Some(json!({
                "ok": true, "console": out, "runtime_error": format!("line {line}: {message}")
            }));
        }
        if let Some(line) = run.money_limit.get() {
            return Some(json!({
                "ok": true, "console": out, "runtime_error": format!("line {line}: This amount of money is too large.")
            }));
        }
        if let Some(line) = run.exact_limit.get() {
            return Some(json!({
                "ok": true, "console": out, "runtime_error": format!("line {line}: This exact number is too large.")
            }));
        }
        let line = run.division_by_zero.get()?;
        Some(json!({"ok": true, "console": out, "runtime_error": format!("line {line}: Division by zero.")}))
    }
}
