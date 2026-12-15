use crate::syntax::EngError;
use std::collections::HashSet;
use std::io::Write;
use std::path::Path;

pub(super) type Files = Vec<(String, String)>;

pub(super) fn parse(args: &[String], file: &str) -> Result<Files, EngError> {
    let invalid = || EngError::new(
        r#"Expected --fixtures [["state.txt","fresh"]]: up to 16 unique simple .txt names and text up to 4096 bytes each (32768 bytes total JSON)."#,
        0, file,
    );
    if args.is_empty() {
        return Ok(Vec::new());
    }
    if args.len() != 2 || args[0] != "--fixtures" || args[1].len() > 32768 {
        return Err(invalid());
    }
    let rows: Files = serde_json::from_str(&args[1]).map_err(|_| invalid())?;
    if rows.len() > 16 {
        return Err(invalid());
    }
    let mut seen = HashSet::new();
    for (name, data) in &rows {
        let stem = name.strip_suffix(".txt").ok_or_else(invalid)?.to_ascii_lowercase();
        if !(1..=60).contains(&stem.len())
            || !stem.bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
            || matches!(stem.as_str(), "con" | "prn" | "aux" | "nul")
            || matches!(stem.as_bytes(), [b'c', b'o', b'm', b'0'..=b'9'] | [b'l', b'p', b't', b'0'..=b'9'])
            || !seen.insert(stem)
            || data.len() > 4096 || data.contains('\0')
        {
            return Err(invalid());
        }
    }
    Ok(rows)
}

pub(super) fn seed(dir: &Path, files: &Files, line: u32, file: &str) -> Result<(), EngError> {
    for (name, text) in files {
        std::fs::OpenOptions::new().write(true).create_new(true).open(dir.join(name))
            .and_then(|mut out| out.write_all(text.as_bytes()))
            .map_err(|e| EngError::new(format!("Cannot prepare fixture {name}: {e}"), line, file))?;
    }
    Ok(())
}
