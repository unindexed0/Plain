//! Offline audit; the compiler's permissive legacy lock reader is not used here.
use crate::{packages as pkg, parser, syntax};
use serde_core::de::{self, MapAccess, Visitor};
use serde_json::{json, value::RawValue, Value};
use std::collections::{BTreeMap, HashMap, HashSet, VecDeque};
use std::io::Read;
use std::path::Path;

type Result<T> = std::result::Result<T, &'static str>;
const INPUT: u64 = 4 * 1024 * 1024;
const LOCK: &str = "Invalid plain.lock package inventory.";
const DB: &str = "Invalid advisory file schema.";
const SOURCE: &str = "Unreadable dependency source or invalid use sentence.";

fn read(path: impl AsRef<Path>, message: &'static str) -> Result<Vec<u8>> {
    let path = path.as_ref();
    if !path.is_file() { return Err(message); }
    let mut data = Vec::new();
    std::fs::File::open(path).map_err(|_| message)?.take(INPUT + 1)
        .read_to_end(&mut data).map_err(|_| message)?;
    if data.len() as u64 > INPUT { return Err("An audit input exceeds 4 MiB."); }
    Ok(data)
}

struct Pairs;
impl<'de> Visitor<'de> for Pairs {
    type Value = Vec<(String, Box<RawValue>)>;
    fn expecting(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result { f.write_str("an object with unique keys") }
    fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> std::result::Result<Self::Value, A::Error> {
        let mut seen = HashSet::new();
        let mut pairs = Vec::new();
        while let Some((key, value)) = map.next_entry::<String, Box<RawValue>>()? {
            if !seen.insert(key.clone()) { return Err(de::Error::custom("duplicate key")); }
            pairs.push((key, value));
        }
        Ok(pairs)
    }
}
fn distinct(s: &str, level: u32) -> Option<Value> {
    if level > 16 { return None; }
    let s = s.trim_matches([' ', '\t', '\r', '\n']);
    match s.as_bytes().first()? {
        b'{' => {
            use serde_core::Deserializer;
            let mut d = serde_json::Deserializer::from_str(s);
            let pairs = d.deserialize_map(Pairs).ok()?;
            d.end().ok()?;
            let object: Option<serde_json::Map<String, Value>> = pairs.into_iter().map(|(key, raw)|
                Some((key, distinct(raw.get(), level + 1)?))).collect();
            Some(Value::Object(object?))
        }
        b'[' => {
            let items: Vec<Box<RawValue>> = serde_json::from_str(s).ok()?;
            Some(Value::Array(items.iter().map(|v| distinct(v.get(), level + 1)).collect::<Option<_>>()?))
        }
        _ => serde_json::from_str(s).ok(),
    }
}

fn document(path: impl AsRef<Path>, label: &'static str) -> Result<Value> {
    let data = read(path, label).map_err(|_| label)?;
    distinct(std::str::from_utf8(&data).map_err(|_| label)?, 0).ok_or(label)
}
fn fields(value: &Value, keys: &[&str]) -> bool {
    value.as_object().is_some_and(|obj| obj.len() == keys.len() && keys.iter().all(|k| obj.contains_key(*k)))
}
fn id(s: &str) -> bool {
    s.len() <= 128 && s.as_bytes().first().is_some_and(u8::is_ascii_alphanumeric)
        && s.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
}
fn version(s: &str) -> bool {
    s.split('.').count() <= 8 && s.split('.').all(|p| (1..=9).contains(&p.len()) && p.bytes().all(|b| b.is_ascii_digit()))
}
fn valid_url(s: &str) -> bool {
    pkg::is_address(s) && s.bytes().all(|c| (33..=126).contains(&c)) && pkg::check_address(s, 0, "").is_ok()
        && s.split_once("://").and_then(|(_, rest)| rest.split('/').next())
            .is_some_and(|host| host != "." && host != ".." && !host.contains('@'))
}

fn audit(main: &str, feed: &str) -> Result<Vec<Value>> {
    let absolute_main = parser::abspath(main);
    let root = parser::dirname(&absolute_main);
    let lock = document(parser::join_path(&root, "plain.lock"), "Invalid or unreadable plain.lock.")?;
    if !fields(&lock, &["edition", "packages", "names"]) || lock["edition"] != "2026" { return Err(LOCK); }
    let packages = lock["packages"].as_object().ok_or(LOCK)?;
    let names = lock["names"].as_object().ok_or(LOCK)?;
    for (url, digest) in packages {
        if !valid_url(url) || !digest.as_str().is_some_and(|d| d.len() == 64
            && d.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))) { return Err(LOCK); }
    }
    let mut by_url = HashMap::new();
    let mut cache_paths = HashSet::new();
    for (name, entry) in names {
        let url = entry["url"].as_str().ok_or(LOCK)?;
        if !id(name) || !fields(entry, &["url", "version"]) || !entry["version"].as_str().is_some_and(version)
            || !valid_url(url) || !packages.contains_key(url) || by_url.insert(url, name.as_str()).is_some() {
            return Err(LOCK);
        }
        let path = pkg::cached(&root, url);
        let key = if cfg!(windows) { path.to_ascii_lowercase() } else { path };
        if !cache_paths.insert(key) { return Err(LOCK); }
    }
    if by_url.len() != packages.len() { return Err("Audit requires named packages; the lock contains a URL-only package."); }

    let db = document(feed, "Invalid or unreadable advisory file.")?;
    if !fields(&db, &["schema", "advisories"]) || db["schema"].as_u64() != Some(1) { return Err(DB); }
    let mut advisories = BTreeMap::new();
    for item in db["advisories"].as_array().ok_or(DB)? {
        let identifier = item["id"].as_str().filter(|v| id(v)).ok_or(DB)?;
        let name = item["package"].as_str().filter(|v| id(v)).ok_or(DB)?;
        let fixed = item["fixed_version"].as_str().filter(|v| version(v)).ok_or(DB)?;
        let mut affected = HashSet::new();
        for v in item["affected_versions"].as_array().ok_or(DB)? {
            let v = v.as_str().filter(|v| version(v)).ok_or(DB)?;
            if !affected.insert(v) { return Err(DB); }
        }
        if !fields(item, &["id", "package", "affected_versions", "fixed_version"]) || affected.is_empty()
            || affected.contains(fixed) || advisories.insert(identifier, (name, affected, fixed)).is_some() { return Err(DB); }
    }

    let mut queue = VecDeque::from([(main.to_string(), None, vec![crate::pyfmt::basename(main)], None)]);
    let mut seen = HashSet::from([absolute_main]);
    let mut paths = HashMap::new();
    let mut total_bytes = 0;
    let lex = syntax::Lexicon::load();
    while let Some((file, url, trail, name)) = queue.pop_front() {
        if trail.len() > 64 { return Err("Audit dependency depth exceeds 64."); }
        let data = read(&file, SOURCE)?;
        total_bytes += data.len();
        if total_bytes > 32 * 1024 * 1024 { return Err("Audit sources exceed 32 MiB."); }
        if let Some((url, name)) = url.zip(name) {
            if packages.get(url).and_then(Value::as_str) != Some(pkg::sha256(&data).as_str()) {
                return Err("A cached package does not match plain.lock.");
            }
            paths.insert(name, trail.clone());
        }
        for sentence in syntax::split_sentences(std::str::from_utf8(&data).map_err(|_| SOURCE)?, &file).map_err(|_| SOURCE)? {
            let Some(target) = parser::use_target(&sentence, &lex).map_err(|_| SOURCE)? else { continue; };
            let (child, key, child_url, child_name, label);
            if let Some((name, wanted)) = target.strip_prefix("package:").and_then(|v| v.split_once('@')) {
                const MISMATCH: &str = "A named import does not match plain.lock. Run plain get again.";
                let entry = names.get(name).ok_or(MISMATCH)?;
                let have = entry["version"].as_str().ok_or(LOCK)?;
                if !wanted.is_empty() && (!version(wanted) || {
                    let values = |s: &str| s.split('.').map(|p| p.parse::<u32>().unwrap_or(0)).collect::<Vec<_>>();
                    !values(have).starts_with(&values(wanted))
                }) { return Err(MISMATCH); }
                let stored_url = entry["url"].as_str().ok_or(LOCK)?;
                let stored_name = *by_url.get(stored_url).ok_or(LOCK)?;
                child = pkg::cached(&root, stored_url);
                key = stored_url.to_string();
                child_url = Some(stored_url);
                child_name = Some(stored_name);
                label = format!("{stored_name}@{have}");
            } else if pkg::is_address(&target) || url.is_some() {
                let target = if pkg::is_address(&target) { target } else { pkg::joined(url.unwrap(), &target) };
                let (&stored_url, &name) = by_url.get_key_value(target.as_str())
                    .ok_or("An addressed import is not a named package in plain.lock.")?;
                child = pkg::cached(&root, stored_url);
                key = target;
                child_url = Some(stored_url);
                child_name = Some(name);
                label = format!("{name}@{}", names[name]["version"].as_str().ok_or(LOCK)?);
            } else {
                child = parser::join_path(&parser::dirname(&file), &target);
                key = parser::abspath(&child);
                if std::fs::canonicalize(&child).ok() != std::fs::canonicalize(&key).ok() {
                    return Err("Audit cannot normalize a local import through a symbolic-link parent.");
                }
                child_url = None;
                child_name = None;
                label = target;
            }
            if !seen.contains(&key) {
                if seen.len() >= 4096 { return Err("Audit dependency count exceeds 4096."); }
                seen.insert(key);
                let mut next = trail.clone();
                next.push(label);
                queue.push_back((child, child_url, next, child_name));
            }
        }
    }
    if paths.len() != names.len() {
        return Err("plain.lock has packages not reachable from this program. Run plain get again.");
    }
    let mut findings = Vec::new();
    for (identifier, (name, affected, fixed)) in advisories {
        if let Some(v) = names.get(name).and_then(|e| e["version"].as_str()).filter(|v| affected.contains(v)) {
            findings.push(json!({"id": identifier, "package": name, "version": v, "path": paths[name], "fixed_version": fixed}));
        }
    }
    Ok(findings)
}

pub fn cli(args: &[String]) -> i32 {
    let as_json = args.iter().any(|a| a == "--json");
    let args: Vec<&str> = args.iter().filter(|a| *a != "--json").map(String::as_str).collect();
    let result = if let [main, "--advisories", feed] = args.as_slice() {
        audit(main, feed)
    } else { Err("Write: plain audit FILE --advisories LOCAL.json [--json].") };
    match result {
        Err(message) => {
            if as_json {
                println!("{}", json!({"ok": false, "status": "error", "message": message}));
            } else { println!("Audit error: {message}"); }
            2
        }
        Ok(findings) => {
            let clean = findings.is_empty();
            if as_json {
                println!("{}", json!({"ok": clean, "status": if clean { "clean" } else { "affected" }, "findings": findings}));
            } else if clean {
                println!("No advisories matched the locked named packages.");
            } else {
                for f in findings {
                    let val = |k: &str| f[k].as_str().unwrap();
                    let path = f["path"].as_array().unwrap().iter().map(|v| v.as_str().unwrap()).collect::<Vec<_>>().join(" -> ");
                    println!("{}: {} {} is affected; path: {}; fixed: {}.", val("id"), val("package"), val("version"), path, val("fixed_version"));
                }
            }
            i32::from(!clean)
        }
    }
}
