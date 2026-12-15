# Plain for VS Code

Highlighting for `.eng` files, problems as you type, completion of the language's sentences and your own
names, and hovering over a sentence shows how the compiler read it.

Install: `npm install` in this folder, then `npx @vscode/vsce package` and install the `.vsix`
(Extensions → … → Install from VSIX). The language server is `plain lsp`; set `plain.server` to
`["/full/path/to/plain", "lsp"]` if `plain` is not on `PATH`. The grammar is made from `lexicon.json` by `tools/make_grammar.py`; other editors that read
TextMate grammars (Sublime Text, Zed, and Neovim through plugins) can use `syntaxes/plain.tmLanguage.json`.

The language server offers typed field names on top-level assignments with a
simple receiver, such as `set the contact n of delivery to "new".` with the cursor
after `contact n`. Selecting `contact name` replaces only the field prefix,
leaving the receiver and the assigned value in place.
