//! Packages: use "https://example.com/geometry.eng". plainc/packages.py does the same.
//! The compiler never goes to the network: "plain get" downloads into plain-packages/ and writes the
//! SHA-256 of every file into plain.lock; compiling checks every downloaded file against it.

use indexmap::IndexMap;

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

pub fn write_lock(root: &str, packages: &IndexMap<String, String>, names: &IndexMap<String, (String, String)>) -> Res<()> {
    let mut keys: Vec<&String> = packages.keys().collect();
    keys.sort();
    let body = if keys.is_empty() {
        "{}".to_string()
    } else {
        let rows: Vec<String> = keys.iter().map(|k| format!("    {}: {}", json_str(k), json_str(&packages[*k]))).collect();
        format!("{{\n{}\n  }}", rows.join(",\n"))
    };
    let text = format!("{{\n  \"edition\": \"2026\",\n  \"packages\": {},\n  \"names\": {}\n}}\n", body, names_json(names));
    std::fs::write(join_path(root, LOCK), text).map_err(|e| EngError::new(e.to_string(), 0, ""))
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

fn version_key(v: &str) -> Vec<u64> {
    v.split('.').map(|p| p.parse().unwrap_or(0)).collect()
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
    let version = entry["version"].as_str().unwrap_or("0");
    match entry["url"].as_str() {
        Some(url) if fits_version(version, wanted) => Ok(url.to_string()),
        _ => {
            let need = if wanted.is_empty() { String::new() } else { format!(" version \"{}\"", wanted) };
            Err(EngError::new(format!("The package \"{}\"{} is not in plain.lock yet. Run: plain get {}", name, need, basename(main)), line, file))
        }
    }
}

fn read_index() -> Res<serde_json::Value> {
    let address = registry()?;
    let data = download(&address).map_err(|e| EngError::new(format!("I couldn't read the package registry at {}: {}.", address, e), 0, ""))?;
    let v: serde_json::Value = serde_json::from_slice(&data)
        .map_err(|e| EngError::new(format!("I couldn't read the package registry at {}: {}.", address, e), 0, ""))?;
    Ok(v["packages"].clone())
}

/// (version, address, sha256) of the newest version that fits.
fn choose(index: &serde_json::Value, name: &str, wanted: &str, line: u32, file: &str) -> Res<(String, String, String)> {
    let versions = index[name]["versions"].as_object().cloned().unwrap_or_default();
    let mut fitting: Vec<&String> = versions.keys().filter(|v| is_version(v) && fits_version(v, wanted)).collect();
    fitting.sort_by_key(|v| version_key(v));
    match fitting.last() {
        None => {
            let what = if wanted.is_empty() {
                format!("package \"{}\"", name)
            } else {
                format!("version \"{}\" of the package \"{}\"", wanted, name)
            };
            Err(EngError::new(format!("The registry has no {}.", what), line, file))
        }
        Some(v) => {
            let e = &versions[v.as_str()];
            Ok((v.to_string(), e["url"].as_str().unwrap_or("").to_string(), e["sha256"].as_str().unwrap_or("").to_string()))
        }
    }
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
        versions.sort_by_key(|v| version_key(v));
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

fn download(url: &str) -> Result<Vec<u8>, String> {
    let out = std::process::Command::new("curl")
        .args(["-fsSL", "--max-time", "30", "-A", "plain-get", url])
        .output()
        .map_err(|e| format!("curl is needed to download packages ({})", e))?;
    if !out.status.success() {
        return Err(String::from_utf8_lossy(&out.stderr).trim().trim_start_matches("curl: ").to_string());
    }
    Ok(out.stdout)
}

/// Download everything main uses by address; gives the number of packages.
pub fn get(main: &str, lx: &crate::syntax::Lexicon) -> Res<usize> {
    let root = dirname(&abspath(main));
    let mut found: IndexMap<String, String> = IndexMap::new();
    let mut done = std::collections::HashSet::new();
    done.insert(abspath(main));
    let src = std::fs::read_to_string(main).map_err(|_| EngError::new(format!("I can't find the file {}.", main), 0, ""))?;
    let mut names: IndexMap<String, (String, String)> = IndexMap::new();
    let mut index: Option<serde_json::Value> = None;
    let mut g = Getting { root: &root, lx, found: &mut found, done: &mut done, names: &mut names, index: &mut index };
    g.visit(&src, main, None)?;
    write_lock(&root, &found, &names)?;
    Ok(found.len())
}

struct Getting<'a> {
    root: &'a str,
    lx: &'a crate::syntax::Lexicon,
    found: &'a mut IndexMap<String, String>,
    done: &'a mut std::collections::HashSet<String>,
    names: &'a mut IndexMap<String, (String, String)>,
    index: &'a mut Option<serde_json::Value>,
}

impl Getting<'_> {
    fn fetch_into(&mut self, address: &str, line: u32, file: &str, digest: Option<&str>, what: &str) -> Res<Option<Vec<u8>>> {
        check_address(address, line, file)?;
        if self.found.contains_key(address) {
            return Ok(None);
        }
        let data = download(address).map_err(|e| EngError::new(format!("I couldn't download \"{}\": {}.", address, e), line, file))?;
        if let Some(d) = digest {
            if sha256(&data) != d {
                return Err(EngError::new(format!("The file of the package {} is not the one the registry lists.", what), line, file));
            }
        }
        self.found.insert(address.to_string(), sha256(&data));
        let path = cached(self.root, address);
        std::fs::create_dir_all(dirname(&path)).map_err(|e| EngError::new(e.to_string(), line, file))?;
        std::fs::write(&path, &data).map_err(|e| EngError::new(e.to_string(), line, file))?;
        Ok(Some(data))
    }

    fn visit(&mut self, src: &str, place: &str, url: Option<&str>) -> Res<()> {
        for s in crate::syntax::split_sentences(src, place)? {
            let target = match crate::parser::use_target(&s, self.lx)? {
                Some(t) => t,
                None => continue,
            };
            if let Some(rest) = target.strip_prefix("package:") {
                let (name, wanted) = rest.split_once('@').unwrap_or((rest, ""));
                if self.index.is_none() {
                    *self.index = Some(read_index()?);
                }
                let (version, address, digest) = choose(self.index.as_ref().unwrap(), name, wanted, s.line, &s.file)?;
                if let Some((v, _)) = self.names.get(name) {
                    if *v != version {
                        return Err(EngError::new(
                            format!("The package \"{}\" is used with versions {} and {}. Use one version.", name, v, version),
                            s.line,
                            &s.file,
                        ));
                    }
                }
                self.names.insert(name.to_string(), (version.clone(), address.clone()));
                let what = format!("\"{}\" {}", name, version);
                if let Some(data) = self.fetch_into(&address, s.line, &s.file, Some(&digest), &what)? {
                    let path = cached(self.root, &address);
                    self.visit(&String::from_utf8_lossy(&data), &path, Some(&address))?;
                }
                continue;
            }
            if is_address(&target) || url.is_some() {
                let address = if is_address(&target) { target.clone() } else { joined(url.unwrap(), &target) };
                if let Some(data) = self.fetch_into(&address, s.line, &s.file, None, "")? {
                    let path = cached(self.root, &address);
                    self.visit(&String::from_utf8_lossy(&data), &path, Some(&address))?;
                }
            } else {
                let path = join_path(&dirname(place), &target);
                if !self.done.insert(abspath(&path)) {
                    continue;
                }
                let text = std::fs::read_to_string(&path)
                    .map_err(|_| EngError::new(format!("I can't find the file \"{}\".", target), s.line, &s.file))?;
                self.visit(&text, &path, None)?;
            }
        }
        Ok(())
    }
}
