//! Bounded integer-list property checks through the screenless test runner.
use super::{is_screen_header, split_sentences, split_tests, unit, Action, EngError};
use std::collections::HashSet;

const MARKER: &str = "{{sample}}";
const OPTIONS: &str = "Property options are --seed 0..4294967295, --cases 2..100, and --replay with a JSON integer list.";

fn options(args: &[String], file: &str) -> Result<(u32, usize, Option<Vec<i32>>), EngError> {
    let mut seed = 0;
    let mut count = 20;
    let mut replay = None;
    let mut seen = HashSet::new();
    let invalid = || EngError::new(OPTIONS, 0, file);
    for pair in args.chunks(2) {
        if pair.len() != 2 || !seen.insert(&pair[0]) {
            return Err(invalid());
        }
        let raw = pair[1].as_str();
        let number = || {
            if raw.len() <= 10 && raw.bytes().all(|ch| ch.is_ascii_digit()) {
                raw.parse::<u32>().ok()
            } else {
                None
            }
        };
        match pair[0].as_str() {
            "--seed" => seed = number().ok_or_else(invalid)?,
            "--cases" => count = number().filter(|v| (2..=100).contains(v)).ok_or_else(invalid)? as usize,
            "--replay" => {
                // Validate JSON syntax before parsing the integer lexemes. serde_json's
                // integer deserializer treats JSON negative zero as floating point.
                let values: Vec<&serde_json::value::RawValue> =
                    serde_json::from_str(raw).map_err(|_| invalid())?;
                if values.len() > 12 {
                    return Err(invalid());
                }
                let mut row = Vec::with_capacity(values.len());
                for value in values {
                    row.push(value.get().parse::<i32>().ok()
                        .filter(|v| (-99..=99).contains(v)).ok_or_else(invalid)?);
                }
                replay = Some(row);
            }
            _ => return Err(invalid()),
        }
    }
    Ok((seed, count, replay))
}

fn samples(mut state: u32, count: usize) -> Vec<Vec<i32>> {
    let mut draw = || {
        state = state.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
        state
    };
    let mut rows = vec![vec![], vec![1, 2]];
    for _ in 2..count {
        let len = 1 + draw() % 12;
        rows.push((0..len).map(|_| (draw() % 199) as i32 - 99).collect());
    }
    rows
}

fn smaller(row: &[i32]) -> Vec<Vec<i32>> {
    let mut rows = Vec::new();
    for i in 0..row.len() {
        let mut candidate = row.to_vec();
        candidate.remove(i);
        rows.push(candidate);
    }
    for (i, &value) in row.iter().enumerate() {
        if value != 0 {
            let mut candidate = row.to_vec();
            candidate[i] = 0;
            rows.push(candidate);
        }
        if value.abs() > 1 {
            let mut candidate = row.to_vec();
            candidate[i] = value.signum();
            rows.push(candidate);
        }
    }
    rows
}

pub(super) fn run(template: &str, file: &str, args: &[String]) -> Result<bool, EngError> {
    let (seed, count, replay) = options(args, file)?;
    if template.matches(MARKER).count() != 1 || file.contains(['\r', '\n']) {
        return Err(EngError::new("A property template needs exactly one {{sample}} placeholder and a replayable path.", 0, file));
    }
    let fails = |row: &[i32]| -> Result<bool, EngError> {
        let source = template.replace(MARKER, &format!(r#""{}" as a list of numbers"#,
            serde_json::to_string(row).expect("integer list serializes")));
        let (code, cases) = split_tests(split_sentences(&source, file)?)?;
        if code.iter().any(|s| is_screen_header(&s.text)) || cases.len() != 1
            || cases[0].steps.len() != 1 || !matches!(cases[0].steps[0].action, Action::Equal(_, _))
        {
            return Err(EngError::new("A property template needs one screenless test with one equality expectation.", 0, file));
        }
        let mut outcomes = Vec::new();
        unit::run(&source, file, &cases, &Vec::new(), Some(&mut outcomes), None)?;
        match outcomes.pop().expect("one test outcome") {
            Ok(()) => Ok(false),
            Err(problem) if problem.contains(": Expected ") && problem.contains(", got ") => Ok(true),
            Err(problem) => Err(EngError::new(problem, 0, file)),
        }
    };

    let rows = replay.as_ref().map(|row| vec![row.clone()]).unwrap_or_else(|| samples(seed, count));
    for (i, row) in rows.iter().enumerate() {
        if !fails(row)? { continue; }
        let mut smallest = row.clone();
        if replay.is_none() {
            'shrink: loop {
                for candidate in smaller(&smallest) {
                    if fails(&candidate)? {
                        smallest = candidate;
                        continue 'shrink;
                    }
                }
                break;
            }
        }
        let quote = |x: &str| format!("'{}'", x.replace('\'', "'\"'\"'"));
        // Preserve the compiler's lookup directory for imports via a symlink.
        let input = std::path::Path::new(file);
        let path = if input.is_absolute() {
            input.to_path_buf()
        } else {
            std::env::current_dir().map_err(|e| EngError::new(e.to_string(), 0, file))?.join(input)
        };
        println!("FAIL Property: seed {seed}, case {}, input {row:?}, counterexample {smallest:?}", i + 1);
        println!("Replay (POSIX shell): plain test {} --property --seed {seed} --replay {}",
                 quote(&path.to_string_lossy()), quote(&format!("{smallest:?}")));
        return Ok(false);
    }
    println!("PASS Property: {} cases (seed {seed})", rows.len());
    Ok(true)
}
