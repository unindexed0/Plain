# Plain for VS Code

Highlighting for `.eng` files, problems as you type, completion of the language's sentences and your own
names, and hovering over a sentence shows how the compiler read it.

Install: `npm install` in this folder, then `npx @vscode/vsce package` and install the `.vsix`
(Extensions → … → Install from VSIX). The language server is `plain lsp`; set `plain.server` to
`["/full/path/to/plain", "lsp"]` if `plain` is not on `PATH`. The grammar is made from `lexicon.json` by `tools/make_grammar.py`; other editors that read
TextMate grammars (Sublime Text, Zed, and Neovim through plugins) can use `syntaxes/plain.tmLanguage.json`.

The language server offers typed field names on assignment sentences with a simple receiver. It can resolve
a global or a local typed record in the current command. Selecting a field replaces only the prefix in
`set the contact n of delivery to "new".`, preserving the receiver and assigned value.

To reproduce in a clean profile, install the built VSIX into a new `--extensions-dir` and start VS Code
with that directory and a new `--user-data-dir`. Set `plain.server` to the tested Plain binary and `"lsp"`
as above. Open an `.eng` file with this text:

```plain
a parcel has a contact name (text) and a count (a number).
to prepare
  set delivery to a new parcel with contact name "old" and count 2.
  say "Ready. Set". set the contact n of delivery to "new value".
that's all.
```

Place the cursor immediately after `contact n`, trigger completion (Ctrl+Space by default), and select
`contact name`. The emoji, the rest of the first sentence, `of delivery`, and the assigned text remain in
place. This is also exercised through real LSP requests in `tests/test_assignment_field_completion.py`.

## Go to Definition

Start a clean VS Code profile, install only this extension, and configure
`plain.server` to the absolute path of the built Plain CLI followed by `lsp`.
Open `tests/lsp_definition/main.eng` from the repository. Put the cursor on
`points` or `bonus` in `points plus bonus for 3` and select **Go to Definition**
(F12). The target is the signature in `one module/score.eng`, not the
same-named signature in `other/score.eng`. The separate `decoy` invocation
jumps to that other module. Also try `tracking code`, `sample` and
`ping dispatch alerts` for local definitions. Changing `points` to an unknown
word reports a problem and does not invent a destination.

The server reports UTF-16 locations from checked references. Save imported
files before navigating: if an open import differs from the saved source,
navigation does not guess at positions in the unsaved version. Ordinary
explicit variable and parameter references, named fields such as
`the tracking code of sample`, and statically resolved commands/functions
have a location when their authored definition can be identified uniquely.
Implicit names, dynamic dispatch, generated definitions and unsupported
binding forms may give no location. The protocol test can run without VS
Code or an editor account:

```sh
PLAIN_BIN="$PWD/compiler-rs/target/release/plain" python3 -m unittest discover -s tests -p test_lsp_definition.py
```

## Precise diagnostics

With the language server attached, try `say "A". sya "B".`. Only the
misspelled word is underlined. A continued sentence highlights its physical
source line, not the beginning of the sentence. LSP positions use UTF-16.

## Find All References

Open one project folder in a clean profile with the Plain extension and matching
`plain lsp` enabled. Place the cursor on a checked reference or its declaration
and choose **Find All References** (Shift+F12). Plain compares resolved authored
symbols rather than text. Unsaved changes to existing files are used, comments
and strings do not count, and closing a buffer removes its unsaved changes.
Deleted files are not included, even if their buffers remain open.

The server uses the single workspace root supplied by the editor as
`rootUri`. It checks a fresh workspace snapshot on each request. It skips
hidden directories, dependency caches, symbolic links, and files that do not
check. The preview limits a workspace to 256 sources and 512 directories,
and indexes source files at most 1 MiB each. It does not index new unsaved
files without an on-disk entry, dynamic calls, or package cache files.

For a uniquely located single-word field typo in a read, the server can suggest a
Quick Fix labelled with the old and new spelling. Review the proposed replacement
before selecting it. The action only edits that word and carries the document
version so a compatible editor rejects it if the buffer has changed. No field
action is offered for an unversioned buffer or version zero (some clients treat
zero as unchecked); a subsequent positive-version edit enables the action.

### Rename a project-local function

With the same project-folder setup, invoke **Rename Symbol** (F2) on the
first word of an ordinary `to find NAME` prefix function or its checked use.
Enter one new lowercase ASCII word. Plain checks the entire candidate
workspace before returning any edits; it does not write files. If the word
already occurs in code, or the edited project would no longer check or resolve
the same uses, the editor receives an explicit refusal without edits.
Strings and comments are unchanged. Unsaved buffers are checked as written.

This preview is deliberately conservative: it requires ordinary local imports
and a uniquely referenced function. It does not rename import aliases,
packages, fields, dynamically dispatched functions or other binding forms.
Existing alias navigation and references remain available.
