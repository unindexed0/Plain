//! Opt-in private cache for Linux application objects only. Always link afresh.
use crate::packages::sha256;
use std::fs::{self, OpenOptions};
use std::io::{self, Write};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::process::Command;

const LIMIT: usize = 64 * 1024 * 1024;

fn private_root(path: PathBuf, uid: u32) -> Option<PathBuf> {
    if !path.is_absolute() || path.canonicalize().ok()? != path {
        return None;
    }
    for parent in path.ancestors().skip(1) {
        let st = parent.symlink_metadata().ok()?;
        if (st.uid() != 0 && st.uid() != uid) || (st.mode() & 0o022 != 0 && st.mode() & 0o1000 == 0) {
            return None;
        }
    }
    let st = path.symlink_metadata().ok()?;
    (st.is_dir() && st.uid() == uid && st.mode() & 0o7777 == 0o700).then_some(path)
}

fn object(data: &[u8]) -> bool {
    (20..=LIMIT).contains(&data.len()) && (data.starts_with(b"BC\xc0\xde")
        || (data.starts_with(b"\x7fELF") && matches!(&data[16..18], [1, 0] | [0, 1])))
}

fn checksum(key: &str, data: &[u8]) -> String {
    sha256(&[key.as_bytes(), data].concat())
}

fn read_entry(path: &Path, key: &str, uid: u32) -> Option<Vec<u8>> {
    let st = path.symlink_metadata().ok()?;
    if !st.is_file() || st.uid() != uid || st.nlink() != 1 || st.mode() & 0o7777 != 0o600 || st.len() > (LIMIT + 64) as u64 {
        return None;
    }
    let bytes = fs::read(path).ok()?;
    let data = bytes.get(64..)?;
    (object(data) && checksum(key, data).as_bytes() == &bytes[..64]).then(|| data.to_vec())
}

fn publish(entry: &Path, key: &str, data: &[u8]) -> io::Result<()> {
    if !object(data) {
        return Ok(());
    }
    let temp = entry.with_extension(format!("{}.tmp", std::process::id()));
    let mut out = OpenOptions::new().write(true).create_new(true).mode(0o600).open(&temp)?;
    let result = out.write_all(checksum(key, data).as_bytes()).and_then(|_| out.write_all(data))
        .and_then(|_| fs::rename(&temp, entry));
    if result.is_err() {
        let _ = fs::remove_file(temp);
    }
    result
}

pub(crate) fn trusted_root() -> Option<PathBuf> {
    let uid = fs::metadata("/proc/self").ok()?.uid();
    private_root(PathBuf::from(std::env::var_os("PLAIN_OBJECT_CACHE")?), uid)
}

pub fn application_input(ll: &Path, salt: &str, app: &[&str], objs: &[PathBuf]) -> Option<PathBuf> {
    let root = PathBuf::from(std::env::var_os("PLAIN_OBJECT_CACHE")?);
    input(ll, salt, app, objs, root, None).map(|(path, _)| path)
}

pub(crate) fn partition_input(ll: &Path, salt: &str, app: &[&str], objs: &[PathBuf],
                              root: &Path, slot: usize) -> Option<(PathBuf, bool)> {
    if slot >= 16 { return None; }
    input(ll, salt, app, objs, root.to_owned(), Some(slot))
}

fn input(ll: &Path, salt: &str, app: &[&str], objs: &[PathBuf],
         root: PathBuf, slot: Option<usize>) -> Option<(PathBuf, bool)> {
    let uid = fs::metadata("/proc/self").ok()?.uid();
    let root = private_root(root, uid)?;
    let cc = std::env::split_paths(&std::env::var_os("PATH")?).map(|p| p.join("clang"))
        .find(|p| p.metadata().is_ok_and(|m| m.is_file() && m.mode() & 0o111 != 0))?;
    let cc = if cc.is_absolute() { cc } else { std::env::current_dir().ok()?.join(cc) };
    let canonical = cc.canonicalize().ok()?;
    let version = Command::new(&cc).arg("--version").output().ok()?;
    if !version.status.success() {
        return None;
    }
    let mut parts = vec![
        "plain-rs-object-v1".to_owned(), env!("CARGO_PKG_VERSION").to_owned(),
        std::env::consts::ARCH.to_owned(), std::env::consts::OS.to_owned(),
        cc.to_str()?.to_owned(), canonical.to_str()?.to_owned(), sha256(&fs::read(canonical).ok()?), sha256(&version.stdout),
        sha256(include_bytes!("llvm.rs")), sha256(include_bytes!("object_cache.rs")), sha256(salt.as_bytes()),
        sha256(&fs::read(ll).ok()?),
    ];
    for o in objs {
        parts.push(sha256(&fs::read(o).ok()?));
    }
    let key = sha256(&serde_json::to_vec(&parts).ok()?);
    let entry = root.join(match slot {
        Some(i) => format!("rs-part-{i}.objcache"),
        None => format!("rs-{key}.objcache"),
    });
    let stage = ll.with_extension("o");
    let hit = if let Some(data) = read_entry(&entry, &key, uid) {
        let mut out = OpenOptions::new().write(true).create_new(true).mode(0o600).open(&stage).ok()?;
        out.write_all(&data).ok()?;
        if slot.is_none() { eprintln!("application object cache: hit"); }
        true
    } else {
        if slot.is_none() { eprintln!("application object cache: miss"); }
        if !Command::new(&cc).args(app).args(["-Wno-override-module", "-c"]).arg(ll)
            .arg("-o").arg(&stage).status().ok()?.success() {
            return None;
        }
        let data = fs::read(&stage).ok()?;
        if slot.is_some() && !object(&data) { return None; }
        let _ = publish(&entry, &key, &data);
        false
    };
    Some((stage, hit))
}
