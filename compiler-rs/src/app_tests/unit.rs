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

pub(super) fn run(source: &str, file: &str, cases: &[Case], files: &super::fixtures::Files, outcomes: Option<&mut Vec<Result<(), String>>>, mocks: Option<&super::mocks::Mocks>) -> Result<bool, EngError> {
    run_inner(source, file, cases, files, outcomes, mocks, None)
}

pub(super) fn run_inner(source: &str, file: &str, cases: &[Case], files: &super::fixtures::Files, outcomes: Option<&mut Vec<Result<(), String>>>, mocks: Option<&super::mocks::Mocks>,
             returns: Option<&mut Option<BTreeMap<llvm::TracePoint, bool>>>) -> Result<bool, EngError> {
    run_statement_preview(source, file, cases, files, outcomes, mocks, returns, llvm::CoveragePreview::Return)
}

pub(super) fn run_statement_preview(source: &str, file: &str, cases: &[Case], files: &super::fixtures::Files, mut outcomes: Option<&mut Vec<Result<(), String>>>, mocks: Option<&super::mocks::Mocks>,
             returns: Option<&mut Option<BTreeMap<llvm::TracePoint, bool>>>, preview: llvm::CoveragePreview) -> Result<bool, EngError> {
    // Property sampling captures outcomes and is not a normal screenless unit run.
    let coverage = outcomes.is_none().then(|| std::env::var_os("PLAIN_UNIT_COVERAGE"))
        .flatten().filter(|p| !p.is_empty());
    let tracing = coverage.is_some();
    let tracing = tracing || returns.is_some();
    if tracing && !cfg!(target_os = "linux") {
        return Err(EngError::new("Native unit coverage needs Linux.", 0, file));
    }
    let rows = Mutex::new(BTreeMap::new());
    let incomplete = AtomicBool::new(false);
    let project = tracing.then(|| std::fs::canonicalize(file).ok()).flatten().and_then(|file| file.parent().map(PathBuf::from));
    let dir = llvm::temp_dir("units");
    let result = (|| {
        let mut failed = 0;
        let prepare = |i: usize, case: &Case| -> Result<_, EngError> {
            let mock = mocks.and_then(|cases| cases.get(&case.name)).map(|(name, body)| (name.as_str(), body.as_str()));
            let (program, name) = compile_probe(source, case, file, tracing, mock)?;
            let binary = dir.join(format!("probe-{i}"));
            let log = dir.join(format!("output-{i}"));
            let working = dir.join(i.to_string());
            let io_error = |e: std::io::Error| EngError::new(e.to_string(), case.line, file);
            std::fs::create_dir(&working).map_err(io_error)?;
            super::fixtures::seed(&working, files, case.line, file)?;
            let trace = dir.join(format!("coverage-{i}"));
            let points = if tracing {
                if returns.is_some() {
                    llvm::build_statement_coverage(&program.prog, &program.types, &program.file, &binary, &name, preview)?
                } else {
                    llvm::build_coverage(&program.prog, &program.types, &program.file, &binary, &name)?
                }
            } else {
                llvm::build(&program.prog, &program.types, &program.file, &binary)?;
                Vec::new()
            };
            Ok((binary, log, working, name, trace, points))
        };
        let execute = |case: &Case, (binary, log, working, name, trace, points): (PathBuf, PathBuf, PathBuf, String, PathBuf, Vec<llvm::TracePoint>)| -> Result<Result<(), String>, EngError> {
            let io_error = |e: std::io::Error| EngError::new(e.to_string(), case.line, file);
            let stderr = if tracing {
                Stdio::from(std::fs::File::create(&trace).map_err(io_error)?)
            } else { Stdio::null() };
            let mut child = Command::new(&binary).current_dir(&working).stdin(Stdio::null())
                .stdout(std::fs::File::create(&log).map_err(io_error)?)
                .stderr(stderr).spawn().map_err(io_error)?;
            let start = Instant::now();
            let outcome = loop {
                if let Some(status) = child.try_wait().map_err(io_error)? {
                    if tracing && !status.success() {
                        incomplete.store(true, Ordering::Relaxed);
                    }
                    let output = std::fs::File::open(&log).map_err(io_error)?;
                    break results(case, &name, output).and_then(|_| {
                        if status.success() { Ok(()) } else { Err(format!("line {}: The test process failed.", case.line)) }
                    });
                }
                if start.elapsed() >= Duration::from_secs(15) {
                    if tracing {
                        incomplete.store(true, Ordering::Relaxed);
                    }
                    let _ = child.kill();
                    let _ = child.wait();
                    break Err(format!("line {}: The test timed out.", case.line));
                }
                std::thread::sleep(Duration::from_millis(10));
            };
            if tracing && !incomplete.load(Ordering::Relaxed) {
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
        if let Some(capture) = returns {
            *capture = (!incomplete.load(Ordering::Relaxed)).then(|| rows.into_inner().unwrap());
            return Ok(failed == 0);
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
                let arm = taken.label();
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

#[cfg(test)]
mod return_sites_test {
    use super::*;
    use crate::core::{walk, St};
    use crate::syntax::split_sentences;
    use std::collections::BTreeSet;

    #[test]
    fn imported_return_sites_survive_clones() {
        use crate::core::{return_sites, clone_body};
        let dir = llvm::temp_dir("authored-return-tests");
        let main = dir.join("main.eng");
        let dependency = dir.join("local.eng");
        std::fs::write(&main, "use \"local.eng\".\n\
            test \"Seven\": expect score of 7 to be 1.\n\
            test \"High\": expect score of 17 to be 2.\n\
            test \"Low\": expect score of 1 to be 0.\n").unwrap();
        std::fs::write(&dependency, "to find score of a number\n  give back 2 if the number is greater than 10. give back 1 if the number is greater than 5.\n  give back 0.\nthat's all.\n").unwrap();
        let file = main.to_str().unwrap();
        let source = std::fs::read_to_string(file).unwrap();
        let (_, cases) = super::super::split_tests(split_sentences(&source, file).unwrap()).unwrap();
        let (ordinary, _) = compile_probe(&source, &cases[0], file, false, None).unwrap();
        assert!(walk(&ordinary.prog).iter().all(|s| return_sites::lookup(s).is_none()));

        let high = ((2, 3), (2, 14));
        let seven = ((2, 49), (2, 60));
        let low = ((3, 3), (3, 14));
        let expected_sites = BTreeSet::from([high, seven, low]);
        let cloned = return_sites::scoped(|| {
            let (program, _) = compile_probe(&source, &cases[0], file, true, None).unwrap();
            let returns = walk(&program.prog).into_iter()
                .filter(|s| matches!(s.k, St::Return(_))).collect::<Vec<_>>();
            let cloned = clone_body(&returns, "a", "b");
            for nodes in [&returns, &cloned] {
                let sites = nodes.iter().filter_map(|s| {
                    let span = return_sites::lookup(s)?;
                    assert_eq!(PathBuf::from(&s.file), dependency);
                    Some((span.start, span.end))
                }).collect::<BTreeSet<_>>();
                assert_eq!(sites, expected_sites);
            }
            cloned
        });
        assert!(cloned.iter().all(|s| return_sites::lookup(s).is_none()));
        std::fs::remove_dir_all(dir).unwrap();
    }
}

#[cfg(all(test, target_os = "linux"))]
mod native_unit_returns {
    use super::*;
    use crate::syntax::split_sentences;

    #[test]
    fn imported_returns_are_per_case_and_exclude_generated_code() {
        if !Command::new("clang").arg("--version").output().is_ok_and(|p| p.status.success()) { return; }
        let dir = llvm::temp_dir("return-unit");
        let main = dir.join("main.eng");
        let file = main.to_str().unwrap();
        std::fs::write(dir.join("local.eng"), r#"to find score of a number
  give back "big" if the number is greater than 10. give back "yes" if the number is greater than 5.
  give back "no".
that's all.
"#).unwrap();
        let src = r#"use "local.eng".
test "High": expect score of 11 to be "big".
test "Mid": expect score of 7 to be "yes".
test "Low": expect score of 0 to be "no".
test "Mismatch": expect score of 0 to be "big".
"#;
        let check = |source: &str, i, passed, hits: Option<[bool; 3]>| {
            std::fs::write(&main, source).unwrap();
            let (_, cases) = super::super::split_tests(split_sentences(source, file).unwrap()).unwrap();
            let mut rows = Some(BTreeMap::new());
            let ok = crate::core::return_sites::scoped(|| {
                run_inner(source, file, std::slice::from_ref(&cases[i]), &vec![], None, None, Some(&mut rows))
            }).unwrap();
            assert_eq!(ok, passed);
            let site = |l, s, e| ("local.eng".to_owned(), (l, s), (l, e), llvm::TraceArm::Return);
            assert_eq!(rows, hits.map(|[a,b,c]| BTreeMap::from([
                (site(2,3,18),a), (site(2,53,68),b), (site(3,3,17),c)
            ])));
        };
        check(src, 0, true, Some([true,false,false]));
        check(src, 1, true, Some([false,true,false]));
        check(src, 2, true, Some([false,false,true]));
        check(src, 3, false, Some([false,false,true]));
        check(&src.replace("test \"High", "fail with (score of 11).\ntest \"High"), 0, false, None);
        std::fs::remove_dir_all(dir).unwrap();
    }
}

#[cfg(all(test, target_os = "linux"))]
#[test]
fn private_unit_return_cross_backend() {
    let Some(path) = std::env::var_os("PLAIN_PRIVATE_UNIT_RETURN_FIXTURE") else { return };
    let path = PathBuf::from(path);
    let file = path.to_str().unwrap();
    let source = std::fs::read_to_string(file).unwrap();
    let (_, cases) = super::split_tests(crate::syntax::split_sentences(&source, file).unwrap()).unwrap();
    let mut captured = Vec::new();
    for case in &cases {
        let mut points = None;
        let passed = crate::core::return_sites::scoped(|| {
            run_inner(&source, file, std::slice::from_ref(case), &vec![], None, None, Some(&mut points))
        }).unwrap();
        let rows = points.map(|points| points.into_iter().map(|((file, start, end, arm), hit)| {
            assert_eq!(arm, llvm::TraceArm::Return);
            serde_json::json!([file, [start.0, start.1, end.0, end.1], "return", hit])
        }).collect::<Vec<_>>());
        captured.push(serde_json::json!([case.name, passed, rows]));
    }
    println!("UNIT_RETURN_PARITY:{}", serde_json::to_string(&captured).unwrap());
}

#[cfg(all(test, target_os = "linux"))]
#[test]
fn native_statement_preview_keeps_prints_separate_from_returns() {
    use crate::syntax::split_sentences;
    if !Command::new("clang").arg("--version").output().is_ok_and(|p| p.status.success()) { return; }
    let dir = llvm::temp_dir("print-unit");
    let source = r#"to find score of a number
  say "α". say "β" if the number is 2. say "γ".
  give back the number.
that's all.
test "One": expect score of 1 to be 1.
"#;
    let main = dir.join("direct.eng");
    std::fs::write(&main, source).unwrap();
    let file = main.to_str().unwrap();
    let (_, cases) = super::split_tests(split_sentences(source, file).unwrap()).unwrap();
    crate::core::return_sites::scoped(|| {
        use crate::core::{clone_body, return_sites, walk, St};
        let (program, _) = compile_probe(source, &cases[0], file, true, None).unwrap();
        let prints = walk(&program.prog).into_iter().filter(|s| matches!(s.k, St::Print(_))).collect::<Vec<_>>();
        let clones = clone_body(&prints, "old", "new");
        for nodes in [&prints, &clones] {
            let columns = nodes.iter()
                .filter_map(|s| return_sites::lookup(s).map(|span| (span.start, span.end)))
                .collect::<std::collections::BTreeSet<_>>();
            assert_eq!(columns, [((2, 3), (2, 10)), ((2, 12), (2, 19)), ((2, 40), (2, 47))]
                .into_iter().collect::<std::collections::BTreeSet<_>>());
        }
    });
    let point = |l, start, end, arm| ("direct.eng".into(), (l, start), (l, end), arm);
    for prints in [false, true] {
        let mut rows = None;
        let passed = crate::core::return_sites::scoped(|| {
            run_statement_preview(source, file, &cases, &vec![], None, None, Some(&mut rows), if prints { llvm::CoveragePreview::Statement } else { llvm::CoveragePreview::Return })
        }).unwrap();
        assert!(passed);
        let mut expected = BTreeMap::from([(point(3, 3, 23, llvm::TraceArm::Return), true)]);
        if prints {
            expected.extend([
                (point(2, 3, 10, llvm::TraceArm::Print), true),
                (point(2, 12, 19, llvm::TraceArm::Print), false),
                (point(2, 40, 47, llvm::TraceArm::Print), true),
            ]);
        }
        assert_eq!(rows, Some(expected));
    }
    std::fs::remove_dir_all(dir).unwrap();
}

#[cfg(test)]
#[test]
fn explicit_set_spans_survive_same_line_nesting_and_clones() {
    use crate::core::{clone_body, return_sites, walk, St};
    use std::collections::BTreeSet;
    let source = r#"set heading to "α". set count to 1.
to find score of a number
  set result to 2. set result to 3 if the number is 4.
  double result.
  give back result.
that's all.
set tail to 9.
say score of count.
"#;
    let file = "set-preview.eng";
    let expected = BTreeSet::from([
        ((1, 1), (1, 19)), ((1, 21), (1, 35)),
        ((3, 3), (3, 18)), ((3, 20), (3, 35)),
    ]);
    let spans = |nodes: &[crate::core::S]| {
        nodes.iter().filter(|s| matches!(s.k, St::Assign { .. }) && !return_sites::is_double(s)).filter_map(|s| {
            let span = return_sites::lookup(s)?;
            assert_eq!(s.file, file);
            Some((span.start, span.end))
        }).collect::<BTreeSet<_>>()
    };
    let cloned = return_sites::scoped(|| {
        let plain = crate::compile_source(source, file).unwrap();
        assert!(spans(&walk(&plain.prog)).is_empty());
        let traced = crate::compile_with_authored_ifs(source, file, crate::syntax::LEXICON_JSON, false, Some(6)).unwrap();
        assert_eq!(llvm::emit(&plain.prog, &plain.types, file).unwrap(),
                   llvm::emit(&traced.prog, &traced.types, file).unwrap());
        let assignments = walk(&traced.prog).into_iter()
            .filter(|s| matches!(s.k, St::Assign { .. })).collect::<Vec<_>>();
        assert_eq!(assignments.iter().filter(|s| return_sites::lookup(s).is_some() && !return_sites::is_double(s)).count(), 4);
        assert!(assignments.iter().any(|s| s.line == 4 && return_sites::is_double(s)));
        assert!(assignments.iter().any(|s| s.line == 7 && return_sites::lookup(s).is_none()));
        assert_eq!(spans(&assignments), expected);
        let cloned = clone_body(&assignments, "old", "new");
        assert!(assignments.iter().zip(&cloned).all(|(a, b)| !std::rc::Rc::ptr_eq(a, b)));
        assert_eq!(spans(&cloned), expected);
        cloned
    });
    assert!(spans(&cloned).is_empty());
}

#[cfg(all(test, target_os = "linux"))]
#[test]
fn native_statement_preview_distinguishes_set_and_double_entry() {
    use crate::syntax::split_sentences;
    if !Command::new("clang").arg("--version").output().is_ok_and(|p| p.status.success()) { return; }
    let dir = llvm::temp_dir("set-unit");
    let source = r#"set heading to "α". set count to 1.
to find score of a number
  set result to 2. set result to 3 if the number is 4.
  double result.
  give back result.
that's all.
test "One": expect score of count to be 4.
test "Four": expect score of 4 to be 6.
"#;
    let main = dir.join("set-preview.eng");
    let file = main.to_str().unwrap();
    std::fs::write(&main, source).unwrap();
    let (_, cases) = super::split_tests(split_sentences(source, file).unwrap()).unwrap();
    let point = |line, start, end, arm| ("set-preview.eng".into(), (line, start), (line, end), arm);
    for (cases, extended, guarded) in [
        (&cases[..1], false, false),
        (&cases[..1], true, false),
        (&cases[..], true, true),
    ] {
        let mut capture = None;
        assert!(crate::core::return_sites::scoped(|| {
            run_statement_preview(source, file, cases, &vec![], None, None, Some(&mut capture), if extended { llvm::CoveragePreview::Statement } else { llvm::CoveragePreview::Return })
        }).unwrap());
        let mut expected = BTreeMap::from([(point(5, 3, 19, llvm::TraceArm::Return), true)]);
        if extended {
            let assign = llvm::TraceArm::Assign;
            expected.extend([
                (point(1, 1, 19, assign), true),
                (point(1, 21, 35, assign), true),
                (point(3, 3, 18, assign), true),
                (point(3, 20, 35, assign), guarded),
                (point(4, 3, 16, llvm::TraceArm::Double), true),
            ]);
        }
        assert_eq!(capture, Some(expected));
    }
    std::fs::remove_dir_all(dir).unwrap();
}

#[cfg(all(test, target_os = "linux"))]
#[test]
fn native_statement_preview_keeps_collection_remove_separate_from_file_delete() {
    use crate::core::{clone_body, return_sites, walk, St};
    use crate::syntax::split_sentences;
    use std::collections::BTreeSet;
    if !Command::new("clang").arg("--version").output().is_ok_and(|p| p.status.success()) { return; }
    let dir = llvm::temp_dir("remove-unit");
    let source = r#"set guests to "α" and "Bob" and "Dana".
remove "α" from guests. remove item 1 from guests if 1 is 2.
set totals to an empty table.
set totals of "x" to 3.
remove totals of "x".
remove file "missing" if 1 is 2.
test "List": expect item 1 of guests to be "Bob".
"#;
    let main = dir.join("remove-preview.eng");
    let file = main.to_str().unwrap();
    std::fs::write(&main, source).unwrap();
    let (_, cases) = super::split_tests(split_sentences(source, file).unwrap()).unwrap();
    return_sites::scoped(|| {
        let (program, _) = compile_probe(source, &cases[0], file, true, None).unwrap();
        let nodes = walk(&program.prog);
        let delete = nodes.iter().find(|s| matches!(s.k, St::DeleteFile(_))).unwrap();
        let span = return_sites::lookup(delete).unwrap();
        assert_eq!((span.start, span.end), ((6, 1), (6, 22)));
        let removes = nodes.into_iter().filter(|s| {
            matches!(s.k, St::RemoveValue { .. } | St::RemoveAt { .. } | St::RemoveKey { .. })
        }).collect::<Vec<_>>();
        assert_eq!(removes.len(), 3);
        for nodes in [&removes, &clone_body(&removes, "old", "new")] {
            let spans = nodes.iter().map(|s| {
                let span = return_sites::lookup(s).unwrap();
                assert_eq!(s.file, file);
                (span.start, span.end)
            }).collect::<BTreeSet<_>>();
            assert_eq!(spans, BTreeSet::from([((2, 1), (2, 23)), ((2, 25), (2, 50)), ((5, 1), (5, 21))]));
        }
    });
    let mut capture = None;
    assert!(return_sites::scoped(|| {
        run_statement_preview(source, file, &cases, &vec![], None, None, Some(&mut capture), llvm::CoveragePreview::Statement)
    }).unwrap());
    let points = capture.unwrap();
    assert_eq!(points.get(&("remove-preview.eng".into(), (6, 1), (6, 22), llvm::TraceArm::DeleteFile)), Some(&false));
    let removed = points.into_iter().filter_map(|((path, start, end, arm), hit)| {
        (arm == llvm::TraceArm::Remove).then(|| {
            assert_eq!(path, "remove-preview.eng");
            ((start, end), hit)
        })
    }).collect::<BTreeMap<_, _>>();
    assert_eq!(removed, BTreeMap::from([
        (((2, 1), (2, 23)), true), (((2, 25), (2, 50)), false), (((5, 1), (5, 21)), true),
    ]));
    std::fs::remove_dir_all(dir).unwrap();
}

#[cfg(all(test, target_os = "linux"))]
#[test]
fn native_source_preview_co_reports_if_arms_and_selected_statements() {
    use crate::syntax::split_sentences;
    if !Command::new("clang").arg("--version").output().is_ok_and(|p| p.status.success()) { return; }
    let dir = llvm::temp_dir("source-unit");
    let source = r#"to find score of a number
  set xs to "α" and "β".
  say "setup".
  remove item 1 from xs if the number is greater than 5.
  give back the number.
that's all.
test "High": expect score of 7 to be 7.
"#;
    let main = dir.join("source-preview.eng");
    let file = main.to_str().unwrap();
    std::fs::write(&main, source).unwrap();
    let (_, cases) = super::split_tests(split_sentences(source, file).unwrap()).unwrap();
    let point = |line, start, end, arm| ("source-preview.eng".into(), (line, start), (line, end), arm);
    let mut capture = None;
    assert!(crate::core::return_sites::scoped(|| {
        run_statement_preview(source, file, &cases, &vec![], None, None, Some(&mut capture), llvm::CoveragePreview::Source)
    }).unwrap());
    use llvm::TraceArm::*;
    assert_eq!(capture, Some(BTreeMap::from([
        (point(2, 3, 24, Assign), true),
        (point(3, 3, 14, Print), true),
        (point(4, 3, 24, Remove), true),
        (point(4, 25, 56, Else), false),
        (point(4, 25, 56, Then), true),
        (point(5, 3, 23, Return), true),
    ])));
    std::fs::remove_dir_all(dir).unwrap();
}

#[cfg(all(test, target_os = "linux"))]
#[test]
fn native_fail_hits_when_caught_but_uncaught_report_stays_incomplete() {
    use crate::core::{clone_body, return_sites, walk, St};
    use crate::syntax::split_sentences;
    use std::collections::BTreeSet;
    if !Command::new("clang").arg("--version").output().is_ok_and(|p| p.status.success()) { return; }
    let dir = llvm::temp_dir("fail-preview");
    let source = r#"to find score of a number
  try the following.
    if the number is 7, fail with "α" as "caught". if the number is 8, fail with "β".
  if something goes wrong
    give back 4.
  that's all.
  give back 0.
that's all.
test "Caught": expect score of 7 to be 4.
"#;
    let main = dir.join("caught.eng");
    let file = main.to_str().unwrap();
    std::fs::write(&main, source).unwrap();
    let (_, cases) = super::split_tests(split_sentences(source, file).unwrap()).unwrap();
    return_sites::scoped(|| {
        let (program, _) = compile_probe(source, &cases[0], file, true, None).unwrap();
        let fails = walk(&program.prog).into_iter().filter(|s| {
            matches!(s.k, St::Fail(..)) && return_sites::lookup(s).is_some()
        }).collect::<Vec<_>>();
        assert_eq!(fails.len(), 2);
        for nodes in [&fails, &clone_body(&fails, "old", "new")] {
            let spans = nodes.iter().map(|s| {
                assert_eq!(s.file, file);
                let span = return_sites::lookup(s).unwrap();
                (span.start, span.end)
            }).collect::<BTreeSet<_>>();
            assert_eq!(spans, BTreeSet::from([((3, 25), (3, 50)), ((3, 72), (3, 85))]));
        }

        let mut capture = None;
        assert!(run_statement_preview(source, file, &cases, &vec![], None, None, Some(&mut capture),
            llvm::CoveragePreview::Statement).unwrap());
        let hits = capture.unwrap().into_iter().filter_map(|((path, start, end, arm), hit)| {
            (arm == llvm::TraceArm::Fail).then(|| {
                assert_eq!(path, "caught.eng");
                ((start, end), hit)
            })
        }).collect::<BTreeMap<_, _>>();
        assert_eq!(hits, BTreeMap::from([(((3, 25), (3, 50)), true), (((3, 72), (3, 85)), false)]));

        let fail = "fail with \"uncaught\".\n";
        let uncaught = format!("{fail}test \"Worker won’t finish\": expect 1 to be 1.\n");
        std::fs::write(&main, &uncaught).unwrap();
        let (_, cases) = super::split_tests(split_sentences(&uncaught, file).unwrap()).unwrap();
        let mut capture = None;
        assert!(!run_statement_preview(&uncaught, file, &cases, &vec![], None, None, Some(&mut capture),
            llvm::CoveragePreview::Statement).unwrap());
        assert!(capture.is_none());

        // The uncaught worker really emitted its entry marker. The report above
        // withholds *all* partial points because the worker exited unsuccessfully.
        let program = crate::compile_with_authored_ifs(fail, file, crate::syntax::LEXICON_JSON, false, Some(1)).unwrap();
        let binary = dir.join("uncaught");
        let points = llvm::build_statement_coverage(&program.prog, &program.types, file, &binary,
            "failprobe", llvm::CoveragePreview::Statement).unwrap();
        assert_eq!(points, [(file.to_owned(), (1, 1), (1, 21), llvm::TraceArm::Fail)]);
        let output = Command::new(binary).output().unwrap();
        assert!(!output.status.success());
        assert_eq!(String::from_utf8(output.stderr).unwrap().lines().next(), Some("failprobecoverage0"));
    });
    std::fs::remove_dir_all(dir).unwrap();
}

#[cfg(all(test, target_os = "linux"))]
#[test]
fn native_repeat_preview_records_header_entry_including_zero_trips() {
    use crate::core::{clone_body, return_sites, walk, St};
    use crate::syntax::split_sentences;
    use std::collections::BTreeSet;
    if !Command::new("clang").arg("--version").output().is_ok_and(|p| p.status.success()) { return; }
    let dir = llvm::temp_dir("repeat-preview");
    let local = dir.join("local.eng");
    let main = dir.join("main.eng");
    let file = main.to_str().unwrap();
    std::fs::write(&local, r#"to find score of a number
  set tally to 0.
  repeat 0 times, set tally to 100. repeat 2 times, add the number to tally.
  say "other" 3 times.
  if the number is 0, repeat 4 times, say "unused".
  give back tally.
that's all.
"#).unwrap();
    let source = r#"use "local.eng".
test "Loop": expect score of 4 to be 8.
test "Optional": expect score of 0 to be 0.
"#;
    std::fs::write(&main, source).unwrap();
    let (_, cases) = super::split_tests(split_sentences(source, file).unwrap()).unwrap();
    return_sites::scoped(|| {
        let probe = "use \"local.eng\".\nsay score of 4.\nrepeat 0 times, say \"tail\".\n";
        let compiled = crate::compile_with_authored_ifs(probe, file, crate::syntax::LEXICON_JSON, false, Some(2)).unwrap();
        let repeats = walk(&compiled.prog).into_iter().filter(|s| matches!(s.k, St::Repeat { .. })).collect::<Vec<_>>();
        assert_eq!(repeats.len(), 5);
        assert!(repeats.iter().any(|s| s.line == 4 && s.file == local.to_str().unwrap() && return_sites::lookup(s).is_none()));
        assert!(repeats.iter().any(|s| s.line == 3 && s.file == file && return_sites::lookup(s).is_none()));
        for nodes in [&repeats, &clone_body(&repeats, "old", "new")] {
            let spans = nodes.iter().filter_map(|s| {
                let span = return_sites::lookup(s)?;
                assert_eq!(s.file, local.to_str().unwrap());
                Some((span.start, span.end))
            }).collect::<BTreeSet<_>>();
            assert_eq!(spans, BTreeSet::from([((3, 3), (3, 17)), ((3, 37), (3, 51)), ((5, 23), (5, 37))]));
        }
        for (cases, mode, optional) in [
            (&cases[..1], llvm::CoveragePreview::Statement, false),
            (&cases[..], llvm::CoveragePreview::Source, true),
        ] {
            let mut capture = None;
            assert!(run_statement_preview(source, file, cases, &vec![], None, None, Some(&mut capture), mode).unwrap());
            let points = capture.unwrap().into_iter().filter_map(|((path, start, end, arm), hit)| {
                (arm == llvm::TraceArm::Repeat).then(|| {
                    assert_eq!(path, "local.eng");
                    ((start, end), hit)
                })
            }).collect::<BTreeMap<_, _>>();
            assert_eq!(points, BTreeMap::from([
                (((3, 3), (3, 17)), true), (((3, 37), (3, 51)), true), (((5, 23), (5, 37)), optional),
            ]));
        }
    });
    std::fs::remove_dir_all(dir).unwrap();
}

#[cfg(all(test, target_os = "linux"))]
#[test]
fn native_for_each_preview_reports_empty_entry_and_no_synthetic_branch() {
    use crate::core::{clone_body, return_sites, walk, AuthoredSpan, St};
    use crate::syntax::split_sentences;
    if !Command::new("clang").arg("--version").output().is_ok_and(|p| p.status.success()) { return; }
    let dir = llvm::temp_dir("for-each-preview");
    let local = dir.join("local.eng");
    let main = dir.join("main.eng");
    let file = main.to_str().unwrap();
    std::fs::write(&local, r#"to find tally of a text
  set count to 0.
  for every item in the text
    if item is "α", set count to count plus 1.
    say item.
  that's all.
  give back count.
that's all.
"#).unwrap();
    let source = r#"use "local.eng".
test "Empty text": expect tally of "" to be 0.
test "Only alpha": expect tally of "αα" to be 2.
"#;
    std::fs::write(&main, source).unwrap();
    let (_, cases) = super::split_tests(split_sentences(source, file).unwrap()).unwrap();
    return_sites::scoped(|| {
        let probe = r#"for every entry in "α", say entry. for every n from 1 to 1, say n.
for every entry in "g", say entry.
"#;
        let ordinary = crate::compile_source(probe, file).unwrap();
        assert!(walk(&ordinary.prog).iter().all(|s| return_sites::lookup(s).is_none()));
        let traced = crate::compile_with_authored_ifs(probe, file, crate::syntax::LEXICON_JSON, false, Some(1)).unwrap();
        assert_eq!(llvm::emit(&ordinary.prog, &ordinary.types, file).unwrap(),
                   llvm::emit(&traced.prog, &traced.types, file).unwrap());
        let nodes = walk(&traced.prog);
        let explicit: Vec<_> = nodes.iter().filter(|s| matches!(s.k, St::ForEach { .. })).cloned().collect();
        assert_eq!(explicit.len(), 2);
        assert!(nodes.iter().any(|s| matches!(s.k, St::ForRange { .. })
            && return_sites::lookup(s) == Some(AuthoredSpan { start: (1, 36), end: (1, 59) })));
        for nodes in [&explicit, &clone_body(&explicit, "old", "new")] {
            assert_eq!(return_sites::lookup(&nodes[0]), Some(AuthoredSpan { start: (1, 1), end: (1, 23) }));
            assert!(return_sites::lookup(&nodes[1]).is_none());
        }

        let point = |line, start, end, arm| ("local.eng".into(), (line, start), (line, end), arm);
        use llvm::TraceArm::*;
        for (cases, mode, entered) in [
            (&cases[..1], llvm::CoveragePreview::Source, false),
            (&cases[1..], llvm::CoveragePreview::Source, true),
            (&cases[..1], llvm::CoveragePreview::Statement, false),
            (&cases[..1], llvm::CoveragePreview::Return, false),
        ] {
            let mut capture = None;
            assert!(run_statement_preview(source, file, cases, &vec![], None, None, Some(&mut capture), mode).unwrap());
            let mut expected = BTreeMap::from([(point(7, 3, 18, Return), true)]);
            if !matches!(mode, llvm::CoveragePreview::Return) {
                expected.extend([
                    (point(2, 3, 17, Assign), true),
                    (point(3, 3, 29, ForEach), true),
                    (point(4, 21, 46, Assign), entered),
                    (point(5, 5, 13, Print), entered),
                ]);
            }
            if matches!(mode, llvm::CoveragePreview::Source) {
                expected.extend([(point(4, 5, 19, Else), false), (point(4, 5, 19, Then), entered)]);
            }
            assert_eq!(capture, Some(expected));
        }
    });
    std::fs::remove_dir_all(dir).unwrap();
}

#[cfg(all(test, target_os = "linux"))]
#[test]
fn native_until_preview_reports_header_without_lowered_or_generated_loops() {
    use crate::core::{clone_body, return_sites, walk, AuthoredSpan, St};
    use crate::syntax::split_sentences;
    if !Command::new("clang").arg("--version").output().is_ok_and(|p| p.status.success()) { return; }
    let dir = llvm::temp_dir("until-preview");
    let local = dir.join("local.eng");
    let main = dir.join("main.eng");
    let file = main.to_str().unwrap();
    std::fs::write(&local, r#"to find tally of a number
  set count to the number.
  do the following until count is at least 2
    set count to count plus 1.
  that's all.
  give back count.
that's all.
"#).unwrap();
    let source = r#"use "local.eng".
test "Already done": expect tally of 2 to be 2.
test "Must iterate": expect tally of 0 to be 2.
"#;
    std::fs::write(&main, source).unwrap();
    let (_, cases) = super::split_tests(split_sentences(source, file).unwrap()).unwrap();
    return_sites::scoped(|| {
        let probe = r#"set count to 0.
say "α". do the following until count is 0, say "not visited".
do the following while count is greater than 0, say "also not visited".
keep doubling count until count is 0.
do the following until count is 0, say "generated".
"#;
        let ordinary = crate::compile_source(probe, file).unwrap();
        assert!(walk(&ordinary.prog).iter().all(|s| return_sites::lookup(s).is_none()));
        let traced = crate::compile_with_authored_ifs(probe, file, crate::syntax::LEXICON_JSON, false, Some(4)).unwrap();
        assert_eq!(llvm::emit(&ordinary.prog, &ordinary.types, file).unwrap(),
                   llvm::emit(&traced.prog, &traced.types, file).unwrap());
        let loops = walk(&traced.prog).into_iter().filter(|s| matches!(s.k, St::While { .. })).collect::<Vec<_>>();
        assert_eq!(loops.len(), 4);
        for nodes in [&loops, &clone_body(&loops, "old", "new")] {
            assert_eq!(return_sites::lookup(&nodes[0]), Some(AuthoredSpan { start: (2, 10), end: (2, 43) }));
            assert!(nodes[1..].iter().all(|s| return_sites::lookup(s).is_none()));
        }

        for (cases, mode, entered) in [
            (&cases[..1], llvm::CoveragePreview::Source, false),
            (&cases[1..], llvm::CoveragePreview::Source, true),
            (&cases[..1], llvm::CoveragePreview::Statement, false),
            (&cases[..1], llvm::CoveragePreview::Return, false),
        ] {
            let mut capture = None;
            assert!(run_statement_preview(source, file, cases, &vec![], None, None, Some(&mut capture), mode).unwrap());
            let points = capture.unwrap();
            let until = ("local.eng".into(), (3, 3), (3, 45), llvm::TraceArm::Until);
            let body = ("local.eng".into(), (4, 5), (4, 30), llvm::TraceArm::Assign);
            if matches!(mode, llvm::CoveragePreview::Return) {
                assert!(points.keys().all(|(_, _, _, arm)| *arm == llvm::TraceArm::Return));
            } else {
                assert_eq!(points.get(&until), Some(&true));
                assert_eq!(points.get(&body), Some(&entered));
                assert_eq!(points.len(), 4); // two assignments, one UNTIL, one return; no synthetic IF arms
            }
        }
    });
    std::fs::remove_dir_all(dir).unwrap();
}

#[cfg(all(test, target_os = "linux"))]
#[test]
fn native_direct_while_preview_distinguishes_until_and_lowered_while() {
    use crate::core::{clone_body, return_sites, walk, St};
    use crate::core::return_sites::LoopRole;
    use crate::syntax::split_sentences;
    use std::collections::BTreeSet;
    if !Command::new("clang").arg("--version").output().is_ok_and(|p| p.status.success()) { return; }
    let dir = llvm::temp_dir("while-preview");
    let local = dir.join("local.eng");
    let main = dir.join("main.eng");
    let file = main.to_str().unwrap();
    std::fs::write(&local, r#"to find score of a number
  set tally to 0.
  say "α". while tally is less than the number, set tally to tally plus 1.
  as long as tally is less than 0
    say "not reached".
  that's all.
  do the following while tally is less than 0, say "lowered".
  keep doubling tally until tally is at least 0.
  do the following until tally is at least 0, say "until".
  give back tally.
that's all.
"#).unwrap();
    let source = r#"use "local.eng".
test "Zero": expect score of 0 to be 0.
test "More": expect score of 2 to be 2.
"#;
    std::fs::write(&main, source).unwrap();
    let (_, cases) = super::split_tests(split_sentences(source, file).unwrap()).unwrap();
    return_sites::scoped(|| {
        let probe = "use \"local.eng\".\nsay score of 0.\nwhile 1 is 2, say \"generated\".\n";
        let ordinary = crate::compile_source(probe, file).unwrap();
        assert!(walk(&ordinary.prog).iter().all(|s| return_sites::lookup(s).is_none()));
        let traced = crate::compile_with_authored_ifs(probe, file, crate::syntax::LEXICON_JSON, false, Some(2)).unwrap();
        assert_eq!(llvm::emit(&ordinary.prog, &ordinary.types, file).unwrap(),
                   llvm::emit(&traced.prog, &traced.types, file).unwrap());
        let loops = walk(&traced.prog).into_iter().filter(|s| matches!(s.k, St::While { .. })).collect::<Vec<_>>();
        assert_eq!(loops.len(), 6);
        for nodes in [&loops, &clone_body(&loops, "old", "new")] {
            let origins = nodes.iter().filter_map(|s| {
                let role = return_sites::loop_role(s)?;
                let span = return_sites::lookup(s).unwrap();
                assert_eq!(s.file, local.to_str().unwrap());
                Some((span.start, span.end, match role {
                    LoopRole::While => "while",
                    LoopRole::Until => "until",
                }))
            }).collect::<BTreeSet<_>>();
            assert_eq!(origins, BTreeSet::from([
                ((3, 12), (3, 47), "while"), ((4, 3), (4, 34), "while"), ((9, 3), (9, 45), "until"),
            ]));
            assert_eq!(nodes.iter().filter(|s| return_sites::lookup(s).is_none()).count(), 3);
        }

        let point = |line, start, end, arm| ("local.eng".into(), (line, start), (line, end), arm);
        use llvm::TraceArm::*;
        for (cases, mode, entered) in [
            (&cases[..1], llvm::CoveragePreview::Source, false),
            (&cases[1..], llvm::CoveragePreview::Source, true),
            (&cases[..1], llvm::CoveragePreview::Statement, false),
            (&cases[..1], llvm::CoveragePreview::Return, false),
        ] {
            let mut capture = None;
            assert!(run_statement_preview(source, file, cases, &vec![], None, None, Some(&mut capture), mode).unwrap());
            let mut expected = BTreeMap::from([(point(10, 3, 18, Return), true)]);
            if !matches!(mode, llvm::CoveragePreview::Return) {
                expected.extend([
                    (point(2, 3, 17, Assign), true), (point(3, 3, 10, Print), true),
                    (point(3, 12, 47, While), true), (point(3, 49, 74, Assign), entered),
                    (point(4, 3, 34, While), true), (point(5, 5, 22, Print), false),
                    (point(9, 3, 45, Until), true),
                    (point(9, 47, 58, Print), false),
                ]);
            }
            assert_eq!(capture, Some(expected));
        }
    });
    std::fs::remove_dir_all(dir).unwrap();
}

#[cfg(all(test, target_os = "linux"))]
#[test]
fn native_file_write_preview_counts_only_explicit_overwrites() {
    use crate::core::{clone_body, return_sites, walk, St};
    use crate::syntax::split_sentences;
    use std::collections::BTreeSet;
    if !Command::new("clang").arg("--version").output().is_ok_and(|p| p.status.success()) { return; }
    let dir = llvm::temp_dir("write-file-preview");
    let local = dir.join("local.eng");
    let main = dir.join("main.eng");
    let file = main.to_str().unwrap();
    std::fs::write(&local, r#"to find stored of a number
  say "α" to file "out.txt". say "β" to file "out.txt" if the number is 2.
  add "!" to file "out.txt".
  read the file "out.txt" into content.
  give back content.
that's all.
"#).unwrap();
    let source = r#"use "local.eng".
test "First": expect stored of 1 to be "α\n!\n".
test "Second": expect stored of 2 to be "β\n!\n".
"#;
    std::fs::write(&main, source).unwrap();
    let (_, cases) = super::split_tests(split_sentences(source, file).unwrap()).unwrap();
    return_sites::scoped(|| {
        let probe = "use \"local.eng\".\nsay stored of 1.\nsay \"generated\" to file \"generated.txt\".\n";
        let ordinary = crate::compile_source(probe, file).unwrap();
        let traced = crate::compile_with_authored_ifs(probe, file, crate::syntax::LEXICON_JSON, false, Some(2)).unwrap();
        assert_eq!(llvm::emit(&ordinary.prog, &ordinary.types, file).unwrap(),
                   llvm::emit(&traced.prog, &traced.types, file).unwrap());
        let writes = walk(&traced.prog).into_iter().filter(|s| matches!(s.k, St::WriteFile { .. })).collect::<Vec<_>>();
        assert!(writes.iter().any(|s| s.line == 3 && s.file == file && return_sites::lookup(s).is_none()));
        assert!(writes.iter().any(|s| matches!(s.k, St::WriteFile { append: true, .. }) && return_sites::lookup(s).is_some()));
        for nodes in [&writes, &clone_body(&writes, "old", "new")] {
            let spans = nodes.iter().filter_map(|s| {
                let span = return_sites::lookup(s)?;
                assert_eq!(s.file, local.to_str().unwrap());
                Some((span.start, span.end))
            }).collect::<BTreeSet<_>>();
            assert_eq!(spans, BTreeSet::from([((2, 3), (2, 28)), ((2, 30), (2, 55)), ((3, 3), (3, 28))]));
        }

        for (cases, mode, second) in [
            (&cases[..1], llvm::CoveragePreview::Statement, false),
            (&cases[..], llvm::CoveragePreview::Source, true),
            (&cases[..1], llvm::CoveragePreview::Return, false),
        ] {
            let mut capture = None;
            assert!(run_statement_preview(source, file, cases, &vec![], None, None, Some(&mut capture), mode).unwrap());
            let writes = capture.unwrap().into_iter().filter_map(|((path, start, end, arm), hit)| {
                (arm == llvm::TraceArm::WriteFile).then(|| {
                    assert_eq!(path, "local.eng");
                    ((start, end), hit)
                })
            }).collect::<BTreeMap<_, _>>();
            if matches!(mode, llvm::CoveragePreview::Return) {
                assert!(writes.is_empty());
            } else {
                assert_eq!(writes, BTreeMap::from([(((2, 3), (2, 28)), true), (((2, 30), (2, 55)), second)]));
            }
        }
    });
    std::fs::remove_dir_all(dir).unwrap();
}

#[cfg(all(test, target_os = "linux"))]
#[test]
fn native_read_file_preview_marks_direct_read_and_discard_incomplete_workers() {
    use crate::core::{clone_body, return_sites, walk, St};
    use crate::syntax::split_sentences;
    use std::collections::BTreeSet;
    if !Command::new("clang").arg("--version").output().is_ok_and(|p| p.status.success()) { return; }
    let dir = llvm::temp_dir("read-file-preview");
    let local = dir.join("local.eng");
    let main = dir.join("main.eng");
    let file = main.to_str().unwrap();
    std::fs::write(&local, r#"to find stored of a number
  say "α" to file "out.txt". read the file "out.txt" into content.
  if the number is 2
    try the following
      read the file "missing.txt" into unused.
    if something goes wrong
      set content to "caught".
    that's all.
  that's all.
  give back content.
that's all.
"#).unwrap();
    let source = r#"use "local.eng".
test "Read": expect stored of 1 to be "α\n".
test "Caught": expect stored of 2 to be "caught".
"#;
    std::fs::write(&main, source).unwrap();
    let (_, cases) = super::split_tests(split_sentences(source, file).unwrap()).unwrap();
    return_sites::scoped(|| {
        // These assignments are compared at compile time, not executed.
        let probe = r#"use "local.eng".
say stored of 1.
set indirect to the file "out.txt".
read "plain" into input.
fetch "http://127.0.0.1:9/" into page.
read the file "generated.txt" into tail.
"#;
        let ordinary = crate::compile_source(probe, file).unwrap();
        let traced = crate::compile_with_authored_ifs(probe, file, crate::syntax::LEXICON_JSON, false, Some(5)).unwrap();
        assert_eq!(llvm::emit(&ordinary.prog, &ordinary.types, file).unwrap(),
                   llvm::emit(&traced.prog, &traced.types, file).unwrap());
        let nodes = walk(&traced.prog);
        for line in 3..=6 {
            assert!(nodes.iter().any(|s| s.file == file && s.line == line && matches!(s.k, St::Assign { .. })
                && !return_sites::is_read_file(s)));
        }
        let reads: Vec<_> = nodes.into_iter().filter(return_sites::is_read_file).collect();
        for nodes in [&reads, &clone_body(&reads, "old", "new")] {
            let spans = nodes.iter().map(|s| {
                assert!(return_sites::is_read_file(s));
                assert_eq!(s.file, local.to_str().unwrap());
                let span = return_sites::lookup(s).unwrap();
                (span.start, span.end)
            }).collect::<BTreeSet<_>>();
            assert_eq!(spans, BTreeSet::from([((2, 30), (2, 66)), ((5, 7), (5, 46))]));
        }

        for (cases, mode, caught) in [
            (&cases[..1], llvm::CoveragePreview::Statement, false),
            (&cases[..], llvm::CoveragePreview::Source, true),
            (&cases[..1], llvm::CoveragePreview::Return, false),
        ] {
            let mut capture = None;
            assert!(run_statement_preview(source, file, cases, &vec![], None, None, Some(&mut capture), mode).unwrap());
            let reads = capture.unwrap().into_iter().filter_map(|((path, start, end, arm), hit)| {
                (arm == llvm::TraceArm::ReadFile).then(|| {
                    assert_eq!(path, "local.eng");
                    ((start, end), hit)
                })
            }).collect::<BTreeMap<_, _>>();
            if matches!(mode, llvm::CoveragePreview::Return) {
                assert!(reads.is_empty());
            } else {
                assert_eq!(reads, BTreeMap::from([(((2, 30), (2, 66)), true), (((5, 7), (5, 46)), caught)]));
            }
        }

        let uncaught = "read the file \"absent.txt\" into unused.\ntest \"Unreached\": expect 1 to be 1.\n";
        std::fs::write(&main, uncaught).unwrap();
        let (_, cases) = super::split_tests(split_sentences(uncaught, file).unwrap()).unwrap();
        let mut capture = None;
        assert!(!run_statement_preview(uncaught, file, &cases, &vec![], None, None, Some(&mut capture),
            llvm::CoveragePreview::Statement).unwrap());
        assert!(capture.is_none());
    });
    std::fs::remove_dir_all(dir).unwrap();
}

#[cfg(all(test, target_os = "linux"))]
#[test]
fn native_add_preview_admits_only_explicit_add_with_finalized_list_kind() {
    use crate::core::{clone_body, return_sites, walk, St};
    use crate::syntax::split_sentences;
    use std::collections::BTreeSet;
    if !Command::new("clang").arg("--version").output().is_ok_and(|p| p.status.success()) { return; }
    let dir = llvm::temp_dir("list-add-preview");
    let local = dir.join("local.eng");
    let main = dir.join("main.eng");
    let file = main.to_str().unwrap();
    std::fs::write(&local, r#"to find score of a number
  set guests to "α" and "β".
  set total to 0. set note to "x".
  add "γ" to guests. add 1 to total. add "y" to note.
  add "file only" to file "out.txt".
  add "δ" to guests if the number is 2.
  give back the number of items in guests plus total.
that's all.
"#).unwrap();
    let source = r#"use "local.eng".
test "Small": expect score of 1 to be 4.
test "Large": expect score of 2 to be 5.
"#;
    std::fs::write(&main, source).unwrap();
    let (_, cases) = super::split_tests(split_sentences(source, file).unwrap()).unwrap();
    return_sites::scoped(|| {
        let probe = r#"use "local.eng".
say score of 1.
set generated to "x" and "y".
add "tail" to generated.
"#;
        let ordinary = crate::compile_source(probe, file).unwrap();
        let traced = crate::compile_with_authored_ifs(probe, file, crate::syntax::LEXICON_JSON, false, Some(2)).unwrap();
        assert_eq!(llvm::emit(&ordinary.prog, &ordinary.types, file).unwrap(),
                   llvm::emit(&traced.prog, &traced.types, file).unwrap());
        assert!(walk(&ordinary.prog).iter().all(|s| !return_sites::is_authored_list_add(s)));
        let nodes = walk(&traced.prog);
        assert!(nodes.iter().any(|s| matches!(s.k, St::WriteFile { append: true, .. })
            && return_sites::lookup(s).is_some() && !return_sites::is_authored_list_add(s)));
        assert!(nodes.iter().any(|s| s.line == 4 && s.file == file
            && matches!(&s.k, St::AddTo { kind, .. } if kind.borrow().as_str() == "list")
            && !return_sites::is_authored_list_add(s)));
        for excluded in ["num", "text"] {
            assert!(nodes.iter().any(|s| matches!(&s.k, St::AddTo { kind, .. } if kind.borrow().as_str() == excluded)
                && !return_sites::is_authored_list_add(s)));
        }
        let adds: Vec<_> = nodes.into_iter().filter(|s| matches!(s.k, St::AddTo { .. })).collect();
        for nodes in [&adds, &clone_body(&adds, "old", "new")] {
            let spans = nodes.iter().filter(|s| return_sites::is_authored_list_add(s)).map(|s| {
                assert_eq!(s.file, local.to_str().unwrap());
                let span = return_sites::lookup(s).unwrap();
                (span.start, span.end)
            }).collect::<BTreeSet<_>>();
            assert_eq!(spans, BTreeSet::from([((4, 3), (4, 20)), ((6, 3), (6, 20))]));
        }
        for (cases, mode, second) in [
            (&cases[..1], llvm::CoveragePreview::Statement, false),
            (&cases[..], llvm::CoveragePreview::Source, true),
            (&cases[..1], llvm::CoveragePreview::Return, false),
        ] {
            let mut capture = None;
            assert!(run_statement_preview(source, file, cases, &vec![], None, None, Some(&mut capture), mode).unwrap());
            let points = capture.unwrap().into_iter().filter_map(|((path, start, end, arm), hit)| {
                (arm == llvm::TraceArm::Add).then(|| {
                    assert_eq!(path, "local.eng");
                    ((start, end), hit)
                })
            }).collect::<BTreeMap<_, _>>();
            if matches!(mode, llvm::CoveragePreview::Return) {
                assert!(points.is_empty());
            } else {
                assert_eq!(points, BTreeMap::from([(((4, 3), (4, 20)), true), (((6, 3), (6, 20)), second)]));
            }
        }
    });
    std::fs::remove_dir_all(dir).unwrap();
}

#[cfg(all(test, target_os = "linux"))]
#[test]
fn native_double_preview_reports_only_the_authored_scalar_double() {
    use crate::core::{clone_body, return_sites, walk, St};
    use crate::syntax::split_sentences;
    use std::collections::BTreeSet;
    if !Command::new("clang").arg("--version").output().is_ok_and(|p| p.status.success()) { return; }
    let dir = llvm::temp_dir("double-preview");
    let local = dir.join("local.eng");
    let main = dir.join("main.eng");
    let file = main.to_str().unwrap();
    std::fs::write(&local, r#"to find score of a number
  set total to the number.
  set extra to 8.
  say "α". double total. halve extra. set extra to extra times 2.
  double total if the number is 2.
  give back total plus extra.
that's all.
"#).unwrap();
    let source = r#"use "local.eng".
test "Small": expect score of 1 to be 10.
test "Large": expect score of 2 to be 16.
"#;
    std::fs::write(&main, source).unwrap();
    let (_, cases) = super::split_tests(split_sentences(source, file).unwrap()).unwrap();
    return_sites::scoped(|| {
        let probe = r#"use "local.eng".
say score of 1.
a counter has a tally (number).
set box to a new counter with tally 2.
double the tally of box.
set generated to 1.
double generated.
"#;
        let ordinary = crate::compile_source(probe, file).unwrap();
        let traced = crate::compile_with_authored_ifs(probe, file, crate::syntax::LEXICON_JSON, false, Some(5)).unwrap();
        assert_eq!(llvm::emit(&ordinary.prog, &ordinary.types, file).unwrap(),
                   llvm::emit(&traced.prog, &traced.types, file).unwrap());
        let all = walk(&traced.prog);
        for line in [5, 7] {
            assert!(all.iter().any(|s| s.line == line && s.file == file && matches!(s.k, St::Assign { .. })
                && !return_sites::is_double(s)));
        }
        let assigns = all.into_iter().filter(|s| matches!(s.k, St::Assign { .. })).collect::<Vec<_>>();
        for nodes in [&assigns, &clone_body(&assigns, "old", "new")] {
            let spans = nodes.iter().filter(|s| return_sites::is_double(s)).map(|s| {
                assert_eq!(s.file, local.to_str().unwrap());
                let span = return_sites::lookup(s).unwrap();
                (span.start, span.end)
            }).collect::<BTreeSet<_>>();
            assert_eq!(spans, BTreeSet::from([((4, 12), (4, 24)), ((5, 3), (5, 15))]));
        }
        for (cases, mode, second) in [
            (&cases[..1], llvm::CoveragePreview::Statement, false),
            (&cases[..], llvm::CoveragePreview::Source, true),
            (&cases[..1], llvm::CoveragePreview::Return, false),
        ] {
            let mut capture = None;
            assert!(run_statement_preview(source, file, cases, &vec![], None, None, Some(&mut capture), mode).unwrap());
            let rows = capture.unwrap().into_iter().filter_map(|((path, start, end, arm), hit)| {
                (arm == llvm::TraceArm::Double).then(|| {
                    assert_eq!(path, "local.eng");
                    ((start, end), hit)
                })
            }).collect::<BTreeMap<_, _>>();
            if matches!(mode, llvm::CoveragePreview::Return) {
                assert!(rows.is_empty());
            } else {
                assert_eq!(rows, BTreeMap::from([(((4, 12), (4, 24)), true), (((5, 3), (5, 15)), second)]));
            }
        }
    });
    std::fs::remove_dir_all(dir).unwrap();
}

#[cfg(all(test, target_os = "linux"))]
#[test]
fn native_preview_reports_explicit_break_and_continue_not_loop_edges() {
    use crate::core::{clone_body, return_sites, walk, St};
    use crate::syntax::split_sentences;
    use std::collections::BTreeSet;
    if !Command::new("clang").arg("--version").output().is_ok_and(|p| p.status.success()) { return; }
    let dir = llvm::temp_dir("loop-control-preview");
    let local = dir.join("local.eng");
    let main = dir.join("main.eng");
    let file = main.to_str().unwrap();
    std::fs::write(&local, r#"to find score of a number
  set total to 0.
  for every n from 1 to 4
    if n is 2 and the number is 1, skip this one. if n is 4 and the number is 1, stop the loop.
    add n to total.
  that's all.
  give back total.
that's all.
"#).unwrap();
    let source = r#"use "local.eng".
test "All": expect score of 0 to be 10.
test "Skip and stop": expect score of 1 to be 4.
"#;
    std::fs::write(&main, source).unwrap();
    let (_, cases) = super::split_tests(split_sentences(source, file).unwrap()).unwrap();
    return_sites::scoped(|| {
        let probe = r#"use "local.eng".
say score of 1.
if 1 is 2, stop the program.
repeat 1 times
  skip this one.
  stop the loop.
that's all.
"#;
        let ordinary = crate::compile_source(probe, file).unwrap();
        let traced = crate::compile_with_authored_ifs(probe, file, crate::syntax::LEXICON_JSON, false, Some(3)).unwrap();
        assert_eq!(llvm::emit(&ordinary.prog, &ordinary.types, file).unwrap(),
                   llvm::emit(&traced.prog, &traced.types, file).unwrap());
        let all = walk(&traced.prog);
        assert!(all.iter().any(|s| matches!(s.k, St::Exit) && return_sites::lookup(s).is_none()));
        let controls = all.into_iter().filter(|s| matches!(s.k, St::Break | St::Continue)).collect::<Vec<_>>();
        assert_eq!(controls.len(), 4);
        assert_eq!(controls.iter().filter(|s| s.file == file && return_sites::lookup(s).is_none()).count(), 2);
        for nodes in [&controls, &clone_body(&controls, "old", "new")] {
            let spans = nodes.iter().filter_map(|s| {
                let span = return_sites::lookup(s)?;
                assert_eq!(s.file, local.to_str().unwrap());
                let kind = if matches!(s.k, St::Break) { "break" } else { "continue" };
                Some((span.start, span.end, kind))
            }).collect::<BTreeSet<_>>();
            assert_eq!(spans, BTreeSet::from([((4, 36), (4, 49), "continue"), ((4, 82), (4, 95), "break")]));
        }
        let point = |line, start, end, arm| ("local.eng".into(), (line, start), (line, end), arm);
        use llvm::TraceArm::*;
        for (cases, mode, visits) in [
            (&cases[..1], llvm::CoveragePreview::Source, false),
            (&cases[..], llvm::CoveragePreview::Source, true),
            (&cases[..], llvm::CoveragePreview::Statement, true),
            (&cases[..], llvm::CoveragePreview::Return, true),
        ] {
            let mut capture = None;
            assert!(run_statement_preview(source, file, cases, &vec![], None, None, Some(&mut capture), mode).unwrap());
            let mut expected = BTreeMap::from([(point(7, 3, 18, Return), true)]);
            if !matches!(mode, llvm::CoveragePreview::Return) {
                expected.extend([
                    (point(2, 3, 17, Assign), true),
                    (point(3, 3, 26, ForRange), true),
                    (point(4, 36, 49, Continue), visits),
                    (point(4, 82, 95, Break), visits),
                    (point(5, 5, 19, AddNumber), true),
                ]);
            }
            if matches!(mode, llvm::CoveragePreview::Source) {
                expected.extend([
                    (point(4, 5, 34, Else), true), (point(4, 5, 34, Then), visits),
                    (point(4, 51, 80, Else), true), (point(4, 51, 80, Then), visits),
                ]);
            }
            assert_eq!(capture, Some(expected));
        }
    });
    std::fs::remove_dir_all(dir).unwrap();
}

#[cfg(all(test, target_os = "linux"))]
#[test]
fn native_numeric_range_preview_counts_empty_single_and_descending_headers() {
    use crate::core::{clone_body, return_sites, walk, St};
    use crate::syntax::split_sentences;
    use std::collections::BTreeSet;
    if !Command::new("clang").arg("--version").output().is_ok_and(|p| p.status.success()) { return; }
    let dir = llvm::temp_dir("for-range-preview");
    let local = dir.join("local.eng");
    let main = dir.join("main.eng");
    let file = main.to_str().unwrap();
    std::fs::write(&local, r#"to find score of a number
  set tally to 0.
  say "α". for every item from 1 to the number, add item to tally.
  for every n from the number down to 1
    set tally to tally plus n.
  that's all.
  set filtered to n for every n in (1 and 2) where n is more than 0.
  if the number is 2, for every m from 1 to 2, say m.
  give back tally plus the number of items in filtered.
that's all.
"#).unwrap();
    let source = r#"use "local.eng".
test "Empty": expect score of 0 to be 2.
test "One bound": expect score of 1 to be 4.
test "Nonempty": expect score of 2 to be 8.
"#;
    std::fs::write(&main, source).unwrap();
    let (_, cases) = super::split_tests(split_sentences(source, file).unwrap()).unwrap();
    return_sites::scoped(|| {
        let probe = "use \"local.eng\".\nsay score of 0.\nfor every n from 2 to 1, say n.\n";
        let ordinary = crate::compile_source(probe, file).unwrap();
        let traced = crate::compile_with_authored_ifs(probe, file, crate::syntax::LEXICON_JSON, false, Some(2)).unwrap();
        assert_eq!(llvm::emit(&ordinary.prog, &ordinary.types, file).unwrap(),
                   llvm::emit(&traced.prog, &traced.types, file).unwrap());
        let ranges = walk(&traced.prog).into_iter().filter(|s| matches!(s.k, St::ForRange { .. })).collect::<Vec<_>>();
        assert_eq!(ranges.len(), 4);
        assert!(ranges.iter().any(|s| s.file == file && return_sites::lookup(s).is_none()));
        for nodes in [&ranges, &clone_body(&ranges, "old", "new")] {
            let spans = nodes.iter().filter_map(|s| {
                let span = return_sites::lookup(s)?;
                assert_eq!(s.file, local.to_str().unwrap());
                Some((span.start, span.end))
            }).collect::<BTreeSet<_>>();
            assert_eq!(spans, BTreeSet::from([((3, 12), (3, 47)), ((4, 3), (4, 40)), ((8, 23), (8, 46))]));
        }

        for (cases, mode, body, guarded) in [
            (&cases[..1], llvm::CoveragePreview::Source, false, false),
            (&cases[1..2], llvm::CoveragePreview::Source, true, false),
            (&cases[2..], llvm::CoveragePreview::Statement, true, true),
            (&cases[..1], llvm::CoveragePreview::Return, false, false),
        ] {
            let mut capture = None;
            assert!(run_statement_preview(source, file, cases, &vec![], None, None, Some(&mut capture), mode).unwrap());
            let points = capture.unwrap();
            let key = |line, start, end, role| ("local.eng".into(), (line, start), (line, end), role);
            if matches!(mode, llvm::CoveragePreview::Return) {
                assert!(points.keys().all(|(_, _, _, role)| *role == llvm::TraceArm::Return));
            } else {
                assert_eq!(points.get(&key(3, 12, 47, llvm::TraceArm::ForRange)), Some(&true));
                assert_eq!(points.get(&key(4, 3, 40, llvm::TraceArm::ForRange)), Some(&true));
                assert_eq!(points.get(&key(8, 23, 46, llvm::TraceArm::ForRange)), Some(&guarded));
                assert_eq!(points.get(&key(3, 49, 66, llvm::TraceArm::AddNumber)), Some(&body));
                assert_eq!(points.get(&key(8, 48, 53, llvm::TraceArm::Print)), Some(&guarded));
                assert_eq!(points.get(&key(5, 5, 30, llvm::TraceArm::Assign)), Some(&body));
                assert_eq!(points.keys().filter(|(_, _, _, role)| *role == llvm::TraceArm::ForRange).count(), 3);
                assert!(points.keys().all(|(_, _, _, role)| *role != llvm::TraceArm::ForEach));
            }
        }

        let bounds = r#"to find boundary of a number
  fail with "bound".
  give back the number.
that's all.
to find score of a number
  try the following
    for each n from 1 down to boundary of the number, say n.
  if something goes wrong
    give back 7.
  that's all.
  give back 0.
that's all.
test "Bound": expect score of 1 to be 7.
"#;
        std::fs::write(&main, bounds).unwrap();
        let (_, cases) = super::split_tests(split_sentences(bounds, file).unwrap()).unwrap();
        let mut capture = None;
        assert!(run_statement_preview(bounds, file, &cases, &vec![], None, None, Some(&mut capture),
            llvm::CoveragePreview::Source).unwrap());
        let points = capture.unwrap();
        let key = |line, start, end, role| ("main.eng".into(), (line, start), (line, end), role);
        assert_eq!(points.get(&key(7, 5, 53, llvm::TraceArm::ForRange)), Some(&true));
        assert_eq!(points.get(&key(2, 3, 20, llvm::TraceArm::Fail)), Some(&true));
        assert_eq!(points.get(&key(9, 5, 16, llvm::TraceArm::Return)), Some(&true));
        assert_eq!(points.get(&key(6, 3, 20, llvm::TraceArm::Try)), Some(&true));
        assert_eq!(points.get(&key(7, 55, 60, llvm::TraceArm::Print)), Some(&false));
        assert_eq!(points.len(), 7); // explicit body misses; no generated loop edges
    });
    std::fs::remove_dir_all(dir).unwrap();
}

#[cfg(all(test, target_os = "linux"))]
#[test]
fn native_sort_preview_covers_authored_default_descending_and_keyed_sort_only() {
    use crate::core::{clone_body, return_sites, walk, St};
    use crate::syntax::split_sentences;
    use std::collections::BTreeSet;
    if !Command::new("clang").arg("--version").output().is_ok_and(|p| p.status.success()) { return; }
    let dir = llvm::temp_dir("sort-preview");
    let local = dir.join("local.eng");
    let main = dir.join("main.eng");
    let file = main.to_str().unwrap();
    std::fs::write(&local, r#"to find score of a number
  set items to 3 and 1 and 2.
  say "α". sort items. if the number is 1, sort items from highest to lowest.
  set spare to 1 and 2.
  reverse spare.
  set words to "long" and "x".
  sort words by the length of each.
  give back (item 1 of items) plus (item 1 of spare) plus (the length of (item 1 of words)).
that's all.
"#).unwrap();
    let source = r#"use "local.eng".
test "Ascending": expect score of 0 to be 4.
test "Descending": expect score of 1 to be 6.
"#;
    std::fs::write(&main, source).unwrap();
    let (_, cases) = super::split_tests(split_sentences(source, file).unwrap()).unwrap();
    return_sites::scoped(|| {
        let probe = "use \"local.eng\".\nsay score of 0.\nset generated to 2 and 1.\nsort generated.\nreverse generated.\n";
        let ordinary = crate::compile_source(probe, file).unwrap();
        let traced = crate::compile_with_authored_ifs(probe, file, crate::syntax::LEXICON_JSON, false, Some(2)).unwrap();
        assert_eq!(llvm::emit(&ordinary.prog, &ordinary.types, file).unwrap(),
                   llvm::emit(&traced.prog, &traced.types, file).unwrap());
        let nodes = walk(&traced.prog);
        assert!(nodes.iter().any(|s| matches!(s.k, St::Sort { .. }) && s.file == file && return_sites::lookup(s).is_none()));
        assert!(nodes.iter().any(|s| matches!(s.k, St::Reverse(_)) && s.file == file && return_sites::lookup(s).is_none()));
        let sorts = nodes.into_iter().filter(|s| matches!(s.k, St::Sort { .. })).collect::<Vec<_>>();
        for nodes in [&sorts, &clone_body(&sorts, "old", "new")] {
            let spans = nodes.iter().filter_map(|s| {
                let span = return_sites::lookup(s)?;
                assert_eq!(s.file, local.to_str().unwrap());
                Some((span.start, span.end))
            }).collect::<BTreeSet<_>>();
            assert_eq!(spans, BTreeSet::from([((3, 12), (3, 22)), ((3, 44), (3, 77)), ((7, 3), (7, 35))]));
        }

        for (cases, mode, descending) in [
            (&cases[..1], llvm::CoveragePreview::Statement, false),
            (&cases[..], llvm::CoveragePreview::Source, true),
            (&cases[..], llvm::CoveragePreview::Return, true),
        ] {
            let mut capture = None;
            assert!(run_statement_preview(source, file, cases, &vec![], None, None, Some(&mut capture), mode).unwrap());
            let sorts = capture.unwrap().into_iter().filter_map(|((path, start, end, arm), hit)| {
                (arm == llvm::TraceArm::Sort).then(|| {
                    assert_eq!(path, "local.eng");
                    ((start, end), hit)
                })
            }).collect::<BTreeMap<_, _>>();
            if matches!(mode, llvm::CoveragePreview::Return) {
                assert!(sorts.is_empty());
            } else {
                assert_eq!(sorts, BTreeMap::from([
                    (((3, 12), (3, 22)), true), (((3, 44), (3, 77)), descending), (((7, 3), (7, 35)), true),
                ]));
            }
        }
    });
    std::fs::remove_dir_all(dir).unwrap();
}

#[cfg(all(test, target_os = "linux"))]
#[test]
fn native_reverse_preview_covers_only_selected_authored_reverse() {
    use crate::core::{clone_body, return_sites, walk, St};
    use crate::syntax::split_sentences;
    use std::collections::BTreeSet;
    if !Command::new("clang").arg("--version").output().is_ok_and(|p| p.status.success()) { return; }
    let dir = llvm::temp_dir("reverse-preview");
    let local = dir.join("local.eng");
    let main = dir.join("main.eng");
    let file = main.to_str().unwrap();
    std::fs::write(&local, r#"to find score of a number
  set items to 1 and 2 and 3.
  say "α". reverse items. if the number is 1, reverse items.
  set spare to 1 and 2.
  sort spare from highest to lowest.
  give back item 1 of items plus item 1 of spare.
that's all.
"#).unwrap();
    let source = r#"use "local.eng".
test "Ascending": expect score of 0 to be 5.
test "Descending": expect score of 1 to be 3.
"#;
    std::fs::write(&main, source).unwrap();
    let (_, cases) = super::split_tests(split_sentences(source, file).unwrap()).unwrap();
    return_sites::scoped(|| {
        let probe = "use \"local.eng\".\nsay score of 0.\nset generated to 2 and 1.\nsort generated.\nreverse generated.\n";
        let ordinary = crate::compile_source(probe, file).unwrap();
        let traced = crate::compile_with_authored_ifs(probe, file, crate::syntax::LEXICON_JSON, false, Some(2)).unwrap();
        assert_eq!(llvm::emit(&ordinary.prog, &ordinary.types, file).unwrap(),
                   llvm::emit(&traced.prog, &traced.types, file).unwrap());
        let nodes = walk(&traced.prog);
        assert!(nodes.iter().any(|s| matches!(s.k, St::Sort { .. }) && s.file == file && return_sites::lookup(s).is_none()));
        assert!(nodes.iter().any(|s| matches!(s.k, St::Reverse(_)) && s.file == file && return_sites::lookup(s).is_none()));
        let reversals = nodes.into_iter().filter(|s| matches!(s.k, St::Reverse(_))).collect::<Vec<_>>();
        for nodes in [&reversals, &clone_body(&reversals, "old", "new")] {
            let spans = nodes.iter().filter_map(|s| {
                let span = return_sites::lookup(s)?;
                assert_eq!(s.file, local.to_str().unwrap());
                Some((span.start, span.end))
            }).collect::<BTreeSet<_>>();
            assert_eq!(spans, BTreeSet::from([((3, 12), (3, 25)), ((3, 47), (3, 60))]));
        }

        for (cases, mode, guarded) in [
            (&cases[..1], llvm::CoveragePreview::Statement, false),
            (&cases[..], llvm::CoveragePreview::Source, true),
            (&cases[..], llvm::CoveragePreview::Return, true),
        ] {
            let mut capture = None;
            assert!(run_statement_preview(source, file, cases, &vec![], None, None, Some(&mut capture), mode).unwrap());
            let points = capture.unwrap();
            let sort = ("local.eng".into(), (5, 3), (5, 36), llvm::TraceArm::Sort);
            assert_eq!(points.get(&sort), (!matches!(mode, llvm::CoveragePreview::Return)).then_some(&true));
            let reversals = points.into_iter().filter_map(|((path, start, end, arm), hit)| {
                (arm == llvm::TraceArm::Reverse).then(|| {
                    assert_eq!(path, "local.eng");
                    ((start, end), hit)
                })
            }).collect::<BTreeMap<_, _>>();
            if matches!(mode, llvm::CoveragePreview::Return) {
                assert!(reversals.is_empty());
            } else {
                assert_eq!(reversals, BTreeMap::from([
                    (((3, 12), (3, 25)), true), (((3, 47), (3, 60)), guarded),
                ]));
            }
        }
    });
    std::fs::remove_dir_all(dir).unwrap();
}

#[cfg(all(test, target_os = "linux"))]
#[test]
fn native_block_try_tracks_only_physical_opener_through_cloning() {
    use crate::core::{clone_body, return_sites, walk, St};
    let source = r#"try the following.
  say "α".
that's all.
try to say "inline", and if that fails, say the error.
do the following as one change.
  say "transaction".
that's all.
try this.
  say "generated".
that's all.
"#;
    let file = "try-origin.eng";
    return_sites::scoped(|| {
        let ordinary = crate::compile_source(source, file).unwrap();
        let traced = crate::compile_with_authored_ifs(source, file, crate::syntax::LEXICON_JSON, false, Some(7)).unwrap();
        assert_eq!(llvm::emit(&ordinary.prog, &ordinary.types, file).unwrap(),
                   llvm::emit(&traced.prog, &traced.types, file).unwrap());
        assert!(walk(&ordinary.prog).iter().all(|s| return_sites::lookup(s).is_none()));
        let tries = walk(&traced.prog).into_iter().filter(|s| matches!(s.k, St::Try { .. })).collect::<Vec<_>>();
        assert_eq!(tries.len(), 4);
        for nodes in [&tries, &clone_body(&tries, "old", "new")] {
            let spans = nodes.iter().filter_map(|s| {
                let span = return_sites::lookup(s)?;
                assert_eq!(s.file, file);
                Some((span.start, span.end))
            }).collect::<Vec<_>>();
            assert_eq!(spans, vec![((1, 1), (1, 18))]);
        }
    });
}

#[cfg(all(test, target_os = "linux"))]
#[test]
fn native_explicit_field_set_preserves_origin_without_tagging_lowered_writes() {
    use crate::core::{clone_body, return_sites, walk, Ex, St};
    use std::collections::BTreeSet;
    let authored = r#"a counter has a tally (number).
to find score of a number
  set box to a new counter with tally 1.
  the tally of box is 2.
  double the tally of box.
  say "α". set the tally of box to 7. set the tally of box to 8 if the number is 1.
  try the following
    if the number is 2, set the tally of box to 8 divided by (the number minus 2).
  if something goes wrong
    give back the tally of box plus 10.
  that's all.
  give back the tally of box.
that's all.
set xs to 1 and 2.
set item 1 of xs to 3.
set map to an empty table.
set map of "key" to 4.
say score of 0.
"#;
    let source = format!("{}set tail to a new counter with tally 3.\nset the tally of tail to 9.\n", authored);
    let file = "field-set.eng";
    return_sites::scoped(|| {
        let ordinary = crate::compile_source(&source, file).unwrap();
        let traced = crate::compile_with_authored_ifs(&source, file, crate::syntax::LEXICON_JSON, false, Some(authored.lines().count() as u32)).unwrap();
        assert_eq!(llvm::emit(&ordinary.prog, &ordinary.types, file).unwrap(),
                   llvm::emit(&traced.prog, &traced.types, file).unwrap());
        assert!(walk(&ordinary.prog).iter().all(|s| !return_sites::is_field_set(s)));
        let nodes = walk(&traced.prog);
        for nodes in [&nodes, &clone_body(&nodes, "old", "new")] {
            let spans = nodes.iter().filter(|s| return_sites::is_field_set(s)).map(|s| {
                assert!(matches!(&s.k, St::Assign { target, .. } if matches!(&target.k, Ex::Field { .. })));
                assert_eq!(s.file, file);
                let span = return_sites::lookup(s).unwrap();
                (span.start, span.end)
            }).collect::<BTreeSet<_>>();
            assert_eq!(spans, BTreeSet::from([((6, 12), (6, 37)), ((6, 39), (6, 64)), ((8, 25), (8, 82))]));
        }
        assert_eq!(nodes.iter().filter(|s| matches!(&s.k, St::Assign { target, .. } if matches!(&target.k, Ex::Field { .. }))).count(), 6);
    });
}

#[cfg(all(test, target_os = "linux"))]
#[test]
fn native_explicit_file_append_preserves_only_authored_append_origins() {
    use crate::core::{clone_body, return_sites, walk, St};
    use std::collections::BTreeSet;
    let authored = r#"to find stored of a number
  set fspath to "out.txt".
  say "base" to file fspath.
  say "α". add "α" to file "out.txt". add "β" to file fspath if the number is 2.
  read the file fspath into content.
  give back content.
that's all.
set xs to 1 and 2.
set total to 3.
add 4 to xs.
add 1 to total.
say stored of 1.
"#;
    let source = format!("{}add \"generated\" to file \"tail.txt\".\n", authored);
    let file = "file-append.eng";
    return_sites::scoped(|| {
        let ordinary = crate::compile_source(&source, file).unwrap();
        let traced = crate::compile_with_authored_ifs(&source, file, crate::syntax::LEXICON_JSON, false, Some(authored.lines().count() as u32)).unwrap();
        assert_eq!(llvm::emit(&ordinary.prog, &ordinary.types, file).unwrap(),
                   llvm::emit(&traced.prog, &traced.types, file).unwrap());
        let is_append = |s: &crate::core::S| matches!(&s.k, St::WriteFile { append: true, .. });
        assert!(walk(&ordinary.prog).iter().filter(|s| is_append(s)).all(|s| return_sites::lookup(s).is_none()));
        let nodes = walk(&traced.prog);
        let appends = nodes.into_iter().filter(is_append).collect::<Vec<_>>();
        assert_eq!(appends.len(), 3);
        assert!(appends.iter().any(|s| s.line == authored.lines().count() as u32 + 1
            && return_sites::lookup(s).is_none()));
        for nodes in [&appends, &clone_body(&appends, "old", "new")] {
            let spans = nodes.iter().filter_map(|s| {
                let span = return_sites::lookup(s)?;
                assert!(!return_sites::is_authored_list_add(s));
                assert_eq!(s.file, file);
                Some((span.start, span.end))
            }).collect::<BTreeSet<_>>();
            assert_eq!(spans, BTreeSet::from([((4, 12), (4, 37)), ((4, 39), (4, 61))]));
        }
    });
}

#[cfg(all(test, target_os = "linux"))]
#[test]
fn native_direct_file_copy_origin_matches_only_physical_copy_sentences() {
    use crate::core::{clone_body, return_sites, walk, St};
    use std::collections::BTreeSet;
    let authored = r#"to find stored of a number
  say "abcdef" to file "source.txt".
  say "α". copy file "source.txt" to new file "partial.txt" in blocks of 2 bytes up to 3 bytes.
  copy file "source.txt" to new file "full.txt" in blocks of 2 bytes if the number is 1.
  if the number is 1
    read the file "full.txt" into fullcopy.
    give back fullcopy.
  that's all.
  try the following
    if the number is 2, copy file "absent.txt" to new file "never.txt" in blocks of 2 bytes.
  if something goes wrong
    give back the error kind.
  that's all.
  read the file "partial.txt" into partcopy.
  give back partcopy.
that's all.
say stored of 0.
"#;
    let source = format!(r#"{}copy file "source.txt" to new file "generated.txt" in blocks of 2 bytes.
"#, authored);
    let file = "file-copy.eng";
    return_sites::scoped(|| {
        let ordinary = crate::compile_source(&source, file).unwrap();
        let traced = crate::compile_with_authored_ifs(&source, file, crate::syntax::LEXICON_JSON, false, Some(authored.lines().count() as u32)).unwrap();
        assert_eq!(llvm::emit(&ordinary.prog, &ordinary.types, file).unwrap(),
                   llvm::emit(&traced.prog, &traced.types, file).unwrap());
        let is_copy = |s: &crate::core::S| matches!(&s.k, St::CopyFile(_));
        assert!(walk(&ordinary.prog).iter().filter(|s| is_copy(s)).all(|s| return_sites::lookup(s).is_none()));
        let copies = walk(&traced.prog).into_iter().filter(is_copy).collect::<Vec<_>>();
        assert_eq!(copies.len(), 4);
        assert!(copies.iter().any(|s| s.line == authored.lines().count() as u32 + 1
            && return_sites::lookup(s).is_none()));
        for nodes in [&copies, &clone_body(&copies, "old", "new")] {
            let spans = nodes.iter().filter_map(|s| {
                let span = return_sites::lookup(s)?;
                assert_eq!(s.file, file);
                Some((span.start, span.end))
            }).collect::<BTreeSet<_>>();
            assert_eq!(spans, BTreeSet::from([((3, 12), (3, 95)), ((4, 3), (4, 69)), ((10, 25), (10, 92))]));
        }
    });
}

#[cfg(all(test, target_os = "linux"))]
#[test]
fn native_direct_file_delete_origin_excludes_generated_and_collection_mutations() {
    use crate::core::{clone_body, return_sites, walk, St};
    use std::collections::BTreeSet;
    let authored = r#"to find score of a number
  say "gone" to file "worker-a.txt".
  say "kept" to file "worker-b.txt".
  say "α". delete file "worker-a.txt". remove the file "worker-b.txt" if the number is 2.
  set items to 1 and 2.
  remove item 1 from items.
  if file "worker-a.txt" exists, give back 99.
  if file "worker-b.txt" exists, give back item 1 of items.
  give back 3.
that's all.
say score of 1.
"#;
    let source = format!(r#"{}delete file "generated.txt".
"#, authored);
    let file = "file-delete.eng";
    return_sites::scoped(|| {
        let ordinary = crate::compile_source(&source, file).unwrap();
        let traced = crate::compile_with_authored_ifs(&source, file, crate::syntax::LEXICON_JSON, false, Some(authored.lines().count() as u32)).unwrap();
        assert_eq!(llvm::emit(&ordinary.prog, &ordinary.types, file).unwrap(),
                   llvm::emit(&traced.prog, &traced.types, file).unwrap());
        let is_delete = |s: &crate::core::S| matches!(&s.k, St::DeleteFile(_));
        assert!(walk(&ordinary.prog).iter().filter(|s| is_delete(s)).all(|s| return_sites::lookup(s).is_none()));
        let deletes = walk(&traced.prog).into_iter().filter(is_delete).collect::<Vec<_>>();
        assert_eq!(deletes.len(), 3);
        assert!(deletes.iter().any(|s| s.line == authored.lines().count() as u32 + 1
            && return_sites::lookup(s).is_none()));
        for nodes in [&deletes, &clone_body(&deletes, "old", "new")] {
            let spans = nodes.iter().filter_map(|s| {
                let span = return_sites::lookup(s)?;
                assert_eq!(s.file, file);
                Some((span.start, span.end))
            }).collect::<BTreeSet<_>>();
            assert_eq!(spans, BTreeSet::from([((4, 12), (4, 38)), ((4, 40), (4, 70))]));
        }
    });
}

#[cfg(all(test, target_os = "linux"))]
#[test]
fn native_direct_numeric_add_excludes_non_variable_and_generated_mutations() {
    use crate::core::{clone_body, return_sites, walk, Ex, St};
    use std::collections::BTreeSet;
    let authored = r#"to find score of a number
  set total to 4.
  say "α". add 2 to total. add 3 to total if the number is 1.
  try the following
    if the number is 2, add (8 divided by (the number minus 2)) to total.
  if something goes wrong
    give back total plus 10.
  that's all.
  give back total.
that's all.
a counter has a tally (number).
set box to a new counter with tally 2.
add 4 to the tally of box.
set guests to "a" and "b".
add "c" to guests.
set note to "a".
add "b" to note.
add "local" to file "disposable.txt".
say score of 0.
"#;
    let source = format!("{}set tail to 1.\nadd 7 to tail.\n", authored);
    let file = "numeric-add.eng";
    return_sites::scoped(|| {
        let ordinary = crate::compile_source(&source, file).unwrap();
        let traced = crate::compile_with_authored_ifs(&source, file, crate::syntax::LEXICON_JSON, false, Some(authored.lines().count() as u32)).unwrap();
        assert_eq!(llvm::emit(&ordinary.prog, &ordinary.types, file).unwrap(),
                   llvm::emit(&traced.prog, &traced.types, file).unwrap());
        assert!(walk(&ordinary.prog).iter().all(|s| !return_sites::is_authored_numeric_add(s)));
        let nodes = walk(&traced.prog);
        assert!(nodes.iter().any(|s| matches!(&s.k, St::AddTo { target, kind, .. }
            if matches!(&target.k, Ex::Field { .. }) && kind.borrow().as_str() == "num")
            && !return_sites::is_authored_numeric_add(s)));
        for tag in ["text", "list"] {
            assert!(nodes.iter().any(|s| matches!(&s.k, St::AddTo { kind, .. } if kind.borrow().as_str() == tag)
                && !return_sites::is_authored_numeric_add(s)));
        }
        assert!(nodes.iter().any(|s| matches!(s.k, St::WriteFile { append: true, .. }) && !return_sites::is_authored_numeric_add(s)));
        let adds = nodes.into_iter().filter(|s| matches!(s.k, St::AddTo { .. })).collect::<Vec<_>>();
        assert!(adds.iter().any(|s| s.line == authored.lines().count() as u32 + 2 && return_sites::lookup(s).is_none()));
        for nodes in [&adds, &clone_body(&adds, "old", "new")] {
            let spans = nodes.iter().filter(|s| return_sites::is_authored_numeric_add(s)).map(|s| {
                let span = return_sites::lookup(s).unwrap();
                assert_eq!(s.file, file);
                (span.start, span.end)
            }).collect::<BTreeSet<_>>();
            assert_eq!(spans, BTreeSet::from([((3, 12), (3, 26)), ((3, 28), (3, 42)), ((5, 25), (5, 73))]));
        }
    });
}

#[cfg(all(test, target_os = "linux"))]
#[test]
fn native_direct_command_call_origins_exclude_values_and_generated_dispatch() {
    use crate::core::{clone_body, return_sites, walk, St};
    use std::collections::BTreeSet;
    let authored = r#"set tally to 0.
to record a number
  say "Entered command".
  set tally to the number.
that's all.
to find score of a number
  try the following
    say "α". record (2 divided by the number).
    record 7 if the number is 2.
  if something goes wrong
    give back 9.
  that's all.
  give back tally.
that's all.
say score of 1.
"#;
    let source = format!("{}record 42.\n", authored);
    let file = "command-call.eng";
    return_sites::scoped(|| {
        let ordinary = crate::compile_source(&source, file).unwrap();
        let traced = crate::compile_with_authored_ifs(&source, file, crate::syntax::LEXICON_JSON, false, Some(authored.lines().count() as u32)).unwrap();
        assert_eq!(llvm::emit(&ordinary.prog, &ordinary.types, file).unwrap(),
                   llvm::emit(&traced.prog, &traced.types, file).unwrap());
        let is_call = |s: &crate::core::S| matches!(&s.k, St::CallStmt(_));
        assert!(walk(&ordinary.prog).iter().filter(|s| is_call(s)).all(|s| return_sites::lookup(s).is_none()));
        let calls = walk(&traced.prog).into_iter().filter(is_call).collect::<Vec<_>>();
        assert_eq!(calls.len(), 3);
        assert!(calls.iter().any(|s| s.line == authored.lines().count() as u32 + 1
            && return_sites::lookup(s).is_none()));
        for nodes in [&calls, &clone_body(&calls, "old", "new")] {
            let spans = nodes.iter().filter_map(|s| {
                let span = return_sites::lookup(s)?;
                assert_eq!(s.file, file);
                Some((span.start, span.end))
            }).collect::<BTreeSet<_>>();
            assert_eq!(spans, BTreeSet::from([((8, 14), (8, 46)), ((9, 5), (9, 13))]));
        }

        let dispatch = r#"an animal has a name.
a dog is a kind of animal.
to describe an animal, say the name of the animal.
to describe a dog, say the name of the dog.
set pet to a new dog with name "Rex".
describe pet.
"#;
        let compiled = crate::compile_with_authored_ifs(dispatch, "dispatch.eng", crate::syntax::LEXICON_JSON, false,
            Some(dispatch.lines().count() as u32)).unwrap();
        let calls = walk(&compiled.prog).into_iter().filter(is_call).collect::<Vec<_>>();
        assert_eq!(calls.len(), 3);
        assert_eq!(calls.iter().filter_map(|s| return_sites::lookup(s))
            .map(|span| (span.start, span.end)).collect::<Vec<_>>(), [((6, 1), (6, 13))]);
    });
}

#[cfg(all(test, target_os = "linux"))]
#[test]
fn native_timed_wait_origin_excludes_await_and_generated_or_called_waits() {
    use crate::core::{clone_body, return_sites, walk, Ex, St};
    use std::collections::BTreeSet;
    let authored = r#"to measure wait.
  say "Command".
that's all.
to find score of a number
  set job to 42, in the background.
  wait for job.
  measure wait.
  say "α". wait 0 milliseconds. pause for 0 milliseconds if the number is 1.
  try the following
    if the number is 2, wait (1 divided by (the number minus 2)) milliseconds.
  if something goes wrong
    give back 9.
  that's all.
  give back the result of job.
that's all.
say score of 0.
"#;
    let source = format!("{}wait 0 milliseconds.\n", authored);
    let file = "timed-wait.eng";
    return_sites::scoped(|| {
        let ordinary = crate::compile_source(&source, file).unwrap();
        let traced = crate::compile_with_authored_ifs(&source, file, crate::syntax::LEXICON_JSON, false, Some(authored.lines().count() as u32)).unwrap();
        assert_eq!(llvm::emit(&ordinary.prog, &ordinary.types, file).unwrap(),
                   llvm::emit(&traced.prog, &traced.types, file).unwrap());
        let is_timed_wait = |s: &crate::core::S| matches!(&s.k, St::Eval(expr)
            if matches!(&expr.k, Ex::Builtin(name, _) if name == "wait"));
        assert!(walk(&ordinary.prog).iter().filter(|s| is_timed_wait(s)).all(|s| return_sites::lookup(s).is_none()));
        let nodes = walk(&traced.prog);
        assert!(nodes.iter().any(|s| matches!(&s.k, St::Eval(e) if matches!(&e.k, Ex::Await(_)))
            && return_sites::lookup(s).is_none()));
        assert!(nodes.iter().any(|s| matches!(&s.k, St::CallStmt(_)) && return_sites::lookup(s).is_some()));
        let waits = nodes.into_iter().filter(is_timed_wait).collect::<Vec<_>>();
        assert_eq!(waits.len(), 4);
        assert!(waits.iter().any(|s| s.line == authored.lines().count() as u32 + 1
            && return_sites::lookup(s).is_none()));
        for nodes in [&waits, &clone_body(&waits, "old", "new")] {
            let spans = nodes.iter().filter_map(|s| {
                let span = return_sites::lookup(s)?;
                assert_eq!(s.file, file);
                Some((span.start, span.end))
            }).collect::<BTreeSet<_>>();
            assert_eq!(spans, BTreeSet::from([((8, 12), (8, 31)), ((8, 33), (8, 57)), ((10, 25), (10, 78))]));
        }
    });
}

#[cfg(all(test, target_os = "linux"))]
#[test]
fn native_direct_halve_only_marks_explicit_scalar_and_not_caught_skip() {
    use crate::core::{clone_body, return_sites, walk, St};
    use crate::syntax::split_sentences;
    if !Command::new("clang").arg("--version").output().is_ok_and(|p| p.status.success()) { return; }
    let dir = llvm::temp_dir("halve-preview");
    let main = dir.join("main.eng");
    let file = main.to_str().unwrap();
    let authored = r#"a counter has a tally (number).
set box to a new counter with tally 8.
halve the tally of box.
to find score of a number
  set total to 8.
  try the following
    if the number is 0, fail with "before halve".
    halve total. set total to total divided by 1.
  if something goes wrong
    give back total.
  that's all.
  give back total.
that's all.
"#;
    let probe = format!("{}say score of 1.\nset tail to 8.\nhalve tail.\n", authored);
    return_sites::scoped(|| {
        let ordinary = crate::compile_source(&probe, file).unwrap();
        let traced = crate::compile_with_authored_ifs(&probe, file, crate::syntax::LEXICON_JSON, false,
            Some(authored.lines().count() as u32 + 1)).unwrap();
        assert_eq!(llvm::emit(&ordinary.prog, &ordinary.types, file).unwrap(), llvm::emit(&traced.prog, &traced.types, file).unwrap());
        let nodes = walk(&traced.prog).into_iter().filter(|s| matches!(s.k, St::Assign { .. })).collect::<Vec<_>>();
        for nodes in [&nodes, &clone_body(&nodes, "old", "new")] {
            assert_eq!(nodes.iter().filter(|s| return_sites::is_halve(s)).map(|s| {
                let span = return_sites::lookup(s).unwrap();
                (span.start, span.end)
            }).collect::<Vec<_>>(), [((8, 5), (8, 16))]);
        }
    });
    let source = format!("{}test \"Caught\": expect score of 0 to be 8.\ntest \"Run\": expect score of 1 to be 4.\n", authored);
    std::fs::write(&main, &source).unwrap();
    let (_, cases) = super::split_tests(split_sentences(&source, file).unwrap()).unwrap();
    for (cases, hit) in [(&cases[..1], false), (&cases[..], true)] {
        let mut capture = None;
        assert!(return_sites::scoped(|| run_statement_preview(&source, file, cases, &vec![], None, None,
            Some(&mut capture), llvm::CoveragePreview::Source)).unwrap());
        let points = capture.unwrap();
        assert_eq!(points.get(&("main.eng".into(), (8, 5), (8, 16), llvm::TraceArm::Halve)), Some(&hit));
        assert_eq!(points.keys().filter(|(_, _, _, arm)| *arm == llvm::TraceArm::Halve).count(), 1);
    }
    std::fs::remove_dir_all(dir).unwrap();
}

#[cfg(all(test, target_os = "linux"))]
#[test]
fn native_cancel_pending_requires_selected_builtin_and_physical_origin() {
    use crate::core::{clone_body, return_sites, walk, Ex, St};
    use std::collections::BTreeSet;
    let authored = r#"to find score of a number
  set job to (the number plus 40), in the background.
  wait for job.
  say "α". cancel pending job. cancel pending job if the number is 2.
  give back the result of job.
that's all.
say score of 1.
"#;
    let source = format!("{}set generated to 1, in the background.\ncancel pending generated.\n", authored);
    let file = "cancel-pending.eng";
    let is_cancel = |s: &crate::core::S| matches!(&s.k, St::Eval(expr)
        if matches!(&expr.k, Ex::Builtin(name, _) if name == "cancel_pending"));
    return_sites::scoped(|| {
        let ordinary = crate::compile_source(&source, file).unwrap();
        let traced = crate::compile_with_authored_ifs(&source, file, crate::syntax::LEXICON_JSON, false, Some(authored.lines().count() as u32)).unwrap();
        assert_eq!(llvm::emit(&ordinary.prog, &ordinary.types, file).unwrap(),
                   llvm::emit(&traced.prog, &traced.types, file).unwrap());
        assert!(walk(&ordinary.prog).iter().filter(|s| is_cancel(s)).all(|s| return_sites::lookup(s).is_none()));
        let cancel = walk(&traced.prog).into_iter().filter(is_cancel).collect::<Vec<_>>();
        assert_eq!(cancel.len(), 3);
        assert!(cancel.iter().any(|s| s.line == authored.lines().count() as u32 + 2 && return_sites::lookup(s).is_none()));
        for nodes in [&cancel, &clone_body(&cancel, "old", "new")] {
            let spans = nodes.iter().filter_map(|s| {
                let span = return_sites::lookup(s)?;
                assert_eq!(s.file, file);
                Some((span.start, span.end))
            }).collect::<BTreeSet<_>>();
            assert_eq!(spans, BTreeSet::from([((4, 12), (4, 30)), ((4, 32), (4, 50))]));
        }

        let shadowed = r#"to cancel pending a value.
  say value.
that's all.
to find score of a number
  cancel pending the number.
  give back the number.
that's all.
say score of 1.
"#;
        let shadow = crate::compile_with_authored_ifs(shadowed, "shadow.eng", crate::syntax::LEXICON_JSON, false,
            Some(shadowed.lines().count() as u32)).unwrap();
        let nodes = walk(&shadow.prog);
        assert!(nodes.iter().all(|s| !is_cancel(s)));
        assert!(nodes.iter().any(|s| matches!(s.k, St::CallStmt(_)) && return_sites::lookup(s).is_some()));
    });
}
