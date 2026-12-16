# Incremental compilation preview

The Linux reference and Rust CLIs support explicit opt-in for the 2026 vocabulary:

```sh
mkdir -m 700 "$HOME/.plain-incremental"
export PLAIN_OBJECT_CACHE="$HOME/.plain-incremental"
plain check app.eng --incremental
plain build app.eng --incremental -o app
```

Use `python3 engc.py` in place of `plain` for the reference compiler.
The cache directory must exist, be absolute and canonical, owned by the
invoking user, and accessible only by that user. It is a trusted directory,
not a way to import results from another compiler or user.

The closed checking subset is an acyclic graph of parameterless functions
returning one literal or forwarding one resolved call. Entry code may print
literals or direct call results, but cannot constrain a provider through
arithmetic, mutable state, contextual conversion, generic parameters,
foreign code or instrumentation. Full parsing and import/alias checks still
run. Unsupported source and incompatible modes retain ordinary checking and
building. The native split supports Int/Text functions and direct Print only;
e.g. a Bool result may use the checked cache but fall back for the build.

For the supported graph, the compiler solves affected closed results
independently. Keys record stable authored signature/location, source
fingerprint, and resolved imported interface. A body edit invalidates its
own provider; a return type change additionally invalidates callers.
Compiler/source-versioned, checksummed, bounded solved-result records contain
types only (not ASTs or solver closures). Incremental selection is
incompatible with the scalar, nested-cancel, channel, task-deadline, HTTP and
parallel-debug previews; combining them is rejected before compiling. Untoggled commands
for those previews retain their existing paths. The benchmark strips the cache
environment and never adds the incremental option.

Each build links afresh from
bounded, checksum-verified object slots and the ordinary runtime; object
keys also cover exact emitted IR, import/export ABI, native tool identity,
flags, platform and runtime objects. The ordinary ABI and IR are unchanged.

Use a different cache directory for unrelated projects to avoid replacing
each other's fixed slots. Untagged results and diagnostics are ordinary
compiler output; the preview adds cache counters/fallback notes to stderr.
This is not general module/constraint caching: unsupported contextual
inference, cyclic declarations, aliases involving package templates, runtime
effects or custom kinds use the ordinary checker.
