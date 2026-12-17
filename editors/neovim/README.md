# Plain for Neovim

This native Neovim package detects `.eng` files, provides lightweight syntax highlighting,
and attaches the built-in LSP client to `plain lsp`. Use Neovim 0.10 or later and install
the Plain CLI on `PATH`. It does not require a plugin manager, a grammar download,
or a language server installer.

For the default Neovim profile on Linux/macOS, from the Plain repository root:

```sh
target="${XDG_DATA_HOME:-$HOME/.local/share}/nvim/site/pack/plain/start/plain"
mkdir -p "$target"
cp -R editors/neovim/plugin editors/neovim/ftplugin editors/neovim/syntax "$target/"
```

For a named or Windows profile, use `:echo stdpath('data')` and copy those folders under
`site/pack/plain/start/plain` in that profile. If Plain is not on `PATH`, set the full path
in your own `init.lua`, for example `vim.g.plain_lsp_executable = "/path/to/plain"`.
The package invokes the executable directly, without a shell. Normal files alone attach;
the nearest `plain.lock` or `.git` directory marker identifies a project, with the file's directory
as a fallback. No mapping or diagnostics settings in the profile are replaced.

## Try it

1. Open `tests/fixtures/editor_preview/dispatch.eng`; `:set filetype?` reports `plain`.
2. Put the cursor on the final `say` sentence and invoke `:lua vim.lsp.buf.hover()`.
   The hover shows how the compiler read that sentence.
3. On the fourth line, shorten `contact name` to `contact n` without saving.
   Request completion after the `n` in insert mode with `Ctrl-X Ctrl-O`. To see even one
   suggestion before inserting it, use `:set completeopt=menu,menuone,noselect`.
   Select `contact name`;
   the edit should leave `of delivery to "new".` intact. The error
   `Write it like: set age to 18.` should clear on repair.
4. Use `:lua vim.diagnostic.open_float()` to see a current error at the cursor.

Run the Linux clean-profile smoke with actual Neovim and the compiled CLI:

```sh
python3 tests/editor_neovim.py /absolute/path/to/nvim /absolute/path/to/plain
```

The smoke uses a new temporary XDG profile with only this package, opens the unchanged
fixture, reads the floating hover, requests and applies the typed completion through the
built-in LSP client, and checks the diagnostic appears and clears without saving.
The highlight groups are deliberately small, not a grammar or a substitute for parser diagnostics.
