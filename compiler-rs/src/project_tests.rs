//! Directory discovery and aggregation for the test command.
use std::fs;
use std::io;
use std::path::{Path, PathBuf};

use crate::{app_tests, syntax};

fn discover(root: &Path, found: &mut Vec<PathBuf>) -> io::Result<()> {
    for entry in fs::read_dir(root)? {
        let entry = entry?;
        let ty = entry.file_type()?;
        let path = entry.path();
        if ty.is_dir() {
            let name = entry.file_name();
            let name = name.to_string_lossy();
            if !name.starts_with('.') && !matches!(name.as_ref(), "plain-packages" | "__pycache__" | "node_modules" | "target") {
                discover(&path, found)?;
            }
        } else if ty.is_file() && path.file_name().is_some_and(|name| name.to_string_lossy().ends_with(".eng")) {
            found.push(path);
        }
    }
    Ok(())
}

fn label(root: &Path, file: &Path) -> String {
    file.strip_prefix(root).unwrap_or(file).iter()
        .map(|part| part.to_string_lossy())
        .collect::<Vec<_>>().join("/")
}

pub fn run(root: &Path) -> bool {
    let mut found = Vec::new();
    if let Err(error) = discover(root, &mut found) {
        eprintln!("I couldn't search {}: {}.", root.display(), error);
        return false;
    }
    found.sort_by_cached_key(|file| label(root, file));
    let (mut ran, mut failed) = (0, 0);
    for file in found {
        let shown = label(root, &file);
        let path = file.to_string_lossy();
        let candidate = fs::read_to_string(&file).map_err(|error| error.to_string()).and_then(|source| {
            let sentences = syntax::split_sentences(&source, &path).map_err(|error| error.report(&shown))?;
            Ok(sentences.iter().any(|s| app_tests::test_header(&s.text)).then_some(source))
        });
        match candidate {
            Ok(None) => continue,
            Ok(Some(source)) => {
                println!("Testing {shown}");
                match app_tests::run_tests(&source, &path, &[]) {
                    Ok(true) => {}
                    Ok(false) => failed += 1,
                    Err(error) => {
                        eprintln!("{}", error.report(&shown));
                        failed += 1;
                    }
                }
            }
            Err(error) => {
                println!("Testing {shown}");
                eprintln!("{error}");
                failed += 1;
            }
        }
        ran += 1;
    }
    if ran == 0 {
        println!("No tests found.");
    } else {
        println!("{ran} test files, {} passed, {failed} failed.", ran - failed);
    }
    failed == 0
}
