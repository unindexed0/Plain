//! Release lookup and updates for installations made by install.sh.
use std::env;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

pub(crate) const PUBLIC_REPOSITORY: &str = include_str!("../../release-repository");
const INSTALLER: &str = include_str!("../../install.sh");

fn release_repository() -> Option<String> {
    env::var("PLAIN_REPO").ok().filter(|s| !s.is_empty())
        .or_else(|| (!PUBLIC_REPOSITORY.trim().is_empty()).then(|| PUBLIC_REPOSITORY.trim().to_owned()))
}

fn version_parts(version: &str) -> Option<[u64; 3]> {
    let mut parts = version.split('.');
    let mut result = [0; 3];
    for n in &mut result {
        let part = parts.next()?;
        if part.is_empty() || !part.bytes().all(|b| b.is_ascii_digit()) || (part.len() > 1 && part.starts_with('0')) {
            return None;
        }
        *n = part.parse().ok()?;
    }
    parts.next().is_none().then_some(result)
}

pub fn version() -> &'static str {
    option_env!("PLAIN_RELEASE_TAG")
        .and_then(|tag| tag.strip_prefix('v'))
        .filter(|s| version_parts(s).is_some())
        .unwrap_or(env!("CARGO_PKG_VERSION"))
}

fn home() -> Option<PathBuf> {
    env::var_os("HOME").filter(|p| !p.is_empty()).map(PathBuf::from).filter(|p| p.is_absolute())
}

fn install_root() -> Option<PathBuf> {
    let exe = env::current_exe().ok()?.canonicalize().ok()?;
    let bin = exe.parent()?;
    let root = bin.parent()?;
    if !matches!(env::consts::OS, "linux" | "macos") || !exe.ends_with("bin/plain") {
        return None;
    }
    let configured = env::var_os("PLAIN_HOME").filter(|p| !p.is_empty()).map(PathBuf::from)
        .or_else(|| Some(home()?.join(".plain")));
    if !root.join(".plain-install").is_file() && configured.and_then(|p| p.canonicalize().ok()).as_deref() != Some(root) {
        return None;
    }
    if !root.join("lib/plain/zig/zig").is_file() || !root.join("lib/plain/gc/lib/libgc.a").is_file() {
        return None;
    }
    Some(root.to_path_buf())
}

fn latest(timeout: &str, repo: &str) -> Result<String, String> {
    let endpoint = format!("https://api.github.com/repos/{repo}/releases/latest");
    let response = Command::new("curl")
        .args(["--fail", "--silent", "--proto", "=https", "--connect-timeout", timeout, "--max-time", timeout,
               "--max-filesize", "4194304", &endpoint])
        .output().map_err(|_| "Plain needs curl to look up releases.")?;
    if !response.status.success() {
        return Err("I couldn't check for a Plain release. Try again when GitHub is reachable.".into());
    }
    let release: serde_json::Value = serde_json::from_slice(&response.stdout)
        .map_err(|_| "GitHub didn't return a Plain release.")?;
    let tag = release["tag_name"].as_str().filter(|tag| {
        tag.strip_prefix('v').and_then(version_parts).is_some()
            && release["draft"] != true && release["prerelease"] != true
    }).ok_or("GitHub didn't return a stable Plain release.")?;
    Ok(tag.to_owned())
}

fn newer(tag: &str) -> bool {
    tag.strip_prefix('v').and_then(version_parts) > version_parts(version())
}

pub fn update() -> Result<(), String> {
    let root = install_root().ok_or("plain update works with a release installed by install.sh. Use your original installation method to update this copy.")?;
    let repo = release_repository().ok_or("This copy of Plain has no configured release repository.")?;
    let tag = latest("15", &repo)?;
    if !newer(&tag) {
        println!("Plain {} is up to date.", version());
        return Ok(());
    }
    let status = Command::new("sh")
        .args(["-c", INSTALLER, "plain update", "--update", &tag])
        .env("PLAIN_REPO", &repo)
        .arg(&root)
        .arg(version())
        .stdin(Stdio::null())
        .status().map_err(|_| "I couldn't start the Plain installer.")?;
    if status.success() { Ok(()) } else { Err("Plain could not finish the update.".into()) }
}

fn cache_path() -> Option<PathBuf> {
    let cache = env::var_os("XDG_CACHE_HOME").map(PathBuf::from).filter(|p| p.is_absolute())
        .or_else(|| Some(home()?.join(".cache")))?;
    Some(cache.join("plain").join("release-check"))
}

#[cfg(unix)]
fn claim_check(path: &Path) -> Option<()> {
    use std::fs::{self, OpenOptions};
    use std::io::{Read, Seek, SeekFrom, Write};
    use std::os::fd::AsRawFd;
    use std::time::{SystemTime, UNIX_EPOCH};

    extern "C" {
        fn flock(fd: std::ffi::c_int, operation: std::ffi::c_int) -> std::ffi::c_int;
    }
    fs::create_dir_all(path.parent()?).ok()?;
    let mut file = OpenOptions::new().create(true).truncate(false).read(true).write(true).open(path).ok()?;
    // Both Linux and Darwin use 2 for an exclusive lock and 4 for non-blocking.
    if unsafe { flock(file.as_raw_fd(), 2 | 4) } != 0 {
        return None;
    }
    let now = SystemTime::now().duration_since(UNIX_EPOCH).ok()?.as_secs();
    let mut timestamp = String::new();
    (&mut file).take(64).read_to_string(&mut timestamp).ok()?;
    if timestamp.trim().parse::<u64>().is_ok_and(|last| now >= last && now - last < 86_400) {
        return None;
    }
    file.seek(SeekFrom::Start(0)).ok()?;
    file.set_len(0).ok()?;
    writeln!(file, "{now}").ok()
}

#[cfg(not(unix))]
fn claim_check(_: &Path) -> Option<()> { None }

pub fn notify() {
    if env::var_os("PLAIN_NO_UPDATE_CHECK").is_some_and(|v| !v.is_empty()) || install_root().is_none() {
        return;
    }
    let Some(repo) = release_repository() else { return };
    if cache_path().and_then(|path| claim_check(&path)).is_none() {
        return;
    }
    if let Ok(tag) = latest("2", &repo) {
        if newer(&tag) {
            eprintln!("Plain {tag} is available. Update with plain update.");
        }
    }
}
