//! Packages: use "https://example.com/geometry.eng". plainc/packages.py does the same.
//! The compiler never goes to the network: "plain get" downloads into plain-packages/ and writes the
//! SHA-256 of every file into plain.lock; compiling checks every downloaded file against it.

use indexmap::IndexMap;
use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet, VecDeque};
use std::fs;
use std::io::Read;
use std::path::{Component, Path};

use crate::parser::{abspath, dirname, join_path};
use crate::pyfmt::{basename, json_str};
use crate::syntax::{EngError, Res};

pub const FOLDER: &str = "plain-packages";
pub const LOCK: &str = "plain.lock";
const LOCAL: [&str; 4] = ["http://127.0.0.1:", "http://localhost:", "http://127.0.0.1/", "http://localhost/"];

pub fn is_address(target: &str) -> bool {
    target.starts_with("https://") || LOCAL.iter().any(|l| target.starts_with(l))
}

/// A file next to base_url: "https://x.org/lib/a.eng" + "b.eng" -> "https://x.org/lib/b.eng".
pub fn joined(base_url: &str, target: &str) -> String {
    format!("{}{}", &base_url[..base_url.rfind('/').map(|i| i + 1).unwrap_or(0)], target)
}

pub fn check_address(url: &str, line: u32, file: &str) -> Res<()> {
    let rest = url.split_once("://").map(|(_, r)| r).unwrap_or("");
    let parts: Vec<&str> = rest.split('/').collect();
    if parts.len() < 2
        || !url.ends_with(".eng")
        || parts[1..].iter().any(|p| ["", ".", ".."].contains(p))
        || url.contains(['?', '#', '\\', ' '])
        || parts[0].is_empty()
    {
        return Err(EngError::new(
            format!("\"{}\" is not the address of a Plain file. Write it like: use \"https://example.com/lib/geometry.eng\".", url),
            line,
            file,
        ));
    }
    Ok(())
}

/// Where a downloaded file lives: plain-packages/<host>/<path>.
pub fn cached(root: &str, url: &str) -> String {
    let rest = url.split_once("://").map(|(_, r)| r).unwrap_or("").replace(':', "_");
    rest.split('/').fold(join_path(root, FOLDER), |acc, p| join_path(&acc, p))
}

pub fn sha256(data: &[u8]) -> String {
    const K: [u32; 64] = [
        0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5, 0xd807aa98,
        0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786,
        0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da, 0x983e5152, 0xa831c66d, 0xb00327c8,
        0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13,
        0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819,
        0xd6990624, 0xf40e3585, 0x106aa070, 0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a,
        0x5b9cca4f, 0x682e6ff3, 0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7,
        0xc67178f2,
    ];
    let mut h: [u32; 8] = [0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19];
    let mut msg = data.to_vec();
    msg.push(0x80);
    while msg.len() % 64 != 56 {
        msg.push(0);
    }
    msg.extend_from_slice(&((data.len() as u64) * 8).to_be_bytes());
    for chunk in msg.chunks(64) {
        let mut w = [0u32; 64];
        for i in 0..16 {
            w[i] = u32::from_be_bytes([chunk[4 * i], chunk[4 * i + 1], chunk[4 * i + 2], chunk[4 * i + 3]]);
        }
        for i in 16..64 {
            let s0 = w[i - 15].rotate_right(7) ^ w[i - 15].rotate_right(18) ^ (w[i - 15] >> 3);
            let s1 = w[i - 2].rotate_right(17) ^ w[i - 2].rotate_right(19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16].wrapping_add(s0).wrapping_add(w[i - 7]).wrapping_add(s1);
        }
        let mut v = h;
        for i in 0..64 {
            let s1 = v[4].rotate_right(6) ^ v[4].rotate_right(11) ^ v[4].rotate_right(25);
            let ch = (v[4] & v[5]) ^ (!v[4] & v[6]);
            let t1 = v[7].wrapping_add(s1).wrapping_add(ch).wrapping_add(K[i]).wrapping_add(w[i]);
            let s0 = v[0].rotate_right(2) ^ v[0].rotate_right(13) ^ v[0].rotate_right(22);
            let maj = (v[0] & v[1]) ^ (v[0] & v[2]) ^ (v[1] & v[2]);
            let t2 = s0.wrapping_add(maj);
            v = [t1.wrapping_add(t2), v[0], v[1], v[2], v[3].wrapping_add(t1), v[4], v[5], v[6]];
        }
        for i in 0..8 {
            h[i] = h[i].wrapping_add(v[i]);
        }
    }
    h.iter().map(|x| format!("{:08x}", x)).collect()
}

fn read_lock(root: &str) -> IndexMap<String, String> {
    lock_part(root)["packages"]
        .as_object()
        .map(|o| o.iter().filter_map(|(k, v)| v.as_str().map(|s| (k.clone(), s.to_string()))).collect())
        .unwrap_or_default()
}

fn lock_part(root: &str) -> serde_json::Value {
    let text = std::fs::read_to_string(join_path(root, LOCK)).unwrap_or_default();
    serde_json::from_str(&text).unwrap_or(serde_json::Value::Null)
}

/// A name -> (version, address) table, as Python's json.dumps(indent=2) writes it inside the lock.
fn names_json(names: &IndexMap<String, (String, String)>) -> String {
    let mut keys: Vec<&String> = names.keys().collect();
    keys.sort();
    if keys.is_empty() {
        return "{}".into();
    }
    let rows: Vec<String> = keys
        .iter()
        .map(|k| {
            format!(
                "    {}: {{\n      \"version\": {},\n      \"url\": {}\n    }}",
                json_str(k),
                json_str(&names[*k].0),
                json_str(&names[*k].1)
            )
        })
        .collect();
    format!("{{\n{}\n  }}", rows.join(",\n"))
}

fn lock_text(packages: &IndexMap<String, String>, names: &IndexMap<String, (String, String)>) -> String {
    let mut keys: Vec<&String> = packages.keys().collect();
    keys.sort();
    let body = if keys.is_empty() {
        "{}".to_string()
    } else {
        let rows: Vec<String> = keys.iter().map(|k| format!("    {}: {}", json_str(k), json_str(&packages[*k]))).collect();
        format!("{{\n{}\n  }}", rows.join(",\n"))
    };
    format!("{{\n  \"edition\": \"2026\",\n  \"packages\": {},\n  \"names\": {}\n}}\n", body, names_json(names))
}

// ── the registry: an index of named packages and their versions ──

fn registry() -> Res<String> {
    if let Some(address) = std::env::var("PLAIN_REGISTRY").ok().filter(|r| !r.is_empty()) {
        return Ok(address);
    }
    let repo = crate::update::PUBLIC_REPOSITORY.trim();
    if repo.is_empty() {
        return Err(EngError::new("This copy of Plain has no default package registry. Set PLAIN_REGISTRY.".to_owned(), 0, ""));
    }
    Ok(format!("https://raw.githubusercontent.com/{repo}/main/registry/index.json"))
}

/// use the package "geometry" version "1.2" -> "package:geometry@1.2"
pub fn package_target(name: &str, version: &str, line: u32, file: &str) -> Res<String> {
    let ok_name = !name.is_empty()
        && name.chars().all(|c| c.is_alphanumeric() || c == '-' || c == '_')
        && name.chars().next().is_some_and(|c| c.is_alphanumeric());
    if !ok_name {
        return Err(EngError::new(format!("\"{}\" is not the name of a package: use letters, digits, \"-\" and \"_\".", name), line, file));
    }
    if !version.is_empty() && !version.split('.').all(|p| !p.is_empty() && p.chars().all(|c| c.is_ascii_digit())) {
        return Err(EngError::new(format!("\"{}\" is not a version: write it like \"1.2\" or \"1.2.0\".", version), line, file));
    }
    Ok(format!("package:{}@{}", name, version))
}

fn is_version(v: &str) -> bool {
    v.split('.').all(|p| !p.is_empty() && p.chars().all(|c| c.is_ascii_digit()))
}

fn version_key(v: &str) -> Vec<(usize, &str)> {
    v.split('.').map(|p| { let significant = p.trim_start_matches('0'); (significant.len(), significant) }).collect()
}

/// 1.2.5 fits "1.2" and "1"; "" takes any.
fn fits_version(have: &str, wanted: &str) -> bool {
    if wanted.is_empty() {
        return true;
    }
    let (h, w) = (version_key(have), version_key(wanted));
    h.len() >= w.len() && h[..w.len()] == w[..]
}

/// The address plain.lock recorded for a named package.
pub fn locked_address(root: &str, main: &str, target: &str, line: u32, file: &str) -> Res<String> {
    let (name, wanted) = target["package:".len()..].split_once('@').unwrap_or((&target["package:".len()..], ""));
    let lock = lock_part(root);
    let entry = &lock["names"][name];
    let version = entry.get("version").map_or(Some("0"), serde_json::Value::as_str);
    match (entry["url"].as_str(), version) {
        (Some(url), Some(version)) if is_version(version) && fits_version(version, wanted) => Ok(url.to_string()),
        _ => {
            let need = if wanted.is_empty() { String::new() } else { format!(" version \"{}\"", wanted) };
            Err(EngError::new(format!("The package \"{}\"{} is not in plain.lock yet. Run: plain get {}", name, need, basename(main)), line, file))
        }
    }
}

fn read_index() -> Res<serde_json::Value> {
    let address = registry()?;
    let data = download_scoped(&address, reader_token(&address, None)).map_err(|e| EngError::new(format!("I couldn't read the package registry at {}: {}.", address, e), 0, ""))?;
    let v: serde_json::Value = serde_json::from_slice(&data)
        .map_err(|e| EngError::new(format!("I couldn't read the package registry at {}: {}.", address, e), 0, ""))?;
    Ok(v["packages"].clone())
}

/// Lines that describe the packages whose name or description has the word.
pub fn search(word: &str) -> Res<Vec<String>> {
    let index = read_index()?;
    let mut names: Vec<String> = index.as_object().map(|o| o.keys().cloned().collect()).unwrap_or_default();
    names.sort();
    let mut out = Vec::new();
    for name in names {
        let info = &index[&name];
        let desc = info["description"].as_str().unwrap_or("");
        let mut versions: Vec<String> = info["versions"].as_object().map(|o| o.keys().filter(|v| is_version(v)).cloned().collect()).unwrap_or_default();
        versions.sort_by(|a, b| (version_key(a), a).cmp(&(version_key(b), b)));
        if format!("{} {}", name, desc).to_lowercase().contains(&word.to_lowercase()) {
            if let Some(last) = versions.last() {
                out.push(format!("{} {}: {}", name, last, desc));
            }
        }
    }
    Ok(out)
}

/// The entry to add to the registry's index for a file (publishing is a change to the index).
pub fn publish(path: &str, name: &str, version: &str, url: &str) -> Res<String> {
    package_target(name, version, 0, "")?;
    check_address(url, 0, "")?;
    let data = std::fs::read(path).map_err(|_| EngError::new(format!("I can't find the file {}.", path), 0, ""))?;
    Ok(format!(
        "{{\n  {}: {{\n    \"description\": \"\",\n    \"versions\": {{\n      {}: {{\n        \"url\": {},\n        \"sha256\": {}\n      }}\n    }}\n  }}\n}}",
        json_str(name),
        json_str(version),
        json_str(url),
        json_str(&sha256(&data))
    ))
}

/// The text of a downloaded file, checked against plain.lock: (where it is, its text).
pub fn open_package(root: &str, main: &str, url: &str, line: u32, file: &str) -> Res<(String, String)> {
    check_address(url, line, file)?;
    let path = cached(root, url);
    let want = read_lock(root).get(url).cloned();
    let name = basename(main);
    let data = std::fs::read(&path).ok();
    let (data, want) = match (data, want) {
        (Some(d), Some(w)) => (d, w),
        _ => return Err(EngError::new(format!("The package \"{}\" is not downloaded yet. Run: plain get {}", url, name), line, file)),
    };
    if sha256(&data) != want {
        return Err(EngError::new(
            format!("The package \"{}\" is not the one recorded in plain.lock. If the change is expected, run: plain get {}", url, name),
            line,
            file,
        ));
    }
    Ok((path, String::from_utf8_lossy(&data).to_string()))
}

fn reader_token(url: &str, release: Option<(&str, &str)>) -> Option<String> {
    let scope = std::env::var("PLAIN_REGISTRY_READ_SCOPE").ok()?;
    if std::env::var("PLAIN_REGISTRY").ok()? != scope { return None; }
    let origin = scope.strip_suffix("/index.json")?;
    let (scheme, authority) = origin.split_once("://")?;
    let host = if let Some((name, port)) = authority.split_once(':') {
        if port.is_empty() || port.len() > 5 || !port.bytes().all(|b| b.is_ascii_digit()) { return None; }
        name
    } else { authority };
    if !((scheme == "https" && !host.is_empty() && host.bytes().all(|b| b.is_ascii_alphanumeric() || b".-".contains(&b)))
        || (scheme == "http" && matches!(host, "localhost" | "127.0.0.1"))) { return None; }
    if let Some((name, version)) = release {
        if name.is_empty() || !name.bytes().all(|b| b.is_ascii_alphanumeric() || b"-_".contains(&b))
            || version.is_empty() || !version.bytes().all(|b| b.is_ascii_digit() || b == b'.')
            || url != format!("{origin}/packages/{name}/{version}/{name}.eng") { return None; }
    } else if url != scope { return None; }
    std::env::var("PLAIN_REGISTRY_READ_TOKEN").ok()
        .filter(|t| t.len() == 43 && t.bytes().all(|b| b.is_ascii_alphanumeric() || b"-_".contains(&b)))
}

fn authenticated_download(url: &str, token: &str) -> Result<Vec<u8>, String> {
    use std::io::Write;
    use std::process::{Command, Stdio};
    const ERROR: &str = "Authenticated registry request failed";
    // Stdin keeps the secret out of process arguments; disable user config, proxies, URL
    // globbing and redirects on authenticated requests. Never report curl's raw stderr.
    let mut child = Command::new("curl")
        .args(["-q", "-fsSg", "--noproxy", "*", "--max-time", "30", "--max-filesize", "8388608", "-A", "plain-get",
            "--write-out", "%{http_code}", "--config", "-", "--url", url])
        .env_remove("PLAIN_REGISTRY_READ_TOKEN")
        .stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::null())
        .spawn().map_err(|_| ERROR.to_string())?;
    let sent = writeln!(child.stdin.take().expect("piped curl stdin"), "header = \"Authorization: Bearer {token}\"");
    let mut out = child.wait_with_output().map_err(|_| ERROR.to_string())?;
    let n = out.stdout.len();
    if sent.is_err() || !out.status.success() || n < 3 || out.stdout[n - 3] != b'2' {
        return Err(ERROR.to_string());
    }
    out.stdout.truncate(n - 3);
    Ok(out.stdout)
}

fn download_scoped(url: &str, token: Option<String>) -> Result<Vec<u8>, String> {
    match token {
        Some(token) => authenticated_download(url, &token),
        None => download(url),
    }
}

fn download(url: &str) -> Result<Vec<u8>, String> {
    let out = std::process::Command::new("curl")
        .args(["-fsSL", "--max-time", "30", "--max-filesize", "8388608", "-A", "plain-get", "--", url])
        .env_remove("PLAIN_REGISTRY_READ_TOKEN")
        .output()
        .map_err(|e| format!("curl is needed to download packages ({})", e))?;
    if !out.status.success() {
        return Err(String::from_utf8_lossy(&out.stderr).trim().trim_start_matches("curl: ").to_string());
    }
    Ok(out.stdout)
}

const MAX_BYTES: usize = 64 * 1024 * 1024;
const MAX_FILE: usize = 8 * 1024 * 1024;
const MAX_SOURCES: usize = 512;
const MAX_STEPS: usize = 4096;
const MAX_CHOICES: usize = 256;
const LIMIT: &str = "Package resolution limit exceeded.";

type Edges = Vec<(String, u32, String)>;
type Names = IndexMap<String, (String, String)>;
type Files = BTreeMap<String, (String, Vec<u8>)>;
type Requirements = BTreeSet<(String, String)>;

struct Solver<'a> {
    main: String,
    root: String,
    lx: &'a crate::syntax::Lexicon,
    index: Option<serde_json::Value>,
    blobs: Files,
    edges: HashMap<(bool, String), Edges>,
    total: usize,
    steps: usize,
}

impl Solver<'_> {
    fn account(&mut self, bytes: usize) -> Res<()> {
        self.total += bytes;
        if bytes > MAX_FILE || self.total > MAX_BYTES {
            return Err(EngError::new(LIMIT.to_string(), 0, ""));
        }
        Ok(())
    }

    fn check_source(&mut self, url: &str, line: u32, file: &str, release: Option<(&str, &str)>) -> Res<()> {
        if !self.blobs.contains_key(url) {
            if self.blobs.len() >= MAX_SOURCES {
                return Err(EngError::new(LIMIT.to_string(), 0, ""));
            }
            let token = release.and_then(|item| reader_token(url, Some(item)));
            let data = download_scoped(url, token).map_err(|_| EngError::new(format!("I couldn't download \"{url}\"."), line, file))?;
            self.account(data.len())?;
            self.blobs.insert(url.to_string(), (sha256(&data), data));
        }
        Ok(())
    }

    fn load(&mut self, remote: bool, place: &str, line: u32, file: &str) -> Res<Edges> {
        let node = (remote, place.to_string());
        if let Some(edges) = self.edges.get(&node) {
            return Ok(edges.clone());
        }
        if self.edges.len() >= MAX_SOURCES {
            return Err(EngError::new(LIMIT.to_string(), 0, ""));
        }
        let mut local = Vec::new();
        let data = if remote {
            self.check_source(place, line, file, None)?;
            &self.blobs[place].1
        } else {
            fs::File::open(place)
                .and_then(|source| source.take((MAX_FILE + 1) as u64).read_to_end(&mut local))
                .map_err(|_| EngError::new(format!("I can't find the file \"{place}\"."), line, file))?;
            self.account(local.len())?;
            &local
        };
        let text = std::str::from_utf8(data).map_err(|_| EngError::new("Package source is not UTF-8.".to_string(), line, file))?;
        let display = if remote { cached(&self.root, place) } else { place.to_string() };
        let mut edges = Vec::new();
        for s in crate::syntax::split_sentences(text, &display)? {
            if let Some(target) = crate::parser::use_target(&s, self.lx)? {
                edges.push((target, s.line, s.file));
            }
        }
        self.edges.insert(node, edges.clone());
        Ok(edges)
    }

    fn candidates(&mut self, name: &str, requirements: &Requirements) -> Res<Vec<String>> {
        if self.index.is_none() {
            self.index = Some(read_index()?);
        }
        let Some(versions) = self.index.as_ref().unwrap()[name]["versions"].as_object() else { return Ok(Vec::new()); };
        let mut list: Vec<_> = versions.keys().filter(|v| is_version(v) && requirements.iter().all(|(w, _)| fits_version(v, w))).cloned().collect();
        list.sort_by(|a, b| (version_key(b), b).cmp(&(version_key(a), a)));
        Ok(list)
    }

    fn selection(&mut self, chosen: &mut BTreeMap<String, String>) -> Res<std::result::Result<(BTreeSet<String>, Names), String>> {
        self.steps += 1;
        if self.steps > MAX_STEPS || chosen.len() > MAX_CHOICES {
            return Err(EngError::new(LIMIT.to_string(), 0, ""));
        }
        let mut needs: BTreeMap<String, Requirements> = BTreeMap::new();
        let mut found = Names::new();
        let mut seen = HashSet::from([(false, self.main.clone())]);
        let mut queue = VecDeque::from([(self.main.clone(), false, basename(&self.main).to_string(), 0, String::new())]);
        while let Some((place, remote, chain, line, file)) = queue.pop_front() {
            for (target, line, file) in self.load(remote, &place, line, &file)? {
                let (next_place, next_remote, there) = if let Some(rest) = target.strip_prefix("package:") {
                    let (name, wanted) = rest.split_once('@').unwrap_or((rest, ""));
                    let there = format!("{chain} -> {name}@{}", if wanted.is_empty() { "*" } else { wanted });
                    needs.entry(name.to_string()).or_default().insert((wanted.to_string(), there.clone()));
                    let Some(version) = chosen.get(name) else { continue; };
                    let row = &self.index.as_ref().unwrap()[name]["versions"][version];
                    if !row.is_object() {
                        return Err(EngError::new(format!("The registry entry for package \"{name}\" {version} is invalid."), line, &file));
                    }
                    let address = row["url"].as_str().unwrap_or("").to_string();
                    if !is_address(&address) {
                        return Err(EngError::new(format!("The registry entry for package \"{name}\" {version} has an invalid address."), line, &file));
                    }
                    let expected = row["sha256"].as_str().unwrap_or("").to_string();
                    check_address(&address, line, &file)?;
                    self.check_source(&address, line, &file, Some((name, version)))?;
                    if self.blobs[&address].0 != expected {
                        return Err(EngError::new(format!("The file of the package \"{name}\" {version} is not the one the registry lists."), line, &file));
                    }
                    found.insert(name.to_string(), (version.clone(), address.clone()));
                    (address, true, there)
                } else if is_address(&target) || remote {
                    let address = if is_address(&target) { target.clone() } else { joined(&place, &target) };
                    check_address(&address, line, &file)?;
                    (address, true, format!("{chain} -> {target}"))
                } else {
                    (abspath(&join_path(&dirname(&place), &target)), false, format!("{chain} -> {target}"))
                };
                if seen.insert((next_remote, next_place.clone())) {
                    queue.push_back((next_place, next_remote, there, line, file));
                }
            }
        }
        let mut pending = None;
        for (name, wanted) in &needs {
            let candidates = self.candidates(name, wanted)?;
            if candidates.is_empty() || chosen.get(name).is_some_and(|v| !candidates.contains(v)) {
                let chains: BTreeSet<_> = wanted.iter().map(|(_, origin)| format!("  {origin}")).collect();
                let prefixes: BTreeSet<_> = wanted.iter().map(|(prefix, _)| prefix).collect();
                let header = if candidates.is_empty() && prefixes.len() == 1 {
                    let prefix = prefixes.first().unwrap();
                    let what = if prefix.is_empty() { format!("package \"{name}\"") } else {
                        format!("version \"{prefix}\" of the package \"{name}\"")
                    };
                    format!("The registry has no {what}.")
                } else {
                    format!("The package \"{name}\" has no version that satisfies all requirements:")
                };
                return Ok(Err(format!("{header}\n{}", chains.into_iter().collect::<Vec<_>>().join("\n"))));
            }
            if pending.is_none() && !chosen.contains_key(name) {
                pending = Some((name, candidates));
            }
        }
        if let Some((name, candidates)) = pending {
            let mut first = None;
            for version in candidates {
                chosen.insert(name.clone(), version);
                let result = self.selection(chosen)?;
                chosen.remove(name);
                match result {
                    Ok(solution) => return Ok(Ok(solution)),
                    Err(reason) if first.is_none() => first = Some(reason),
                    Err(_) => {}
                }
            }
            return Ok(Err(first.expect("a candidate was tried")));
        }
        Ok(Ok((seen.into_iter().filter_map(|(remote, url)| remote.then_some(url)).collect(), found)))
    }
}

fn install(root: &str, urls: &BTreeSet<String>, files: &Files, names: &Names) -> Res<()> {
    let root = Path::new(root);
    let stage = (0..64).find_map(|n| {
        let path = root.join(format!(".plain-get-{}-{n}", std::process::id()));
        fs::create_dir(&path).ok().map(|_| path)
    }).ok_or_else(|| EngError::new("Could not stage package installation.".to_string(), 0, ""))?;
    let cache = root.join(FOLDER);
    let pending = stage.join("cache");
    let previous = stage.join("previous");
    let mut old = false;
    let mut installed = false;
    let result = (|| -> std::io::Result<()> {
        for url in urls {
            let path = cached("", url);
            let relative = Path::new(&path).strip_prefix(FOLDER).map_err(std::io::Error::other)?;
            if relative.as_os_str().is_empty() || !relative.components().all(|part| matches!(part, Component::Normal(_))) {
                return Err(std::io::Error::other("Unsafe package cache location."));
            }
            let target = pending.join(relative);
            fs::create_dir_all(target.parent().unwrap())?;
            let mut handle = fs::OpenOptions::new().write(true).create_new(true).open(target)?;
            std::io::Write::write_all(&mut handle, &files[url].1)?;
        }
        let lock = stage.join(LOCK);
        let digests = urls.iter().map(|url| (url.clone(), files[url].0.clone())).collect();
        fs::write(&lock, lock_text(&digests, names))?;
        if !urls.is_empty() {
            match fs::symlink_metadata(&cache) {
                Ok(_) => {
                    fs::rename(&cache, &previous)?;
                    old = true;
                }
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
                Err(e) => return Err(e),
            }
            fs::rename(&pending, &cache)?;
            installed = true;
        }
        fs::rename(lock, root.join(LOCK))
    })();
    if let Err(error) = result {
        if (installed && fs::rename(&cache, &pending).is_err()) || (old && fs::rename(&previous, &cache).is_err()) {
            return Err(EngError::new(format!("Could not restore the previous package cache; stage retained at {}.", stage.display()), 0, ""));
        }
        let _ = fs::remove_dir_all(stage);
        return Err(EngError::new(format!("Could not install packages: {error}."), 0, ""));
    }
    let _ = fs::remove_dir_all(stage);
    Ok(())
}

/// Resolve and verify the reachable graph before publishing it.
pub fn get(main: &str, lx: &crate::syntax::Lexicon) -> Res<usize> {
    let mut solver = Solver { main: abspath(main), root: dirname(&abspath(main)), lx, index: None,
        blobs: Files::new(), edges: HashMap::new(), total: 0, steps: 0 };
    let (files, names) = solver.selection(&mut BTreeMap::new())?.map_err(|why| EngError::new(why, 0, ""))?;
    install(&solver.root, &files, &solver.blobs, &names)?;
    Ok(files.len())
}
