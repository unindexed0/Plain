//! plain: compiler for Plain, a programming language written as plain English.

mod api;
mod app_tests;
mod channel_preview;
mod project_tests;
#[cfg(all(target_arch = "wasm32", target_os = "unknown"))] mod browser;
mod core;
mod dates;
mod definition;
mod rename;
mod auto_imports;
mod deploy;
mod explain;
mod fmt;
mod llvm;
mod locked_restore;
#[cfg(target_os = "linux")]
mod object_cache;
mod modules;
mod migration_preview;
mod packages;
mod audit;
mod package_docs;
mod publish_local;
mod parser;
mod pattern;
mod presence;
mod pyfmt;
mod servers;
mod syntax;
mod types;
mod type_errors;
mod update;

use std::path::PathBuf;
use std::process::{exit, Command};

use crate::syntax::{EngError, Lexicon};

const USAGE: &str = "plain: compiler for Plain, a programming language written as plain English.

Usage:
    plain migration-preview FILE [--rename TABLE OLD NEW]  inspect managed SQLite changes
    plain migration-rename FILE TABLE OLD NEW  apply one managed column rename
    plain migrate-edition FILE --from 2026 --to 2027 [--write NEW_DIRECTORY]
    plain --edition 2026|2027 COMMAND FILE   check, run, build, ir, core or explain
    plain --version                 the version and the edition of the vocabulary
    plain update                    install the latest verified release
    plain profile FILE [ARGS...]   native Linux CPU estimates (partial, main thread only)
    plain profile --physical FILE [ARGS...]  preview native Linux CPU stacks
    plain run   FILE [ARGS...]      build the program and run it right away
    plain build FILE [-o OUT] [--profile debug|release | --target wasm|windows]
                                    compile to a native executable (LLVM + clang), or to WebAssembly
    plain check|build FILE --incremental  preview cached checking/building on Linux
    plain deploy FILE user@host     install a site as a systemd service and check its health
    plain test  [FILE|DIR]        run app or function tests with fresh state for each case
    plain test  FILE --fixtures JSON  run one test file with isolated fixtures
    plain test  FILE --update-snapshot NAME  refresh one named screen snapshot
    plain test  FILE --app-coverage         preview local app branch coverage (Linux)
    plain test  FILE --return-coverage-preview  report authored screenless returns (Linux)
    plain test  FILE --source-coverage-preview  preview authored IF arms and selected statements (Linux)
    plain test  FILE --statement-coverage-preview  report authored screenless RETURN, PRINT, variable and field SET, collection REMOVE, FAIL, counted REPEAT, collection FOR EACH, numeric FOR RANGE, explicit UNTIL, direct WHILE, direct file reads/writes/appends/copies/deletes, list and scalar numeric ADD, scalar DOUBLE/HALVE, loop BREAK/CONTINUE, list SORT/REVERSE, block TRY, command calls, timed WAIT, and CANCEL PENDING (Linux)
    plain queue --state DIR COMMAND  manage a local durable queue preview
    plain debug FILE [ARGS...]      build and step through the program sentence by sentence
    plain dap                       local stdio Debug Adapter Protocol
    plain check FILE [--strict] [--all-type-errors] [--json]       only check the program, build nothing
    plain ir    FILE                print the LLVM IR
    plain core  FILE                print the Core IR
    plain get   FILE                download the packages FILE uses; write plain.lock
    plain get   --locked FILE       restore a clean cache from plain.lock on GNU/Linux
    plain docs PACKAGE X.Y.Z        print versioned package API documentation
    plain search WORD               find packages in the registry
    plain audit FILE --advisories LOCAL.json [--json]   audit locked named packages offline
    plain publish FILE --name N --version V --url U
                                    the registry entry for a file you have put online
    plain explain FILE              show how each sentence was read, with brackets
    plain fmt   FILE [--check]      lay the program out the one standard way (the words stay)
    plain mcp                       a Model Context Protocol server for AI agents (stdio)
    plain lsp                       a Language Server for editors (stdio)

Telegram bots (programs with \"when someone sends ...\") read the token from the
TELEGRAM_BOT_TOKEN environment variable.";

struct Program {
    prog: Vec<core::S>,
    types: types::Types,
    funcs: parser::Funcs,
    file: String,
}

fn compile(path: &str, vocabulary: &str, strict: bool) -> Result<Program, EngError> {
    let src = std::fs::read_to_string(path).map_err(|_| EngError::new(format!("I can't find the file {}.", path), 0, ""))?;
    compile_with(&src, path, vocabulary, strict)
}

fn compile_source(src: &str, path: &str) -> Result<Program, EngError> {
    compile_with(src, path, syntax::LEXICON_JSON, false)
}

fn compile_with(src: &str, path: &str, vocabulary: &str, strict: bool) -> Result<Program, EngError> {
    compile_with_test_options(src, path, vocabulary, strict, None, None)
}

fn compile_with_authored_ifs(
    src: &str, path: &str, vocabulary: &str, strict: bool, authored_through: Option<u32>,
) -> Result<Program, EngError> {
    compile_with_test_options(src, path, vocabulary, strict, authored_through, None)
}

fn compile_with_test_options(
    src: &str, path: &str, vocabulary: &str, strict: bool, authored_through: Option<u32>,
    test_mock: Option<(&str, &str)>,
) -> Result<Program, EngError> {
    compile_with_options(src, path, vocabulary, strict, authored_through, test_mock, false)
}

fn compile_with_options(
    src: &str, path: &str, vocabulary: &str, strict: bool, authored_through: Option<u32>,
    test_mock: Option<(&str, &str)>, all_type_errors: bool,
) -> Result<Program, EngError> {
    let mut lx = Lexicon::from_json(vocabulary);
    let (mut prog, funcs) = match (authored_through, test_mock) {
        (Some(last_line), None) => parser::parse_program_with_authored_ifs(src, path, &mut lx, strict, last_line)?,
        (None, None) => parser::parse_program(src, path, &mut lx, strict)?,
        (None, Some((target, source))) => parser::parse_test_program(src, path, &mut lx, target, source)?,
        (Some(_), Some(_)) => return Err(EngError::new("Unset PLAIN_UNIT_COVERAGE before using --mock.", 0, path)),
    };
    let types = types::check(&mut prog, &funcs).map_err(|mut error| {
        if all_type_errors && authored_through.is_none() && test_mock.is_none() {
            type_errors::recover(src, path, vocabulary, strict, &mut error);
        }
        error
    })?;
    if strict {
        presence::check(&prog)?;
    }
    Ok(Program { prog, types, funcs, file: path.to_string() })
}

fn finish_incremental_build(program: &Program, out: &str, root: &std::path::Path) -> Result<(), EngError> {
    let hits = llvm::build_incremental(&program.prog, &program.types, &program.file, &PathBuf::from(out), root)?;
    if hits.is_empty() {
        eprintln!("incremental objects: stock fallback");
    } else {
        let cached = hits.iter().filter(|&&hit| hit).count();
        eprintln!("incremental objects: built {}, reused {}", hits.len() - cached, cached);
    }
    println!("built {out}");
    Ok(())
}

#[cfg(all(target_arch = "wasm32", target_os = "unknown"))] fn main() {}
#[cfg(not(all(target_arch = "wasm32", target_os = "unknown")))]
fn main() {
    let all: Vec<String> = std::env::args().skip(1).collect();
    if all.first().is_some_and(|cmd| cmd == "migrate-edition") {
        let driver = std::env::var_os("PLAIN_MIGRATE_DRIVER").map(PathBuf::from)
            .unwrap_or_else(|| PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../engc.py"));
        let python = std::env::var_os("PLAIN_PYTHON").filter(|v| !v.is_empty()).unwrap_or_else(|| "python3".into());
        let executable = std::env::current_exe().unwrap_or_else(|e| {
            eprintln!("Edition migration needs the running compiler path: {e}"); exit(1)
        });
        match Command::new(python).arg(&driver).arg("_edition-migration").arg(executable).args(&all[1..]).status() {
            Ok(status) => exit(status.code().unwrap_or(1)),
            Err(e) => { eprintln!("Edition migration needs Python and the matching checkout's engc.py (PLAIN_MIGRATE_DRIVER): {e}"); exit(1); }
        }
    }
    if all.first().is_some_and(|cmd| cmd == "audit") { exit(audit::cli(&all[1..])); }
    if all.first().is_some_and(|cmd| cmd == "docs") {
        match package_docs::generate(&all[1..]) {
            Ok(value) => println!("{}", serde_json::to_string_pretty(&value).unwrap()),
            Err(why) => { eprintln!("Package documentation: {why}"); exit(1); }
        }
        return;
    }
    if all.first().is_some_and(|cmd| cmd == "queue") {
        const QUEUE: &str = concat!(include_str!("../../plainc/local_trace.py"), "\n",
                                  include_str!("../../plainc/durable_queue_preview.py"));
        match Command::new("python3").args(["-I", "-c", QUEUE]).args(&all[1..]).status() {
            Ok(status) => exit(status.code().unwrap_or(1)),
            Err(e) => {
                eprintln!("The local durable queue preview needs Python 3 with SQLite: {e}");
                exit(1);
            }
        }
    }
    if all == ["--internal-mixed-fixture-ir"] {
        use std::io::Read;
        let mut source = String::new();
        std::io::stdin().take(65537).read_to_string(&mut source).unwrap_or_else(|_| exit(2));
        if source.len() > 65536 { exit(2); }
        let program = compile_source(&source, "preview.eng").unwrap_or_else(|e| { eprintln!("{}",e.report("preview.eng")); exit(1) });
        print!("{}",llvm::emit_private_fixture(&program.prog,&program.types,&program.file).unwrap_or_else(|e| { eprintln!("{}",e.report("preview.eng")); exit(1) }));
        return;
    }
    let as_json = all.iter().any(|a| a == "--json");
    let mut args: Vec<String> = all.into_iter().filter(|a| a != "--json").collect();
    let mut vocabulary = syntax::LEXICON_JSON;
    if args.first().map(String::as_str) == Some("--edition") {
        match args.get(1).map(String::as_str) {
            Some("2026") => {}
            Some("2027") => vocabulary = include_str!("../../editions/2027.json"),
            _ => {
                eprintln!("Expected --edition 2026 or --edition 2027.");
                exit(2);
            }
        }
        args.drain(..2);
        if !matches!(args.first().map(String::as_str), Some("check" | "run" | "build" | "ir" | "core" | "explain")) {
            eprintln!("Use --edition before check, run, build, ir, core or explain.");
            exit(2);
        }
    }
    let physical_profile = args.first().is_some_and(|a| a == "profile")
        && args.get(1).is_some_and(|a| a == "--physical");
    if physical_profile {
        if args.len() < 3 {
            eprintln!("Write: profile --physical FILE [ARG ...].");
            exit(2);
        }
        args.remove(1);
    }
    let options = match args.first().map(String::as_str) {
        Some("run" | "debug" | "profile") => &args[..args.len().min(2)],
        _ => args.as_slice(),
    };
    if options.iter().any(|a| a == "--edition") {
        eprintln!("Write --edition before the command.");
        exit(2);
    }
    let mut selectors = options.iter().enumerate().filter(|(_, a)| *a == "--profile" || a.starts_with("--profile="));
    let profile = if let Some((i, flag)) = selectors.next() {
        if args[0] != "build" || selectors.next().is_some() || i < 2 || flag != "--profile" || args[i - 1] == "-o"
            || !matches!(args.get(i + 1).map(String::as_str), Some("debug" | "release"))
        {
            eprintln!("Write: build FILE --profile debug or build FILE --profile release.");
            exit(2);
        }
        if args.iter().any(|a| a == "--target") || cfg!(windows) {
            eprintln!("Profiles need a native build on a non-Windows host.");
            exit(2);
        }
        Some(args[i + 1].clone())
    } else {
        None
    };
    let strict = args.first().is_some_and(|a| a == "check") && args.iter().any(|a| a == "--strict");
    if strict {
        args.retain(|a| a != "--strict");
    }
    if args.first().is_some_and(|a| a == "--version" || a == "version") {
        let lexicon: serde_json::Value = serde_json::from_str(syntax::LEXICON_JSON).unwrap_or_default();
        println!("plain {} (edition {})", update::version(), lexicon["edition"].as_str().unwrap_or("?"));
        exit(0);
    }
    match args.first().map(|a| a.as_str()) {
        Some("update") => {
            if args.len() != 1 || as_json {
                eprintln!("Write it like: plain update");
                exit(2);
            }
            match update::update() {
                Ok(()) => exit(0),
                Err(error) => {
                    eprintln!("{error}");
                    exit(1);
                }
            }
        }
        Some("mcp") => {
            servers::mcp();
            exit(0)
        }
        Some("dap") => {
            if args.len() != 1 || as_json {
                eprintln!("Write: plain dap");
                exit(2);
            }
            let driver = std::env::var_os("PLAIN_DAP_DRIVER").map(std::path::PathBuf::from)
                .or_else(|| {
                    let near = std::env::current_exe().ok()?.parent()?.join("engc.py");
                    near.is_file().then_some(near)
                })
                .unwrap_or_else(|| std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../engc.py"));
            if !driver.is_file() {
                eprintln!("The reference DAP driver was not found. Set PLAIN_DAP_DRIVER to its engc.py.");
                exit(1);
            }
            let python = std::env::var_os("PLAIN_PYTHON").filter(|v| !v.is_empty()).unwrap_or_else(|| "python3".into());
            match Command::new(python).arg(driver).arg("dap").status() {
                Ok(status) => exit(status.code().unwrap_or(1)),
                Err(error) => {
                    eprintln!("I couldn't start the reference DAP driver: {error}");
                    exit(1);
                }
            }
        }
        Some("lsp") => {
            servers::lsp();
            exit(0)
        }
        _ => {}
    }
    if args.len() == 1 && args[0] == "test" {
        args.push(".".into());
    }
    if args.first().is_some_and(|a| a == "get") && args[1..].iter().any(|a| a == "--locked") {
        let operands: Vec<_> = args[1..].iter().filter(|a| *a != "--locked").collect();
        if as_json || args.len() != 3 || operands.len() != 1 || operands[0].starts_with('-') {
            eprintln!("{}", locked_restore::USAGE);
            exit(2);
        }
        match locked_restore::restore(operands[0], &Lexicon::load()) {
            Ok(n) => {
                println!("restored {} package{}; kept plain.lock", n, if n == 1 { "" } else { "s" });
                exit(0);
            }
            Err(error) => {
                eprintln!("{error}");
                exit(1);
            }
        }
    }
    if args.len() < 2 {
        println!("{}", USAGE);
        exit(2);
    }
    let oidc = std::env::var("PLAIN_EXPERIMENTAL_OIDC").unwrap_or_else(|_| "0".into());
    if oidc != "0" && oidc != "1" {
        eprintln!("PLAIN_EXPERIMENTAL_OIDC must be 0 or 1.");
        exit(2);
    }
    if oidc == "1" && (!matches!(args[0].as_str(), "ir" | "build")
        || args[2..].iter().any(|arg| arg == "--incremental" || arg == "--target")) {
        eprintln!("The OIDC preview uses native ir or build without --incremental or --target.");
        exit(2);
    }
    let incremental = matches!(args[0].as_str(), "check" | "build")
        && args[2..].iter().any(|a| a == "--incremental");
    let all_type_errors = args[0] == "check" && args[2..].iter().any(|a| a == "--all-type-errors");
    if all_type_errors && (incremental || args.iter().filter(|a| *a == "--all-type-errors").count() != 1) {
        eprintln!("Use --all-type-errors once, after FILE, without --incremental.");
        exit(2);
    }
    if incremental {
        let flags: Vec<_> = args.iter().enumerate().filter(|(_, a)| *a == "--incremental").map(|(i, _)| i).collect();
        if flags.len() != 1 || flags[0] < 2 || matches!(args[flags[0] - 1].as_str(), "-o" | "--target") {
            eprintln!("Use --incremental once, after FILE.");
            exit(2);
        }
        args.remove(flags[0]);
        if std::env::var("PLAIN_EXPERIMENTAL_HTTP").as_deref() == Ok("1") {
            eprintln!("--incremental cannot be combined with the HTTP preview.");
            exit(2);
        }
        if std::env::var("PLAIN_EXPERIMENTAL_PARALLEL_DEBUG").is_ok_and(|v| !v.is_empty() && v != "0") {
            eprintln!("--incremental cannot be combined with the parallel-debug preview.");
            exit(2);
        }
        if std::env::var_os("PLAIN_EXPERIMENTAL_TASK_TIMEOUT_MS").is_some() {
            eprintln!("--incremental cannot be combined with the task-deadline preview.");
            exit(2);
        }
        if ["PLAIN_EXPERIMENTAL_SCALAR_STEPS", "PLAIN_EXPERIMENTAL_NESTED_CANCEL", "PLAIN_EXPERIMENTAL_CHANNELS"]
            .iter().any(|key| std::env::var(key).is_ok_and(|v| !v.is_empty() && v != "0")) {
            eprintln!("--incremental cannot be combined with scalar, nested-cancel or channel preview modes.");
            exit(2);
        }
    }
    let incremental_root: Option<PathBuf> = {
        #[cfg(target_os = "linux")]
        {
            if incremental && !strict && vocabulary == syntax::LEXICON_JSON && profile.is_none()
                && !args.iter().any(|a| a == "--target") && ![
                    "PLAIN_EXPERIMENTAL_SCALAR_STEPS", "PLAIN_EXPERIMENTAL_NESTED_CANCEL",
                    "PLAIN_EXPERIMENTAL_TIMER", "PLAIN_LIST_PROFILE_LINE",
                ].iter().any(|k| std::env::var_os(k).is_some()) {
                object_cache::trusted_root()
            } else { None }
        }
        #[cfg(not(target_os = "linux"))]
        { None }
    };
    let compile_requested = |path: &str| -> Result<(Program, bool), EngError> {
        #[cfg(target_os = "linux")]
        if let Some(root) = &incremental_root {
            let src = std::fs::read_to_string(path).map_err(|_| EngError::new(format!("I can't find the file {}.", path), 0, ""))?;
            let (mut prog, funcs) = parser::parse_recorded_program(&src, path, &mut Lexicon::load())?;
            let (types, checked, reused) = types::check_incremental(&mut prog, &funcs, root)?;
            let eligible = checked != 0 || reused != 0;
            if eligible {
                eprintln!("incremental check: checked {checked}, reused {reused}");
            } else {
                eprintln!("incremental check: stock fallback");
            }
            return Ok((Program { prog, types, funcs, file: path.to_string() }, eligible));
        }
        if incremental { eprintln!("incremental check: stock fallback"); }
        if all_type_errors {
            let src = std::fs::read_to_string(path).map_err(|_| EngError::new(format!("I can't find the file {}.", path), 0, ""))?;
            return Ok((compile_with_options(&src, path, vocabulary, strict, None, None, true)?, false));
        }
        Ok((compile(path, vocabulary, strict)?, false))
    };
    let cmd = match args[0].as_str() {
        "--emit-llvm" => "ir",
        "--dump-core" => "core",
        c => c,
    };
    let path = &args[1];
    let report = |e: EngError| -> ! {
        if e.line == 0 && e.file.is_empty() && e.message.starts_with("I can't find the file") {
            eprintln!("{}", e.message);
        } else {
            eprintln!("{}", e.report(&pyfmt::basename(path)));
        }
        exit(1)
    };
    if !["run", "profile", "build", "deploy", "test", "debug", "check", "ir", "core", "explain", "fmt", "get", "search", "publish", "migration-preview", "migration-rename"].contains(&cmd) {
        println!("unknown command {}\n\n{}", cmd, USAGE);
        exit(2);
    }
    if cmd == "search" || cmd == "publish" {
        let r = if cmd == "search" {
            packages::search(path).map(|lines| if lines.is_empty() { format!("No packages match \"{}\".", path) } else { lines.join("\n") })
        } else if args[2..].iter().any(|a| a == "--upload-local") {
            publish_local::publish(path, &args[2..])
        } else {
            let opt = |k: &str| args.iter().position(|a| a == k).and_then(|i| args.get(i + 1)).cloned().unwrap_or_default();
            packages::publish(path, &opt("--name"), &opt("--version"), &opt("--url"))
        };
        match r {
            Ok(text) => {
                println!("{}", text);
                exit(0)
            }
            Err(e) => report(e),
        }
    }
    if cmd == "get" {
        let n = packages::get(path, &Lexicon::load()).unwrap_or_else(|e| report(e));
        println!("got {} package{}; wrote plain.lock", n, if n == 1 { "" } else { "s" });
        exit(0);
    }
    if matches!(cmd, "ir" | "build") && channel_preview::enabled() && std::env::var_os("PLAIN_EXPERIMENTAL_TASK_TIMEOUT_MS").is_some() {
        report(EngError::new("Task deadline and channel previews cannot be combined.",0,path));
    }
    if channel_preview::enabled() {
        if let Ok(src) = std::fs::read_to_string(path) {
            if src.lines().next() == Some(channel_preview::MARKER) {
                match channel_preview::cli(&src, path, cmd, &args[2..], as_json, profile.is_some()) {
                    Ok(()) => exit(0),
                    Err(e) if cmd == "check" && as_json => {
                        println!("{}", serde_json::json!({"ok":false,"file":pyfmt::basename(path),
                            "line":e.line,"message":e.message,"ambiguous":false}));
                        exit(1);
                    },
                    Err(e) => report(e),
                }
            }
        }
    }
    if cmd == "check" && as_json {
        update::notify();
        let name = pyfmt::basename(path);
        match compile_requested(path) {
            Ok(_) => {
                println!("{{\"ok\": true, \"file\": {}}}", pyfmt::json_str(&name));
                exit(0)
            }
            Err(e) => {
                let one = |e: &EngError| {
                    let file = if e.file.is_empty() { name.clone() } else { pyfmt::basename(&e.file) };
                    let mut item = format!(
                        "\"file\": {}, \"line\": {}, \"message\": {}, \"ambiguous\": {}",
                        pyfmt::json_str(&file),
                        e.line,
                        pyfmt::json_str(&e.message),
                        e.ambiguity
                    );
                    if let Some(range) = e.range {
                        item += &format!(", \"range\": {}", type_errors::range_json(range));
                    }
                    item
                };
                let mut out = format!("{{\"ok\": false, {}", one(&e));
                if !e.more.is_empty() {
                    let all: Vec<String> = std::iter::once(&e).chain(e.more.iter()).map(|x| format!("{{{}}}", one(x))).collect();
                    out += &format!(", \"errors\": [{}]", all.join(", "));
                }
                println!("{}}}", out);
                exit(1)
            }
        }
    }
    if cmd == "run" || cmd == "check" {
        update::notify();
    }
    if matches!(cmd,"migration-preview"|"migration-rename") {
        let usage = || report(EngError::new("Use migration-preview FILE [--rename TABLE OLD NEW] or migration-rename FILE TABLE OLD NEW.",0,path));
        if as_json { usage(); }
        let operation = match (cmd,args.len()) {
            ("migration-rename",5) => Some((&args[2..],true)),
            ("migration-preview",2) => None,
            ("migration-preview",6) if args[2]=="--rename" => Some((&args[3..],false)),
            _ => usage(),
        };
        let program = compile(path, vocabulary, strict).unwrap_or_else(|e| report(e));
        migration_preview::show(&program,operation).unwrap_or_else(|e| report(e));
        return;
    }
    if cmd == "test" {
        if args[2..].iter().any(|arg| arg == "--mixed-fixtures-preview") {
            if args.len()!=4 || args[2]!="--mixed-fixtures-preview" {
                report(EngError::new("Use --mixed-fixtures-preview alone with its JSON manifest.",0,path));
            }
            let helper=std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../plainc/mixed_preview.py");
            let compiler=std::env::current_exe().unwrap_or_else(|_| exit(2));
            let status=std::process::Command::new("python3").arg("-I").arg(helper)
                .arg(path).arg(&args[3]).arg(compiler).status();
            match status {
                Ok(status)=>exit(status.code().unwrap_or(2)),
                Err(e)=>report(EngError::new(format!("Mixed fixture preview needs Python 3: {e}"),0,path)),
            }
        }
        if std::path::Path::new(path).is_dir() {
            if args.len() > 2 {
                let option = args[2..].iter().map(String::as_str)
                    .find(|arg| matches!(*arg, "--update-snapshot" | "--property" | "--mock" | "--app-coverage" | "--return-coverage-preview" | "--statement-coverage-preview" | "--source-coverage-preview"))
                    .unwrap_or("--fixtures");
                report(EngError::new(format!("Project test accepts no file options. Use {option} with one file."), 0, path));
            }
            exit(if project_tests::run(std::path::Path::new(path)) { 0 } else { 1 });
        }
        if let Some(flag) = args[2..].iter().find(|arg| matches!(arg.as_str(), "--return-coverage-preview" | "--statement-coverage-preview" | "--source-coverage-preview")) {
            if args.len() != 3 || std::env::var_os("PLAIN_UNIT_COVERAGE").is_some_and(|p| !p.is_empty()) {
                report(EngError::new(format!("Use {flag} by itself with one screenless test file and PLAIN_UNIT_COVERAGE unset."), 0, path));
            }
        }
        if args[2..].iter().any(|arg| arg == "--app-coverage") && args[2..] != ["--app-coverage"] {
            report(EngError::new("Use --app-coverage by itself with one app test file.", 0, path));
        }
        let source = std::fs::read_to_string(path)
            .unwrap_or_else(|_| report(EngError::new(format!("I can't find the file {}.", path), 0, "")));
        let passed = app_tests::run_tests(&source, path, &args[2..]).unwrap_or_else(|e| report(e));
        exit(if passed { 0 } else { 1 });
    }
    let (program, incremental_eligible) = compile_requested(path).unwrap_or_else(|e| report(e));
    match cmd {
        "check" => println!("{}: no problems found.", pyfmt::basename(path)),
        "core" => println!("{}", core::dump_program(&program.prog)),
        "fmt" => {
            let src = std::fs::read_to_string(path).unwrap_or_default();
            // the layout comes from the sentences as read, before checking (which leaves out generic
            // functions that are never used)
            let (parsed, _) = parser::parse_as_written(&src, path, &mut Lexicon::load()).unwrap_or_else(|e| report(e));
            let text = fmt::layout(&src, &parsed, &program.file);
            let same = compile_source(&text, path)
                .map(|p| core::dump_program(&p.prog) == core::dump_program(&program.prog))
                .unwrap_or(false);
            if !same {
                report(EngError::new("fmt would change what the program means, so it changed nothing. Please report this.", 0, ""));
            }
            let name = pyfmt::basename(path);
            if text == src {
                println!("{} is already formatted.", name);
            } else if args.iter().any(|a| a == "--check") {
                println!("{} is not formatted.", name);
                exit(1);
            } else {
                std::fs::write(path, &text).unwrap_or_else(|e| report(EngError::new(e.to_string(), 0, "")));
                println!("formatted {}", name);
            }
        }
        "explain" => println!("{}", explain::explain(&program.prog, &program.types, &program.file)),
        "ir" => print!("{}", llvm::emit(&program.prog, &program.types, &program.file).unwrap_or_else(|e| report(e))),
        "deploy" => {
            if args.len() != 3 {
                eprintln!("Write it like: plain deploy app.eng user@host");
                exit(2);
            }
            println!("{}", deploy::deploy(&program, &args[2]).unwrap_or_else(|e| report(e)));
        }
        "build" => {
            let target = args.iter().position(|a| a == "--target").and_then(|i| args.get(i + 1)).cloned();
            if let Some(t) = &target {
                if t != "wasm" && t != "windows" {
                    eprintln!("I can build for this computer, wasm or windows, not for {}.", t);
                    exit(2);
                }
            }
            let base = path.strip_suffix(".eng").unwrap_or(path).to_string();
            let base = match &profile {
                Some(name) => format!("{base}.{name}"),
                None => base,
            };
            let out = match args.iter().position(|a| a == "-o") {
                Some(i) if i + 1 < args.len() => args[i + 1].clone(),
                _ => match target.as_deref() {
                    Some("wasm") => format!("{}.wasm", base),
                    Some(_) => format!("{}.exe", base),
                    None if cfg!(windows) => format!("{}.exe", base),
                    None => base,
                },
            };
            match &target {
                Some(t) => llvm::build_target(&program.prog, &program.types, &program.file, &PathBuf::from(&out), t),
                None => {
                    if let Some(root) = incremental_root.as_ref().filter(|_| incremental_eligible) {
                        return finish_incremental_build(&program, &out, root).unwrap_or_else(|e| report(e));
                    }
                    let inputs = &program.funcs.modules.cache_sources;
                    let salt = (!inputs.is_empty()).then(|| format!("{:?}:{}", inputs, packages::sha256(vocabulary.as_bytes())));
                    llvm::build_profile(&program.prog, &program.types, &program.file, &PathBuf::from(&out), profile.as_deref(), salt.as_deref())
                }
            }
            .unwrap_or_else(|e| report(e));
            println!("built {}", out);
        }
        _ => {
            // run: build into a temporary folder and start it, like "go run"
            let dir = llvm::temp_dir("run");
            let name = pyfmt::basename(path.strip_suffix(".eng").unwrap_or(path));
            let exe = if cfg!(windows) { dir.join(format!("{name}.exe")) } else { dir.join(name) };
            let built = if cmd == "profile" {
                llvm::build_profile(&program.prog, &program.types, &program.file, &exe, Some(if physical_profile { "cpu-physical" } else { "cpu" }), None)
            } else if cmd == "debug" {
                let source = std::fs::read_to_string(path)
                    .map_err(|_| EngError::new(format!("I can't find the file {}.", path), 0, ""));
                source.and_then(|source| llvm::build_debug(&program.prog, &program.types, &program.file, &source, &exe))
            } else {
                llvm::build(&program.prog, &program.types, &program.file, &exe)
            };
            if let Err(err) = built {
                let _ = std::fs::remove_dir_all(&dir);
                report(err);
            }
            let mut child = Command::new(&exe);
            child.args(&args[2..]);
            #[cfg(unix)]
            let status = if program.prog.iter().any(|s| parser::is_web_rule(s)) {
                site_status(&mut child)
            } else {
                child.status()
            };
            #[cfg(not(unix))]
            let status = child.status();
            let _ = std::fs::remove_dir_all(&dir);
            match status {
                Ok(s) => exit(s.code().unwrap_or(1)),
                Err(e) => {
                    eprintln!("I couldn't start the program: {}", e);
                    exit(1)
                }
            }
        }
    }
}

#[cfg(unix)]
fn site_status(command: &mut Command) -> std::io::Result<std::process::ExitStatus> {
    use std::sync::atomic::{AtomicI32, Ordering};

    static CHILD: AtomicI32 = AtomicI32::new(0);
    static PENDING: AtomicI32 = AtomicI32::new(0);
    const SIGINT: i32 = 2;
    const SIGTERM: i32 = 15;
    extern "C" {
        fn signal(sig: i32, handler: extern "C" fn(i32)) -> usize;
        fn kill(pid: i32, sig: i32) -> i32;
    }
    extern "C" fn forward(sig: i32) {
        PENDING.store(sig, Ordering::SeqCst);
        let child = CHILD.load(Ordering::SeqCst);
        if child > 0 {
            unsafe { kill(child, sig); }
        }
    }
    // The CLI owns the temporary executable and waits for the site's graceful shutdown.
    unsafe {
        signal(SIGINT, forward);
        signal(SIGTERM, forward);
    }
    let mut child = command.spawn()?;
    CHILD.store(child.id() as i32, Ordering::SeqCst);
    let pending = PENDING.swap(0, Ordering::SeqCst);
    if pending != 0 {
        unsafe { kill(child.id() as i32, pending); }
    }
    let status = child.wait();
    CHILD.store(0, Ordering::SeqCst);
    status
}
