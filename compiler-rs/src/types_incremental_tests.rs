use super::*;

#[cfg(test)]
#[test]
fn incremental_recipe_provider_parity() {
    use std::fs;
    use crate::syntax::Lexicon;

    let dir = std::env::temp_dir().join(format!("plain-rust-recipe-{}", std::process::id()));
    fs::create_dir(&dir).unwrap();
    struct Cleanup(std::path::PathBuf);
    impl Drop for Cleanup {
        fn drop(&mut self) { let _ = fs::remove_dir_all(&self.0); }
    }
    let _cleanup = Cleanup(dir.clone());
    let main = dir.join("caller.eng");
    let file = main.to_str().unwrap();
    let leaf = dir.join("leaf.eng");
    fs::write(&leaf, "use export mirror.\nto find mirror of a value, give back the value.\n").unwrap();
    let mirror = "use \"leaf.eng\" only mirror as points.\nsay points of 1.\nsay points of \"text\".\n";
    let parse = |src| crate::parser::parse_recorded_program(src, file, &mut Lexicon::load()).unwrap();
    let verify = |src, issued: Rc<IssuedRecipes>| {
        let (mut prog, funcs) = parse(src);
        let trace = Rc::new(std::cell::RefCell::new(Vec::new()));
        let replay = RecipeReplay {
            issued,
            sources: Rc::new(funcs.modules.recipe_sources.clone().unwrap()),
            trace: trace.clone(),
        };
        let a = check_with_recipes(&mut prog, &funcs, Some(replay));
        let (mut cold_prog, cold_funcs) = parse(src);
        let b = check(&mut cold_prog, &cold_funcs);
        match (a, b) {
            (Ok(actual), Ok(cold)) => assert_eq!(
                crate::llvm::emit(&prog, &actual, file).unwrap(),
                crate::llvm::emit(&cold_prog, &cold, file).unwrap(),
            ),
            (Err(a), Err(b)) => {
                assert_eq!((&a.file, a.line, &a.message), (&b.file, b.line, &b.message));
                assert_eq!((&a.file[..], a.line), (leaf.to_str().unwrap(), 3));
                assert!(a.message.contains("arithmetic"));
            }
            _ => panic!("cold and replay checker disagree"),
        }
        trace
    };
    let issued = issue_recipes(&parse(mirror).1);
    assert_eq!(issued.len(), 1);
    assert!(verify(mirror, issued).borrow().len() >= 3);

    fs::write(&leaf, "use export score.\n\nto find score of a value, give back the value divided by 2.\n").unwrap();
    let div = "use \"leaf.eng\" only score as points.\nto find total of a value, give back points of the value.\nsay total of 12.\n";
    let issued = issue_recipes(&parse(div).1);
    assert_eq!(issued.len(), 1);
    assert!(!verify(div, issued.clone()).borrow().is_empty());
    let invalid = div.replace("total of 12", "total of \"text\"");
    assert!(!verify(&invalid, issued.clone()).borrow().is_empty());
    let (mut prog, funcs) = parse(div);
    let types = check(&mut prog, &funcs).unwrap();
    crate::llvm::verify_owned_fixture(&prog, &types, file, "leaf.eng").unwrap();
    fs::write(&leaf, "use export score.\n\nto find score of a value, give back the value divided by 3.\n").unwrap();
    assert!(verify(div, issued).borrow().is_empty());
    fs::write(&leaf, "use export score.\n\nto find score of a value, give back score of the value.\n").unwrap();
    assert!(issue_recipes(&parse(div).1).is_empty());
    fs::write(&leaf, "use export score.\n\nto find score of a value\nsay \"side effect\".\ngive back the value.\nthat's all.\n").unwrap();
    assert!(issue_recipes(&parse(div).1).is_empty());
}

#[cfg(all(test, target_os = "linux"))]
#[test]
fn incremental_native_partitions_with_clang() {
    use std::fs;
    use std::os::unix::fs::PermissionsExt;
    use std::process::Command;

    let dir = std::env::temp_dir().join(format!("plain-rust-native-split-{}", std::process::id()));
    fs::create_dir(&dir).unwrap();
    struct Cleanup(std::path::PathBuf);
    impl Drop for Cleanup {
        fn drop(&mut self) { let _ = fs::remove_dir_all(&self.0); }
    }
    let _cleanup = Cleanup(dir.clone());
    let store = dir.join("objects");
    fs::create_dir(&store).unwrap();
    fs::set_permissions(&store, fs::Permissions::from_mode(0o700)).unwrap();
    let main = dir.join("caller.eng");
    let file = main.to_str().unwrap();
    let leaf = dir.join("leaf.eng");
    let extra = dir.join("extra.eng");
    let src = "use \"leaf.eng\" only score as points.\nuse \"extra.eng\" only bonus as awards.\n\
        to find total of a value, give back points of the value.\n\
        to find extra of a value, give back awards of the value.\n\
        say total of 12.\nsay extra of 12.\n";
    fs::write(&main, src).unwrap();
    fs::write(&extra, "use export bonus.\nto find bonus of a value, give back the value divided by 2.\n").unwrap();
    let provider = |body| fs::write(&leaf, format!("use export score.\n\nto find score of a value, give back {body}.\n")).unwrap();
    provider("the value divided by 3");
    let parse = |content: &str| crate::parser::parse_recorded_program(content, file, &mut crate::syntax::Lexicon::load()).unwrap();
    let issued = issue_recipes(&parse(src).1);
    let verify = |name: &str, content: &str, expected: (i32, &[u8], &[u8]),
                  hits: &[bool], sources_checked: &[&std::path::Path]| {
        let (mut prog, funcs) = parse(content);
        let trace = Rc::new(std::cell::RefCell::new(Vec::new()));
        let replay = RecipeReplay {
            issued: issued.clone(), sources: Rc::new(funcs.modules.recipe_sources.clone().unwrap()), trace: trace.clone(),
        };
        let types = check_with_recipes(&mut prog, &funcs, Some(replay)).unwrap();
        let reused: std::collections::BTreeSet<_> = trace.borrow().iter().cloned().collect();
        let wanted: std::collections::BTreeSet<_> = sources_checked.iter().map(|p| p.to_str().unwrap().to_owned()).collect();
        assert_eq!(reused, wanted);
        let (mut normal, normal_funcs) = parse(content);
        let cold = check(&mut normal, &normal_funcs).unwrap();
        assert_eq!(crate::llvm::emit(&normal, &cold, file).unwrap(), crate::llvm::emit(&prog, &types, file).unwrap());
        let output = dir.join(name);
        assert_eq!(crate::llvm::build_incremental(&prog, &types, file, &output, &store).unwrap(), hits);
        let stock = dir.join("stock");
        crate::llvm::build(&normal, &cold, file, &stock).unwrap();
        for p in [&stock, &output] {
            let out = Command::new(p).output().unwrap();
            assert_eq!((out.status.code().unwrap(), out.stdout.as_slice(), out.stderr.as_slice()), expected);
        }
        fs::read(output).unwrap()
    };
    let both = [leaf.as_path(), extra.as_path()];
    let first = verify("cold", src, (0, b"4\n6\n", b""), &[false; 5], &both);
    let warm = verify("warm", src, (0, b"4\n6\n", b""), &[true; 5], &both);
    assert_eq!(first, warm);
    provider("the value divided by 4");
    verify("body", src, (0, b"3\n6\n", b""), &[true, true, true, true, false], &[&extra]);
    provider("\"changed\"");
    verify("interface", src, (0, b"changed\n6\n", b""), &[false, false, true, true, false], &[&extra]);
    provider("the value divided by 0");
    verify("error", src, (1, b"", b"leaf.eng, line 3:\nDivision by zero.\n"),
           &[false, false, true, true, false], &[&extra]);
    verify("fallback", "set score to 3.\nsay score.\n", (0, b"3\n", b""), &[], &[]);
}

#[cfg(test)]
#[test]
fn incremental_closed_module_solver_parity() {
    use std::fs;
    let dir = std::env::temp_dir().join(format!("plain-rust-closed-solver-{}", std::process::id()));
    fs::create_dir(&dir).unwrap();
    struct Cleanup(std::path::PathBuf);
    impl Drop for Cleanup { fn drop(&mut self) { let _ = fs::remove_dir_all(&self.0); } }
    let _cleanup = Cleanup(dir.clone());
    let main = dir.join("app.eng");
    let leaf = dir.join("leaf.eng");
    let other = dir.join("other.eng");
    let file = main.to_str().unwrap();
    fs::write(&other, "use export bonus.\nto find bonus, give back 6.\n").unwrap();
    let src = "use \"leaf.eng\" only score as points.\nuse \"other.eng\" only bonus as awards.\n\
        to find total, give back points.\nto find extra, give back awards.\nsay total.\nsay extra.\n";
    let parse = |content: &str| crate::parser::parse_recorded_program(content, file, &mut crate::syntax::Lexicon::load()).unwrap();
    let mut cache = ClosedCheck::default();
    for (value, expected) in [("4", 4), ("4", 0), ("3", 1), ("\"changed\"", 2)] {
        fs::write(&leaf, format!("use export score.\n\nto find score, give back {value}.\n")).unwrap();
        let (mut prog, funcs) = parse(src);
        let got = cache.checked_type(&mut prog, &funcs).unwrap();
        assert_eq!(cache.checked.len(), expected, "{:?}", cache.checked);
        assert_eq!(cache.checked.len() + cache.reused.len(), 4);
        if expected == 1 { assert_eq!(cache.checked[0].0, leaf.to_str().unwrap()); }
        if expected == 2 {
            assert!(cache.checked.iter().any(|k| k.0 == file));
            assert!(cache.checked.iter().any(|k| k.0 == leaf.to_str().unwrap()));
        }
        let (mut cold, funcs) = parse(src);
        let expected = check(&mut cold, &funcs).unwrap();
        assert_eq!(crate::llvm::emit(&prog, &got, file).unwrap(), crate::llvm::emit(&cold, &expected, file).unwrap());
    }
    let invalid = src.replace("say total.", "say total divided by 2.");
    let (mut prog, funcs) = parse(&invalid);
    let got = cache.checked_type(&mut prog, &funcs).err().unwrap();
    assert!(cache.checked.is_empty() && cache.reused.is_empty());
    let (mut prog, funcs) = parse(&invalid);
    let expected = check(&mut prog, &funcs).err().unwrap();
    assert_eq!((got.file, got.line, got.message), (expected.file, expected.line, expected.message));
}
