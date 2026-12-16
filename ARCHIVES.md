# ZIP, TAR and GZIP on Linux

Plain's reserved archive worker uses Python 3.9+ and its standard
`zipfile`, `tarfile` and `gzip` modules. The interpreter and both native
compilers use the same worker. Use the existing typed Python function
declaration, with a name from this table after `_plain_std_archive.`.
No separate Python module, archive program, registry lock, or import
from the working directory is needed.

| Name | Arguments | Result |
| --- | --- | --- |
| `zip_create`, `tar_create` | Text input root, List of Text named files, Text new archive | Sorted List of Text member names |
| `zip_names`, `tar_names` | Text archive path | Sorted List of Text member names |
| `zip_extract`, `tar_extract` | Text archive path, Text new directory, Int maximum total uncompressed bytes | Sorted List of Text member names |
| `gzip_compress` | Text input file, Text new GZIP file | Int input bytes processed |
| `gzip_decompress` | Text GZIP path, Text new output file, Int maximum uncompressed bytes | Int output bytes |

See the authored example [archive_roundtrip.eng](examples/archive_roundtrip.eng)
for the declarations. TAR means an uncompressed TAR; use GZIP separately.
Packing takes explicitly named regular files, not a glob or a directory
walk. Relative names may include ordinary subdirectories. Files and
directories are the only extracted types; links, device entries, sparse
TARs, encrypted ZIP entries, invalid names and duplicate/conflicting names
are rejected. Owner, permission and timestamp metadata are not restored.
Operations cap input archive size at 64 MiB, packed file bytes at 32 MiB
total, and archives at 4096 names. An extraction limit counts the sum of
regular output file bytes (not metadata). Exactly the limit, including
zero for empty output, is allowed. A larger result fails with
`Archive output limit exceeded.`. GZIP streams, including concatenated
members, share one limit.

The output target must not already exist. Supply a trusted input
directory and a stable, existing destination parent; do not let other
local processes modify those paths during the operation. Extraction
creates only validated children of a private sibling staging directory.
Publication is atomic and never replaces an existing entry; I/O, invalid
archive or limit failure removes staging without touching an existing
output. This is not a disk-space reservation or crash-durable fsync
protocol. Linux directory publication requires the no-replace rename
primitive on the output filesystem. An archive error uses the stock
`python` error kind and can be caught by ordinary Plain error handling.

Run `python3 tests/archive_std_native.py --rust PATH/TO/plain` to verify
both compilers and the interpreter with real files, exact names and
SHA-256, fixed limits, malformed inputs, and unchanged existing outputs.
