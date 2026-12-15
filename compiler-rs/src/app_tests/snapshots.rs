use crate::pyfmt::json_str;
use std::collections::HashSet;
use std::io::{Read, Write};
use std::path::{Path, PathBuf};

pub(super) fn valid(name: &str) -> bool {
    let lower = name.to_ascii_lowercase();
    (1..=60).contains(&name.len())
        && name.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
        && !matches!(lower.as_str(), "con" | "prn" | "aux" | "nul")
        && !matches!(lower.as_bytes(), [b'c', b'o', b'm', b'0'..=b'9'] | [b'l', b'p', b't', b'0'..=b'9'])
}

fn normalized_json(raw: &str, name: &str) -> Result<String, String> {
    let mut value: serde_json::Value = serde_json::from_str(raw)
        .map_err(|_| format!("Snapshot {name} requires valid JSON."))?;
    value.sort_all_objects();
    Ok(format!("{value}\n"))
}

pub(super) struct Snapshots<'a> {
    folder: &'a Path,
    update: Option<&'a str>,
    content: Option<(String, &'static str)>,
}

impl<'a> Snapshots<'a> {
    pub(super) fn new(file: &'a str, update: Option<&'a str>, names: &[&str]) -> Result<Self, &'static str> {
        let mut seen = HashSet::new();
        if names.iter().any(|name| !seen.insert(name.to_ascii_lowercase())) {
            return Err("Snapshot names must be unique within a test file, ignoring case and format.");
        }
        if update.is_some_and(|name| !valid(name) || names.iter().filter(|&&other| other == name).count() != 1) {
            return Err("Use --update-snapshot NAME with one matching snapshot.");
        }
        Ok(Self { folder: Path::new(file).parent().filter(|p| !p.as_os_str().is_empty()).unwrap_or(Path::new(".")),
                  update, content: None })
    }

    fn path(&self, name: &str, kind: &str) -> PathBuf {
        self.folder.join(format!("{name}.snapshot.{kind}"))
    }

    pub(super) fn check(&mut self, name: &str, mut actual: String, kind: &'static str) -> Result<(), String> {
        if actual.len() > 1048576 {
            return Err(format!("Snapshot {name} is larger than 1 MiB."));
        }
        if kind == "json" {
            actual = normalized_json(&actual, name)?;
            if actual.len() > 1048576 {
                return Err(format!("Snapshot {name} is larger than 1 MiB."));
            }
        }
        if self.update == Some(name) {
            self.content = Some((actual, kind));
            return Ok(());
        }
        let path = self.path(name, kind);
        match path.symlink_metadata() {
            Ok(meta) if meta.is_file() => {}
            Ok(_) => return Err(format!("Snapshot {name} must be a regular file.")),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound =>
                return Err(format!("Snapshot {name} is missing; use --update-snapshot {name}.")),
            Err(e) => return Err(e.to_string()),
        }
        let mut data = Vec::new();
        std::fs::File::open(path).and_then(|f| f.take(1048577).read_to_end(&mut data))
            .map_err(|e| e.to_string())?;
        if data.len() > 1048576 {
            return Err(format!("Snapshot {name} is larger than 1 MiB."));
        }
        let mut expected = String::from_utf8(data)
            .map_err(|_| format!("Snapshot {name} must be UTF-8."))?;
        if kind == "json" {
            expected = normalized_json(&expected, name)?;
        }
        if expected == actual {
            return Ok(());
        }
        Err(format!("Snapshot {name} differs.\n- {}\n+ {}", json_str(&expected), json_str(&actual)))
    }

    pub(super) fn save(self) -> Result<(), String> {
        let (Some(name), Some((content, kind))) = (self.update, &self.content) else { return Ok(()); };
        let path = self.path(name, kind);
        match path.symlink_metadata() {
            Ok(meta) if meta.is_file() => {}
            Ok(_) => return Err(format!("Snapshot {name} must be a regular file.")),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
            Err(e) => return Err(e.to_string()),
        }
        let stamp = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH)
            .map_err(|e| e.to_string())?.as_nanos();
        let tmp = self.folder.join(format!(".plain-snapshot-{}-{stamp}", std::process::id()));
        let mut output = std::fs::OpenOptions::new().write(true).create_new(true).open(&tmp)
            .map_err(|e| e.to_string())?;
        let written = output.write_all(content.as_bytes());
        drop(output);
        let result = written.and_then(|_| std::fs::rename(&tmp, path)).map_err(|e| e.to_string());
        if result.is_err() { let _ = std::fs::remove_file(tmp); }
        result
    }
}
