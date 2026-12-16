# Confirm an automatic import

In a clean VS Code profile with the Plain extension pointed at the built `plain` server,
open a saved `.eng` file. Put the cursor **inside** the word of an unresolved call on the
first error line and open Quick Fix. For example, in the same directory as the fixture
`nearby.eng` in `tests/lsp_auto_imports`, open `main.eng` and place the cursor in `score`.
The action **Import score from nearby.eng** inserts `use "nearby.eng" only score.` only
when you choose it. With the fixture's package installed as well, the menu also offers
**Import score from scorebook 1.0.0 (installed package)**; the edit pins the installed version.
Run `plain check main.eng`, then `plain run main.eng`: the local and package choices
produce `@@ 42` and `@@ 43` respectively. Reopen Quick Fix after applying: no second import
is offered for the now-resolved call.

The server considers explicitly exported ASCII first words in same-directory modules and
checksum-verified, named cached packages in this document's adjacent `plain.lock`.
It checks each proposed edit in memory and confirms the selected source using definition
resolution. It never downloads or changes any file, including the lock. Candidate source
files with unsaved changes are not used. Unlisted helpers, stale package bytes, unopened
documents, incomplete expressions, and unrelated errors can leave no suggestion. The client
must support versioned document edits. Local modules retain their existing prefix-function
rules; installed packages can also export ordinary commands.

Reproduce both options with a synthetic installed lock and no registry connection:
```sh
PLAIN_BIN="$PWD/compiler-rs/target/release/plain" \
  python3 -m unittest discover -s tests -p test_lsp_auto_imports.py -v
```
The test uses actual LSP messages and applies one returned edit as an editor would.
