# Incremental checker/compiler preview acceptance

See [Incremental preview](../../INCREMENTAL-PREVIEW.md) for the public commands,
eligibility, fallback and cache trust requirements.

Run on Linux with stock Clang, LLD and Boehm GC, using a Rust binary built with
the same checkout's locked Cargo dependencies:

```sh
python3 bench/partition_build_check/check_public.py /path/to/plain
python3 bench/partition_build_check/check_rust_stock.py /path/to/plain
python3 bench/partition_build_check/run.py
cargo test --offline --locked --manifest-path compiler-rs/Cargo.toml incremental_ -- --nocapture
```

The public test launches fresh processes. It measures actual checker work
and native object compilation by counts, not timings: 4/0/1/2 independently
checked function bodies and 5/0/1/3 native objects. It also compares exact warm
executables, proves checked-cache corruption fallback, and exercises the ordinary
checker and runtime preview conflict gates. The additional stock comparison and
Python instrumented build observe the same stable behavior using standard tools.
