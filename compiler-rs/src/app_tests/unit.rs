//! Screenless tests. Each program runs in its own process and working directory.
use super::{equal_values, Action, Case};
use crate::syntax::EngError;
use crate::{compile_source, compile_with_test_options, llvm};
use serde_json::Value;
use std::collections::{BTreeMap, HashMap};
use std::path::PathBuf;
use std::sync::{atomic::{AtomicBool, Ordering}, Mutex};
use std::fmt::Write;
use std::io::{BufRead, BufReader};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

fn probe(source: &str, case: &Case, file: &str) -> Result<(String, String, HashMap<u32, u32>), EngError> {
    let mut name = String::from("plainunitprobe");
    let lower = source.to_lowercase();
    while lower.contains(&name) {
        name.push('z');
    }
    if case.steps.is_empty() {
        return Err(EngError::new("Write at least one expectation.", case.line, file));
    }
    // A new command closes a trailing implicit definition without moving source lines.
    let mut out = format!("{source}\nto {name}\n");
    let mut line = source.matches('\n').count() as u32 + 3;
    let mut locations = HashMap::new();
    for (i, step) in case.steps.iter().enumerate() {
        let (actual, expected) = match &step.action {
            Action::Equal(a, b) | Action::Raise(a, b) => (a, b),
            _ => return Err(EngError::new("Tests in Plain need an app with a screen.", step.line, file)),
        };
        let _ = writeln!(out, r#"say "{name}{i}e:" and then (({expected}) as json).
try the following.
say "{name}{i}v:" and then (({actual}) as json).
if something goes wrong
say "{name}{i}x:" and then ((the error) as json).
that's all."#);
        for n in line..line + 6 {
            locations.insert(n, step.line);
        }
        line += 6;
    }
    let _ = write!(out, "that's all.\n{name}.");
    Ok((out, name, locations))
}

// Shared by the normal test runner and consumers that need authored IF metadata.
fn compile_probe(source: &str, case: &Case, file: &str, authored_ifs: bool, mock: Option<(&str, &str)>) -> Result<(crate::Program, String), EngError> {
    let (src, name, locations) = probe(source, case, file)?;
    let program = if authored_ifs {
        crate::compile_with_authored_ifs(&src, file, crate::syntax::LEXICON_JSON, false,
                                        Some(source.lines().count() as u32))
    } else if mock.is_some() {
        compile_with_test_options(&src, file, crate::syntax::LEXICON_JSON, false, None, mock)
    } else {
        compile_source(&src, file)
    }.map_err(|mut e| {
        if e.file == file { e.line = *locations.get(&e.line).unwrap_or(&e.line); }
        for issue in &mut e.more {
            if issue.file == file { issue.line = *locations.get(&issue.line).unwrap_or(&issue.line); }
        }
        e
    })?;
    Ok((program, name))
}

fn results(case: &Case, name: &str, output: std::fs::File) -> Result<(), String> {
    let mut rows: HashMap<String, Vec<String>> = HashMap::new();
    for line in BufReader::new(output).lines() {
        let line = line.map_err(|e| e.to_string())?;
        if let Some((key, value)) = line.strip_prefix(name).and_then(|s| s.split_once(':')) {
            rows.entry(key.to_string()).or_default().push(value.to_string());
        }
    }
    for (i, step) in case.steps.iter().enumerate() {
        let row = |c| rows.get(&format!("{i}{c}")).map(Vec::as_slice).unwrap_or_default();
        let (expected, values, errors) = (row('e'), row('v'), row('x'));
        if expected.len() != 1 || values.len() + errors.len() != 1 {
            return Err(format!("line {}: The test did not return both values.", step.line));
        }
        let parse = |s: &str| serde_json::from_str::<Value>(s)
            .map_err(|_| format!("line {}: The test did not return JSON values.", step.line));
        let want = parse(&expected[0])?;
        let got = parse(if values.is_empty() { &errors[0] } else { &values[0] })?;
        let raises = matches!(step.action, Action::Raise(_, _));
        if raises != !errors.is_empty() || !equal_values(&want, &got) {
            let lhs = if raises { "error " } else { "" };
            let rhs = if errors.is_empty() { "" } else { "error " };
            return Err(format!("line {}: Expected {lhs}{want}, got {rhs}{got}.", step.line));
        }
    }
    Ok(())
}

pub(super) fn run(source: &str, file: &str, cases: &[Case], files: &super::fixtures::Files, mut outcomes: Option<&mut Vec<Result<(), String>>>, mocks: Option<&super::mocks::Mocks>) -> Result<bool, EngError> {
    // Property sampling captures outcomes and is not a normal screenless unit run.
    let coverage = outcomes.is_none().then(|| std::env::var_os("PLAIN_UNIT_COVERAGE"))
        .flatten().filter(|p| !p.is_empty());
    if coverage.is_some() && !cfg!(target_os = "linux") {
        return Err(EngError::new("Native unit coverage needs Linux.", 0, file));
    }
    let rows = Mutex::new(BTreeMap::new());
    let incomplete = AtomicBool::new(false);
    let project = coverage.as_ref().and_then(|_| std::fs::canonicalize(file).ok()).and_then(|file| file.parent().map(PathBuf::from));
    let dir = llvm::temp_dir("units");
    let result = (|| {
        let mut failed = 0;
        let prepare = |i: usize, case: &Case| -> Result<_, EngError> {
            let mock = mocks.and_then(|cases| cases.get(&case.name)).map(|(name, body)| (name.as_str(), body.as_str()));
            let (program, name) = compile_probe(source, case, file, coverage.is_some(), mock)?;
            let binary = dir.join(format!("probe-{i}"));
            let log = dir.join(format!("output-{i}"));
            let working = dir.join(i.to_string());
            let io_error = |e: std::io::Error| EngError::new(e.to_string(), case.line, file);
            std::fs::create_dir(&working).map_err(io_error)?;
            super::fixtures::seed(&working, files, case.line, file)?;
            let trace = dir.join(format!("coverage-{i}"));
            let points = if coverage.is_some() {
                llvm::build_coverage(&program.prog, &program.types, &program.file, &binary,
                                     &name)?
            } else {
                llvm::build(&program.prog, &program.types, &program.file, &binary)?;
                Vec::new()
            };
            Ok((binary, log, working, name, trace, points))
        };
        let execute = |case: &Case, (binary, log, working, name, trace, points): (PathBuf, PathBuf, PathBuf, String, PathBuf, Vec<llvm::BranchPoint>)| -> Result<Result<(), String>, EngError> {
            let io_error = |e: std::io::Error| EngError::new(e.to_string(), case.line, file);
            let stderr = if coverage.is_some() {
                Stdio::from(std::fs::File::create(&trace).map_err(io_error)?)
            } else { Stdio::null() };
            let mut child = Command::new(&binary).current_dir(&working).stdin(Stdio::null())
                .stdout(std::fs::File::create(&log).map_err(io_error)?)
                .stderr(stderr).spawn().map_err(io_error)?;
            let start = Instant::now();
            let outcome = loop {
                if let Some(status) = child.try_wait().map_err(io_error)? {
                    if coverage.is_some() && !status.success() {
                        incomplete.store(true, Ordering::Relaxed);
                    }
                    let output = std::fs::File::open(&log).map_err(io_error)?;
                    break results(case, &name, output).and_then(|_| {
                        if status.success() { Ok(()) } else { Err(format!("line {}: The test process failed.", case.line)) }
                    });
                }
                if start.elapsed() >= Duration::from_secs(15) {
                    if coverage.is_some() {
                        incomplete.store(true, Ordering::Relaxed);
                    }
                    let _ = child.kill();
                    let _ = child.wait();
                    break Err(format!("line {}: The test timed out.", case.line));
                }
                std::thread::sleep(Duration::from_millis(10));
            };
            if coverage.is_some() && !incomplete.load(Ordering::Relaxed) {
                let prefix = format!("{name}coverage");
                let mut seen = std::collections::HashSet::new();
                let trace_file = std::fs::File::open(&trace).map_err(io_error)?;
                for row in BufReader::new(trace_file).split(b'\n') {
                    let row = row.map_err(io_error)?;
                    if let Ok(text) = std::str::from_utf8(&row) {
                        if let Some(id) = text.strip_prefix(&prefix).and_then(|s| s.parse::<usize>().ok()) {
                            seen.insert(id);
                        }
                    }
                }
                let mut rows = rows.lock().unwrap();
                for (id, (path, start, end, taken)) in points.into_iter().enumerate() {
                    let path = std::fs::canonicalize(&path).unwrap_or_else(|_| PathBuf::from(path));
                    let name = project.as_ref().and_then(|root| path.strip_prefix(root).ok()).unwrap_or(&path);
                    let point = rows.entry((name.to_string_lossy().into_owned(), start, end, taken)).or_insert(false);
                    *point |= seen.contains(&id);
                }
            }
            Ok(outcome)
        };
        let mut report = |case: &Case, outcome: Result<(), String>| {
            if let Some(ref mut captures) = outcomes {
                failed += usize::from(outcome.is_err());
                captures.push(outcome);
                return;
            }
            if let Err(problem) = outcome {
                failed += 1;
                println!("FAIL {}\n  {problem}", case.name);
            } else {
                println!("PASS {}", case.name);
            }
        };
        let workers = std::env::var("PLAIN_TEST_WORKERS").ok()
            .filter(|s| s.len() <= 2 && s.bytes().all(|b| b.is_ascii_digit()))
            .and_then(|s| s.parse::<usize>().ok()).filter(|n| (1..=64).contains(n)).unwrap_or(1);
        if workers == 1 {
            for (i, case) in cases.iter().enumerate() {
                report(case, execute(case, prepare(i, case)?)?);
            }
        } else {
            for (batch, chunk) in cases.chunks(workers).enumerate() {
                let mut ready = Vec::new();
                let mut issue = None;
                for (i, case) in chunk.iter().enumerate() {
                    match prepare(batch * workers + i, case) {
                        Ok(job) => ready.push(job),
                        Err(error) => {
                            issue = Some(error);
                            break;
                        }
                    }
                }
                std::thread::scope(|scope| -> Result<(), EngError> {
                    let handles = chunk.iter().zip(ready).map(|(case, job)| {
                        (case, scope.spawn(move || execute(case, job)))
                    }).collect::<Vec<_>>();
                    for (case, handle) in handles {
                        let result = handle.join().map_err(|_| EngError::new("The test worker failed.", case.line, file))?;
                        report(case, result?);
                    }
                    Ok(())
                })?;
                if let Some(error) = issue {
                    return Err(error);
                }
            }
        }
        if outcomes.is_none() {
            println!("{} tests, {} passed, {failed} failed.", cases.len(), cases.len() - failed);
        }
        if let Some(destination) = coverage {
            if incomplete.load(Ordering::Relaxed) {
                println!("Coverage incomplete: a test worker did not finish.");
                let report = serde_json::json!({"version": 1, "complete": false, "points": []});
                std::fs::write(destination, format!("{}\n", serde_json::to_string_pretty(&report).unwrap()))
                    .map_err(|e| EngError::new(e.to_string(), 0, file))?;
                return Ok(failed == 0);
            }
            let rows = rows.into_inner().unwrap();
            println!("Coverage: {}/{} branch points.", rows.values().filter(|&&hit| hit).count(), rows.len());
            let mut points = Vec::new();
            for ((file, (start_line, start_column), (end_line, end_column), taken), hit) in rows {
                let arm = if taken { "then" } else { "else" };
                if !hit { println!("  not covered: {file}:{start_line}:{start_column} ({arm})"); }
                points.push(serde_json::json!({"file": file, "span": [start_line, start_column, end_line, end_column],
                                              "kind": "branch", "arm": arm, "hit": hit}));
            }
            let report = serde_json::json!({"version": 1, "points": points});
            std::fs::write(destination, format!("{}\n", serde_json::to_string_pretty(&report).unwrap()))
                .map_err(|e| EngError::new(e.to_string(), 0, file))?;
        }
        Ok(failed == 0)
    })();
    let _ = std::fs::remove_dir_all(dir);
    result
}

#[cfg(test)]
mod coverage_precondition {
    use super::*;
    use crate::core::{walk, AuthoredSpan};
    use crate::syntax::split_sentences;

    #[test]
    fn unit_probe_keeps_same_line_conditions_from_local_import() {
        let dir = llvm::temp_dir("authored-source-tests");
        let main = dir.join("main.eng");
        let dependency = dir.join("local.eng");
        std::fs::write(&main, "use \"local.eng\".\ntest \"Scores\": expect score of 7 to be 1.\n").unwrap();
        std::fs::write(&dependency, "to find score of a number\n  if the number is greater than 0\n    give back 2 if the number is greater than 10. give back 1 if the number is greater than 5.\n  that's all.\n  give back 0.\nthat's all.\n").unwrap();

        let file = main.to_str().unwrap();
        let source = std::fs::read_to_string(file).unwrap();
        let (_, cases) = super::super::split_tests(split_sentences(&source, file).unwrap()).unwrap();
        let (ordinary, _) = compile_probe(&source, &cases[0], file, false, None).unwrap();
        let (traced, _) = compile_probe(&source, &cases[0], file, true, None).unwrap();
        assert!(walk(&ordinary.prog).iter().all(|s| s.authored_if.is_none()));
        let points: Vec<_> = walk(&traced.prog).iter().filter_map(|s| {
            s.authored_if.as_deref().map(|span| (s.file.clone(), *span))
        }).collect();
        let imported = dependency.to_str().unwrap();
        assert_eq!(points, [
            (imported.to_owned(), AuthoredSpan { start: (2, 3), end: (2, 34) }),
            (imported.to_owned(), AuthoredSpan { start: (3, 17), end: (3, 49) }),
            (imported.to_owned(), AuthoredSpan { start: (3, 63), end: (3, 94) }),
        ]);
        assert_eq!(llvm::emit(&ordinary.prog, &ordinary.types, file).unwrap(),
                   llvm::emit(&traced.prog, &traced.types, file).unwrap());
        std::fs::remove_dir_all(dir).unwrap();
    }
}
