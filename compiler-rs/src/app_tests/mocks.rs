//! Read bounded test-only local module substitutions.
use std::collections::BTreeMap;
use std::io::Read;

use super::{Case, EngError};

pub(super) type Mocks = BTreeMap<String, (String, String)>;

const BAD: &str = "--mock needs a JSON array of up to 16 [case, imported.eng, replacement.eng] triples.";

fn local_name(name: &str) -> bool {
    name.strip_suffix(".eng").is_some_and(|stem| {
        (1..=60).contains(&stem.len())
            && stem.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'-' || c == b'_')
    })
}

pub(super) fn parse(args: &[String], path: &str) -> Result<Mocks, EngError> {
    let invalid = || EngError::new(BAD, 0, path);
    if args.len() != 1 { return Err(invalid()); }
    let rows = serde_json::from_str::<Vec<[String; 3]>>(&args[0]).map_err(|_| invalid())?;
    if !(1..=16).contains(&rows.len()) { return Err(invalid()); }
    let mut mocks = Mocks::new();
    for [case, target, replacement] in rows {
        if !(1..=120).contains(&case.len()) || mocks.contains_key(&case)
            || !local_name(&target) || !local_name(&replacement)
            || target.eq_ignore_ascii_case(&replacement)
        {
            return Err(invalid());
        }
        let stub = std::path::Path::new(path).with_file_name(&replacement);
        if !std::fs::symlink_metadata(&stub).is_ok_and(|m| m.is_file()) {
            return Err(EngError::new(format!("Mock replacement \"{replacement}\" must be a regular sibling file."), 0, path));
        }
        let mut bytes = Vec::new();
        std::fs::File::open(&stub).and_then(|f| f.take(16385).read_to_end(&mut bytes)).map_err(|_| invalid())?;
        if bytes.len() > 16384 { return Err(invalid()); }
        let body = String::from_utf8(bytes).map_err(|_| invalid())?;
        mocks.insert(case, (target, body));
    }
    Ok(mocks)
}

pub(super) fn validate(mocks: &Mocks, cases: &[Case], path: &str) -> Result<(), EngError> {
    for name in mocks.keys() {
        if cases.iter().filter(|case| &case.name == name).count() != 1 {
            return Err(EngError::new(format!("Mock case \"{name}\" must name exactly one screenless test."), 0, path));
        }
    }
    Ok(())
}
