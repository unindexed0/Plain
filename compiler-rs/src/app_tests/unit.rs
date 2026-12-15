//! Screenless tests. Each program runs in its own process and working directory.
use super::{equal_values, Action, Case};
use crate::syntax::EngError;
use crate::{compile_source, llvm};
use serde_json::Value;
use std::collections::HashMap;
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

pub(super) fn run(source: &str, file: &str, cases: &[Case], files: &super::fixtures::Files, mut outcomes: Option<&mut Vec<Result<(), String>>>) -> Result<bool, EngError> {
    let dir = llvm::temp_dir("units");
    let result = (|| {
        let mut failed = 0;
        let prepare = |i: usize, case: &Case| -> Result<_, EngError> {
            let (src, name, locations) = probe(source, case, file)?;
            let program = compile_source(&src, file).map_err(|mut e| {
                if e.file == file { e.line = *locations.get(&e.line).unwrap_or(&e.line); }
                for issue in &mut e.more {
                    if issue.file == file { issue.line = *locations.get(&issue.line).unwrap_or(&issue.line); }
                }
                e
            })?;
            let binary = dir.join(format!("probe-{i}"));
            let log = dir.join(format!("output-{i}"));
            let working = dir.join(i.to_string());
            let io_error = |e: std::io::Error| EngError::new(e.to_string(), case.line, file);
            std::fs::create_dir(&working).map_err(io_error)?;
            super::fixtures::seed(&working, files, case.line, file)?;
            llvm::build(&program.prog, &program.types, &program.file, &binary)?;
            Ok((binary, log, working, name))
        };
        let execute = |case: &Case, (binary, log, working, name): (std::path::PathBuf, std::path::PathBuf, std::path::PathBuf, String)| -> Result<Result<(), String>, EngError> {
            let io_error = |e: std::io::Error| EngError::new(e.to_string(), case.line, file);
            let mut child = Command::new(&binary).current_dir(&working).stdin(Stdio::null())
                .stdout(std::fs::File::create(&log).map_err(io_error)?)
                .stderr(Stdio::null()).spawn().map_err(io_error)?;
            let start = Instant::now();
            let outcome = loop {
                if let Some(status) = child.try_wait().map_err(io_error)? {
                    let output = std::fs::File::open(&log).map_err(io_error)?;
                    break results(case, &name, output).and_then(|_| {
                        if status.success() { Ok(()) } else { Err(format!("line {}: The test process failed.", case.line)) }
                    });
                }
                if start.elapsed() >= Duration::from_secs(15) {
                    let _ = child.kill();
                    let _ = child.wait();
                    break Err(format!("line {}: The test timed out.", case.line));
                }
                std::thread::sleep(Duration::from_millis(10));
            };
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
        Ok(failed == 0)
    })();
    let _ = std::fs::remove_dir_all(dir);
    result
}
