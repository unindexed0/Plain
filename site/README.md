# The site and the playground

```bash
cargo build --release --manifest-path compiler-rs/Cargo.toml
python3 tools/playground.py --port 8000
```

Then open http://localhost:8000/. The site has:

- `/`: what Plain is, with the fitness app as the example (its screenshots are in `site/pictures/`);
- `/playground`: write a program, then **Run**, **Check** (every problem, each with its line) or **Explain** (how
  each sentence was read); examples from `examples/`, text for the program's questions, and a link that holds the
  program;
- `/guide` and `/spec`: `AGENTS.md` and `SPEC.md` as pages; every `plain` example in the guide that is not a site or
  an app has a **Try it** button (those answer visitors, which a program in the browser can't do).

## How a program runs

1. The page sends the program to `POST /api/compile` (`{"source": …, "action": "check" | "explain" | "build"}`).
2. The server only checks and compiles: `plain build program.eng --target wasm` in an empty temporary folder.
3. The page runs the WebAssembly in a Web Worker with `site/runner.js`, a small WASI: what the program prints goes
   to the page, what it asks for is read from the text box, and the clock and random numbers work. It has no
   network and no files, except the time zone files, which it reads from the site (`/zoneinfo/…`). A program that
   runs longer than 10 seconds, or that the visitor stops, is ended by ending the worker.

So nothing a visitor writes runs on the server. The server refuses programs that `use` other files (they would
read files of the server), programs longer than 100,000 letters, and more than 2 compilations at a time; one
compilation may take 60 seconds. What WebAssembly programs can't do (the network, sites, databases, Python, C
libraries, running programs) is refused by the compiler with the reason (SPEC section 12.1).

## Putting it online

The server is `tools/playground.py` (Python 3, no packages). The machine needs what building for WebAssembly
needs: clang, lld and wasi-libc (`apt install clang lld wasi-libc`), and the time zone files (`tzdata`). Put it
behind a reverse proxy for HTTPS (nginx, Caddy). It has been run and tested on Linux, in a container, and with
Chromium; it is not online anywhere yet.


The starter-package catalog is a separate static build, with no playground or
server dependency. See [registry catalog instructions](../registry/README.md#static-catalog).

The [versioned documentation](VERSIONED-DOCS.md) has its own static build.
Its verified examples are published with the corresponding version pages.
