use crate::pyfmt::json_str;
use serde_core::de::{self, Deserialize, Deserializer, MapAccess, Visitor};
use serde_json::value::RawValue;
use std::collections::{BTreeMap, HashSet};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};

pub(super) fn valid(name: &str) -> bool {
    let lower = name.to_ascii_lowercase();
    (1..=60).contains(&name.len())
        && name.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
        && !matches!(lower.as_str(), "con" | "prn" | "aux" | "nul")
        && !matches!(lower.as_bytes(), [b'c', b'o', b'm', b'0'..=b'9'] | [b'l', b'p', b't', b'0'..=b'9'])
}

fn canonical_number(raw: &str, out: &mut String) -> Result<(), ()> {
    let (mantissa, power) = raw.split_once(['e', 'E']).unwrap_or((raw, ""));
    let unsigned = mantissa.strip_prefix('-').unwrap_or(mantissa);
    let (whole, fraction) = unsigned.split_once('.').unwrap_or((unsigned, ""));
    let combined = format!("{whole}{fraction}");
    let digits = combined.trim_start_matches('0');
    let power = power.strip_prefix('+').unwrap_or(power);
    let magnitude = power.strip_prefix('-').unwrap_or(power).trim_start_matches('0');
    if magnitude.len() > 6 {
        return Err(());
    }
    let exponent: i32 = if magnitude.is_empty() { 0 } else { magnitude.parse().map_err(|_| ())? };
    let exponent = if power.starts_with('-') { -exponent } else { exponent };
    if digits.is_empty() {
        out.push('0');
        return Ok(());
    }
    let point = digits.len() as i32 + exponent - fraction.len() as i32;
    if (point - 1).abs() > 999999 {
        return Err(());
    }
    let digits = digits.trim_end_matches('0');
    if mantissa.starts_with('-') { out.push('-'); }
    match point {
        -5..=0 => {
            out.push_str("0.");
            for _ in point..0 { out.push('0'); }
            out.push_str(digits);
        }
        1..=16 => {
            let pos = point as usize;
            if pos >= digits.len() {
                out.push_str(digits);
                for _ in digits.len()..pos { out.push('0'); }
            } else {
                out.push_str(&digits[..pos]);
                out.push('.');
                out.push_str(&digits[pos..]);
            }
        }
        _ => {
            out.push_str(&digits[..1]);
            if digits.len() > 1 {
                out.push('.');
                out.push_str(&digits[1..]);
            }
            out.push('e');
            out.push_str(&(point - 1).to_string());
        }
    }
    Ok(())
}

struct UniqueObject<'a>(BTreeMap<String, &'a RawValue>);

impl<'de> Deserialize<'de> for UniqueObject<'de> {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        struct ObjectVisitor;
        impl<'de> Visitor<'de> for ObjectVisitor {
            type Value = UniqueObject<'de>;

            fn expecting(&self, fmt: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
                fmt.write_str("a JSON object with unique keys")
            }

            fn visit_map<M: MapAccess<'de>>(self, mut access: M) -> Result<Self::Value, M::Error> {
                let mut map = BTreeMap::new();
                while let Some(key) = access.next_key::<String>()? {
                    let value = access.next_value::<&'de RawValue>()?;
                    if map.insert(key, value).is_some() {
                        return Err(de::Error::custom("duplicate JSON object key"));
                    }
                }
                Ok(UniqueObject(map))
            }
        }
        deserializer.deserialize_map(ObjectVisitor)
    }
}

fn encode_json(value: &serde_json::value::RawValue, depth: usize, out: &mut String) -> Result<(), ()> {
    if depth > 127 { return Err(()); }
    let raw = value.get();
    match raw.as_bytes().first() {
        Some(b'{') => {
            let UniqueObject(map) = serde_json::from_str(raw).map_err(|_| ())?;
            out.push('{');
            for (i, (name, child)) in map.into_iter().enumerate() {
                if i > 0 { out.push(','); }
                out.push_str(&json_str(&name));
                out.push(':');
                encode_json(child, depth + 1, out)?;
            }
            out.push('}');
        }
        Some(b'[') => {
            let values: Vec<&RawValue> = serde_json::from_str(raw).map_err(|_| ())?;
            out.push('[');
            for (i, child) in values.into_iter().enumerate() {
                if i > 0 { out.push(','); }
                encode_json(child, depth + 1, out)?;
            }
            out.push(']');
        }
        Some(b'"') => {
            let text: String = serde_json::from_str(raw).map_err(|_| ())?;
            out.push_str(&json_str(&text));
        }
        Some(b'-' | b'0'..=b'9') => canonical_number(raw, out)?,
        _ => out.push_str(raw),
    }
    Ok(())
}

fn normalized_json(raw: &str, name: &str) -> Result<String, String> {
    let error = |_| format!("Snapshot {name} requires valid JSON.");
    let value: &serde_json::value::RawValue = serde_json::from_str(raw).map_err(|_| error(()))?;
    let mut out = String::new();
    encode_json(value, 0, &mut out).map_err(error)?;
    out.push('\n');
    Ok(out)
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
            if expected.len() > 1048576 {
                return Err(format!("Snapshot {name} is larger than 1 MiB."));
            }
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
