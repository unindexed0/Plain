# Contributing to Plain

You can help by writing a Plain app, improving an example or the guide, or working on the compiler.

## Find a contribution

- On GitHub, open **Issues** and look for the **good first issue** or **help wanted** labels.
- Try a sentence in a Plain program. If the compiler reads it differently from what you expect,
  share the sentence, your intended meaning, and the output of `plain check` or `plain explain`.
- Improve a tutorial or contribute a runnable `.eng` example. Include how to run it and what
  the reader should see. [Browse the examples](examples/)

## Open your first pull request

1. Click **Fork** on the Plain repository. Clone your fork using its **Code** menu, then create a branch.

   ```bash
   git switch -c improve-example
   ```

2. Make a focused change and run the relevant checks. Commit it and push the branch to your fork
   with `git push -u origin improve-example`.
3. Open a pull request from your fork branch into the parent repository’s `main`. Describe the change, how
   you verified it, and the issue number if there is one.
4. GitHub Actions runs the project's checks. A maintainer reviews the change and merges it when it
   is ready. Push any review fixes to the same branch to update the pull request.

Use an issue to discuss larger changes to the language or compiler. Small examples and documentation
fixes can go straight to a pull request.

## Run checks

For a Plain example, run `plain check examples/path.eng` and try the example with
`plain run examples/path.eng`. Include the commands and what happened in your pull request.

For compiler work, install Python, Rust, and the native build dependencies for your platform. On
Ubuntu or Debian, install `clang lld libgc-dev libcurl4-openssl-dev libsqlite3-dev`.

```bash
cargo build --release --manifest-path compiler-rs/Cargo.toml
python3 -m unittest discover tests
```

GitHub Actions also checks Windows and WebAssembly builds. The workflow shows the full CI setup.
[CI configuration](.github/workflows/ci.yml)

## How the project is built

- `plainc/` and `engc.py`: the reference compiler and interpreter, in Python. Changes start here.
- `compiler-rs/`: the `plain` command, in Rust. It must give byte-for-byte the same Core IR, LLVM IR,
  messages, `explain`, `fmt` and lock files as the reference.
- `runtime/`: the C runtime both compilers link against.
- `lexicon.json`: every phrase of the language and the keyword it means.
- `SPEC.md`: the reference. If the compilers and the spec disagree, that is a bug.
- `AGENTS.md`: how an AI agent should write Plain. Its examples are tests.

## Changing the language

Every change to the language must keep one promise. A sentence has exactly one meaning, and that
meaning stays the same within an edition.

1. Make the change in `plainc/` (parser, types, interpreter, LLVM) and add tests in `tests/test_engc.py`:
   what the program prints in the interpreter and in a native binary, and the errors a wrong program
   gets.
2. Make the same change in `compiler-rs/`. The `RustCompiler` tests compare both compilers on every
   example and on every program in `BAD_PROGRAMS`; add your wrong programs there.
3. Add an example to `examples/` with a `.expected` file if the feature is new, and describe it in
   `SPEC.md` (and in `AGENTS.md` if an agent would use it).
4. Run everything: `python3 -m unittest discover tests`.

A new phrase must not make any existing sentence read differently and must never be the only way to
say something ambiguous. If two readings are possible, the compiler must report both; it never picks
one.

## Editions

The meaning of words is frozen per edition (`editions/2026.json`; see SPEC section 13). Within an
edition you may add phrases that change no existing program. Changing or removing a phrase, or changing
articles, number words, contractions, symbols or currencies, belongs in the next edition.

## Style

- Messages to the programmer are plain English, say what is wrong, and when possible show how to write
  it instead.
- Keep both compilers dependency-light: Rust uses only `serde_json` and `indexmap`; Python uses only the
  standard library.

## License

By contributing you agree that your work is licensed under the MIT license and the Apache License 2.0,
as the rest of the project.
