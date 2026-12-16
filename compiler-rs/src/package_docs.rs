//! Versioned docs with the normal named resolver and locked checker.
use std::path::PathBuf;
use crate::{core::Pat, packages, parser, syntax::Lexicon, types};
use serde_json::{Value, json};

struct Scratch(PathBuf);

impl Scratch {
    fn new() -> Result<Self, String> {
        let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_err(|e| e.to_string())?;
        for n in 0..32 {
            let path = std::env::temp_dir().join(format!("plain-package-docs-{}-{}-{n}", std::process::id(), now.as_nanos()));
            let mut builder = std::fs::DirBuilder::new();
            #[cfg(unix)]
            {
                use std::os::unix::fs::DirBuilderExt;
                builder.mode(0o700);
            }
            match builder.create(&path) {
                Ok(()) => return Ok(Self(path)),
                Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => continue,
                Err(e) => return Err(e.to_string()),
            }
        }
        Err("Could not create a temporary directory.".into())
    }
}

impl Drop for Scratch {
    fn drop(&mut self) { let _ = std::fs::remove_dir_all(&self.0); }
}

fn annotations(source: &str, line: u32) -> (Vec<String>, Vec<String>) {
    let preceding: Vec<&str> = source.lines().take(line.saturating_sub(1) as usize).collect();
    let (mut comments, mut examples) = (vec![], vec![]);
    for line in preceding.into_iter().rev() {
        let row = line.trim();
        let prefix = row.strip_prefix('#').or_else(|| {
            row.get(..5).filter(|s| s.eq_ignore_ascii_case("Note:")).map(|_| &row[5..])
        });
        let Some(text) = prefix.map(str::trim_start) else { break };
        if let Some(example) = text.strip_prefix("Example:") {
            examples.push(example.trim().to_string());
        } else {
            comments.push(text.to_string());
        }
    }
    comments.reverse();
    examples.reverse();
    (comments, examples)
}

pub fn generate(args: &[String]) -> Result<Value, String> {
    let bad = "Use: plain docs PACKAGE X.Y.Z.";
    if args.len() != 2 { return Err(bad.into()); }
    let (name, version) = (&args[0], &args[1]);
    if !name.as_bytes().first().is_some_and(u8::is_ascii_alphanumeric)
        || !name.bytes().all(|x| x.is_ascii_alphanumeric() || x == b'_' || x == b'-')
        || version.split('.').count() != 3
        || !version.split('.').all(|s| !s.is_empty() && s.bytes().all(|x| x.is_ascii_digit())) {
        return Err(bad.into());
    }
    let scratch = Scratch::new()?;
    let caller = scratch.0.join("example.eng");
    let destination = caller.to_str().ok_or("Temporary directory is not UTF-8.")?;
    let root = scratch.0.to_str().ok_or("Temporary directory is not UTF-8.")?;
    let entry = format!("use the package \"{name}\" version \"{version}\".\n");
    std::fs::write(&caller, &entry).map_err(|e| e.to_string())?;
    packages::get(destination, &Lexicon::load()).map_err(|e| e.message)?;
    let lock_text = std::fs::read_to_string(scratch.0.join("plain.lock")).map_err(|e| e.to_string())?;
    let lock: Value = serde_json::from_str(&lock_text).map_err(|e| e.to_string())?;
    let chosen = &lock["names"][name];
    if chosen["version"].as_str() != Some(version) {
        return Err(format!("The registry did not select exactly \"{version}\" for \"{name}\"."));
    }
    let address = chosen["url"].as_str().ok_or("Missing registry address in plain.lock.")?;
    let module = packages::cached(root, address);
    let source = std::fs::read_to_string(&module).map_err(|e| e.to_string())?;
    let hash = packages::sha256(source.as_bytes());
    if lock["packages"][address].as_str() != Some(&hash) {
        return Err("The package bytes differ from plain.lock.".into());
    }
    let (mut program, funcs) = parser::parse_program(&entry, destination, &mut Lexicon::load(), false)
        .map_err(|e| e.message)?;
    let declarations = funcs.modules.declarations.get(&module).filter(|x| !x.is_empty())
        .ok_or("Documentation requires a named package entry with explicit exports.")?;
    let inferred = types::check(&mut program, &funcs).map_err(|e| e.message)?;
    let mut names: Vec<&String> = declarations.iter().filter_map(|(n, (public, _))| public.then_some(n)).collect();
    names.sort();
    let mut entries = Vec::new();
    for public in names {
        let sig = &funcs.modules.bindings[&module][public];
        let (comments, samples) = annotations(&source, sig.line);
        let mut examples = Vec::new();
        for sample in samples {
            if sample.is_empty() { return Err(format!("Empty Example for \"{public}\".")); }
            for sentence in crate::syntax::split_sentences(&sample, destination).map_err(|e| e.message)? {
                if parser::use_target(&sentence, &Lexicon::load()).map_err(|e| e.message)?.is_some() {
                    return Err(format!("Example for \"{public}\" must not import another file."));
                }
            }
            let example = entry.clone() + &sample + "\n";
            let (mut program, funcs) = parser::parse_program(&example, destination, &mut Lexicon::load(), false)
                .map_err(|e| format!("Example for \"{public}\": {}", e.message))?;
            types::check(&mut program, &funcs).map_err(|e| format!("Example for \"{public}\": {}", e.message))?;
            examples.push(example);
        }
        let call = sig.pattern.iter().map(|p| match p {
            Pat::Param(name) => format!("<{name}>"),
            Pat::Lit { value, .. } => value.clone(),
        }).collect::<Vec<_>>().join(" ");
        let (parameters, result) = inferred.documentation_types(sig);
        let parameters: Vec<Value> = sig.params.iter().zip(parameters).map(|(p, t)| json!({"name":p, "type":t})).collect();
        entries.push(json!({"name":public, "call":call, "parameters":parameters, "result":result,
                            "comments":comments, "examples":examples}));
    }
    Ok(json!({"schema":1, "package":name, "version":version, "url":address, "sha256":hash,
              "lock":lock, "functions":entries}))
}
