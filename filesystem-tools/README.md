# Extended filesystem functions (08.09)

This optional repository library uses Plain's existing Python FFI. It requires a POSIX host
with directory-descriptor support and Python 3.9 or later, with this directory on PYTHONPATH
for the interpreter and for any native executable. It works with either public compiler.

```plain
use "filesystem-functions.eng".
say the filesystem result for "walk" in "workspace" with "" and "".
say the filesystem result for "replace" in "workspace" with "incoming.bin" and "original.bin".
```

The function arguments are action, root, source and destination. Operations report ordinary
catchable Python errors. No environment variable grants access to any directory; the Plain
caller explicitly chooses its local root. Administrative application code should use a fixed
trusted root, not a user-submitted root.

| Action | Inputs relative to root and result |
|---|---|
| join | Two nonempty relative paths. Returns one slash-separated path; no filesystem access and root is ignored. |
| walk | A directory (empty text means root); destination is unused. Returns JSON text containing up to 10,000 entries sorted depth-first by name. Each entry has a relative path, kind, bytes (only regular files), and modified time in UTC. Links are listed but not followed. |
| metadata | A named entry; destination is unused. Returns JSON text with kind, bytes and modified time. A link describes the link itself. |
| copy | Existing regular file and new name. Copies bytes and exclusively creates the destination after the staging file is synced and closed. |
| move | Existing regular file and new name on the same filesystem. Moves the entry; an existing destination is refused. |
| replace | Existing regular source and existing regular destination. Returns `ok` after one same-directory rename atomically publishes the complete staged bytes. The source remains. |

Only ordinary relative named slots are accepted: no absolute paths, empty components,
`.`, `..`, or NUL. Paths have at most 64 components. All directory slots are opened without
following symbolic links; each must be owned by the effective caller and not writable by group
or others. The caller must also control the root's ancestors and keep the source, destination and
directory slots stable: no uncoordinated writers, including other processes with the same UID.
These constraints are the scope of the guarantee, not a claim to sandbox adversarial paths or
concurrent actors. Use a dedicated private working directory.

Writes operate on raw bytes. The staging file is made exclusively in the destination directory
and written in blocks, checked for progress, synced and closed before publication. An error in
write, sync, close or rename before publication preserves the original destination bytes. A failed
operation normally removes staging files; abrupt process death or an independent cleanup failure can
leave a staging file. Replacements publish a new file with private permissions (0600, subject to
umask), not the old inode, permissions, ownership, timestamps or extended attributes. The library
does not claim post-crash persistence of the directory entry or guarantee support on network filesystems.

Verification from the repository root:

```sh
python -m unittest discover -s filesystem-tools
cargo build --release --manifest-path compiler-rs/Cargo.toml
python filesystem-tools/verify_modes.py compiler-rs/target/release/plain
```

The verifier generates ordinary nested names with spaces and Unicode from ASCII escapes,
checks actual binary contents, and injects a kernel file-size limit in isolated processes
so staging can begin but a write fails before replacement. The original binary bytes and
absence of staging files are checked without substituting a fake filesystem.
