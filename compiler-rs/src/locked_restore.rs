//! Restore a clean cache only, from the pinned dependency graph.
use crate::{packages, parser, syntax};

const MAX_FILES: usize = 128;
const MAX_BYTES: usize = 8 * 1024 * 1024;
pub const USAGE: &str = "Write: get --locked FILE.";

#[cfg(not(all(target_os = "linux", target_env = "gnu")))]
pub fn restore(_: &str, _: &syntax::Lexicon) -> Result<usize, String> {
    Err("Locked restore requires GNU/Linux.".into())
}

#[cfg(all(target_os = "linux", target_env = "gnu"))]
mod linux {
    use super::*;
    use std::collections::{BTreeSet, HashSet};
    use std::ffi::{c_char, CString};
    use std::fs;
    use std::io::Read;
    use std::os::unix::{ffi::OsStrExt, fs::DirBuilderExt};
    use std::path::{Component, Path, PathBuf};
    use std::process::{Command, Stdio};

    extern "C" {
        fn renameat2(a: i32, from: *const c_char, b: i32, to: *const c_char, flags: u32) -> i32;
    }

    fn bounded_download(url: &str) -> Result<Vec<u8>, String> {
        let message = || format!("Could not read locked address: {url}.");
        let mut child = Command::new("curl")
            .args(["-fsSL", "--max-time", "30", "-A", "plain-get", url])
            .stdout(Stdio::piped()).stderr(Stdio::null()).spawn().map_err(|_| message())?;
        let mut bytes = Vec::new();
        let read = child.stdout.take().unwrap().take((MAX_BYTES + 1) as u64).read_to_end(&mut bytes);
        if read.is_err() || bytes.len() > MAX_BYTES { let _ = child.kill(); }
        let status = child.wait().map_err(|_| message())?;
        if bytes.len() > MAX_BYTES { return Err("Locked restore size limit exceeded.".into()); }
        if read.is_err() || !status.success() { return Err(message()); }
        Ok(bytes)
    }

    fn limited_read(path: &Path, message: &str) -> Result<Vec<u8>, String> {
        let mut bytes = Vec::new();
        fs::File::open(path).map_err(|_| message)?.take((MAX_BYTES + 1) as u64)
            .read_to_end(&mut bytes).map_err(|_| message)?;
        if bytes.len() > MAX_BYTES { return Err("Locked restore size limit exceeded.".into()); }
        Ok(bytes)
    }

    fn version_matches(version: &str, wanted: &str) -> bool {
        if wanted.is_empty() { return true; }
        let mut components = version.split('.');
        wanted.split('.').all(|part| components.next()
            .is_some_and(|actual| actual.trim_start_matches('0') == part.trim_start_matches('0')))
    }

    struct State<'a> {
        root: &'a str,
        cache: &'a Path,
        lx: &'a syntax::Lexicon,
        lock: &'a serde_json::Value,
        main: &'a str,
        local: HashSet<PathBuf>,
        urls: HashSet<String>,
        destinations: BTreeSet<PathBuf>,
        stage: Vec<(PathBuf, Vec<u8>)>,
        total: usize,
    }

    impl State<'_> {
        fn visit_local(&mut self, path: &Path) -> Result<(), String> {
            let bytes = limited_read(path, "Could not read locked project source.")?;
            self.total += bytes.len();
            if self.total > MAX_BYTES { return Err("Locked restore size limit exceeded.".into()); }
            let text = std::str::from_utf8(&bytes).map_err(|_| "Invalid UTF-8 in locked project source.")?;
            self.visit(text, path, None)
        }


        fn visit(&mut self, text: &str, file: &Path, base: Option<&str>) -> Result<(), String> {
            if self.local.len() + self.urls.len() >= MAX_FILES {
                return Err("Locked restore file limit exceeded.".into());
            }
            if base.is_none() && !self.local.insert(file.to_path_buf()) { return Ok(()); }
            let loc = file.to_string_lossy();
            let error = |e: syntax::EngError| e.report(self.main);
            for sentence in syntax::split_sentences(text, &loc).map_err(error)? {
                let Some(target) = parser::use_target(&sentence, self.lx).map_err(error)? else { continue; };
                let address = if let Some(rest) = target.strip_prefix("package:") {
                    let (name, wanted) = rest.split_once('@').unwrap_or((rest, ""));
                    let row = &self.lock["names"][name];
                    let version = row["version"].as_str().unwrap_or("");
                    let valid = !version.is_empty() && version.split('.').all(|piece| !piece.is_empty() && piece.bytes().all(|b| b.is_ascii_digit()));
                    let matches = version_matches(version, wanted);
                    match row["url"].as_str() {
                        Some(url) if valid && matches => url.to_string(),
                        _ => return Err(format!("No matching locked version for package {name}.")),
                    }
                } else if packages::is_address(&target) {
                    target
                } else if let Some(url) = base {
                    packages::joined(url, &target)
                } else {
                    let path = file.parent().unwrap().join(target).canonicalize().map_err(|e| e.to_string())?;
                    if !self.local.contains(&path) {
                        self.visit_local(&path)?;
                    }
                    continue;
                };
                if !packages::is_address(&address) { return Err("Unsupported locked address.".into()); }
                packages::check_address(&address, sentence.line, &sentence.file).map_err(error)?;
                let Some(expected) = self.lock["packages"][&address].as_str().filter(|h| {
                    h.len() == 64 && h.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
                }) else { return Err("No valid digest for locked address.".into()); };
                if !self.urls.insert(address.clone()) { continue; }
                let path = PathBuf::from(packages::cached(self.root, &address));
                let relative = path.strip_prefix(self.cache).map_err(|_| "Unsafe locked cache destination.")?;
                if relative.components().any(|c| !matches!(c, Component::Normal(_))) || relative.as_os_str().is_empty() {
                    return Err("Unsafe locked cache destination.".into());
                }
                if !self.destinations.insert(relative.to_path_buf()) {
                    return Err("Two locked addresses share a cache location.".into());
                }
                let data = bounded_download(&address)?;
                self.total += data.len();
                if self.total > MAX_BYTES { return Err("Locked restore size limit exceeded.".into()); }
                if packages::sha256(&data) != expected { return Err(format!("SHA-256 mismatch for {address}.")); }
                let text = std::str::from_utf8(&data).map_err(|_| "Invalid UTF-8 in locked package.")?;
                self.visit(text, &path, Some(&address))?;
                self.stage.push((relative.to_path_buf(), data));
            }
            Ok(())
        }
    }

    struct Stage(PathBuf);
    impl Drop for Stage {
        fn drop(&mut self) { let _ = fs::remove_dir_all(&self.0); }
    }

    pub fn restore(main: &str, lx: &syntax::Lexicon) -> Result<usize, String> {
        let main = Path::new(main);
        let io_error = |e: std::io::Error| e.to_string();
        let root = main.parent().filter(|p| !p.as_os_str().is_empty()).unwrap_or(Path::new(".")).canonicalize().map_err(io_error)?;
        let lock_path = root.join("plain.lock");
        let lock_bytes = limited_read(&lock_path, "Could not read plain.lock.")?;
        let lock: serde_json::Value = serde_json::from_slice(&lock_bytes).map_err(|_| "Invalid plain.lock.")?;
        if !lock["names"].is_object() || !lock["packages"].is_object() { return Err("Invalid plain.lock.".into()); }
        if lock["edition"].as_str() != Some("2026") { return Err("Unsupported lock edition.".into()); }
        let cache = root.join("plain-packages");
        match fs::symlink_metadata(&cache) {
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
            Ok(_) => return Err("Locked restore requires a missing plain-packages directory.".into()),
            Err(e) => return Err(io_error(e)),
        }
        let basename = main.file_name().ok_or("No locked entry file.")?;
        let entry = root.join(basename);
        let mut state = State { root: root.to_str().ok_or("Invalid entry directory.")?, cache: &cache,
            lx, lock: &lock, main: basename.to_str().ok_or("Invalid entry file.")?, local: HashSet::new(),
            urls: HashSet::new(), destinations: BTreeSet::new(), stage: Vec::new(), total: 0 };
        state.visit_local(&entry)?;
        if state.stage.is_empty() { return Ok(0); }
        let stage = (0..32).find_map(|n| {
            let path = root.join(format!(".plain-locked-{}-{n}", std::process::id()));
            fs::DirBuilder::new().mode(0o700).create(&path).ok().map(|_| Stage(path))
        }).ok_or("Could not stage locked cache.")?;
        let pending = stage.0.join("cache");
        for (relative, bytes) in &state.stage {
            let destination = pending.join(relative);
            fs::create_dir_all(destination.parent().unwrap()).map_err(io_error)?;
            fs::write(destination, bytes).map_err(io_error)?;
        }
        if limited_read(&lock_path, "Could not read plain.lock.")? != lock_bytes { return Err("plain.lock changed during locked restore.".into()); }
        let fail = "Could not publish locked cache without replacing it.";
        let from = CString::new(pending.as_os_str().as_bytes()).map_err(|_| fail)?;
        let to = CString::new(cache.as_os_str().as_bytes()).map_err(|_| fail)?;
        // Private sibling directory, with no-replace publication to the final name.
        if unsafe { renameat2(-100, from.as_ptr(), -100, to.as_ptr(), 1) } != 0 { return Err(fail.into()); }
        Ok(state.stage.len())
    }
}
#[cfg(all(target_os = "linux", target_env = "gnu"))]
pub use linux::restore;
