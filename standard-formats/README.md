# XML, YAML and TOML (08.05)

An optional repository library, implemented with the existing portable Python function ABI. No
new syntax, bundled third-party code, remote package fetch, or compiler dependency is needed.
Use Python 3.11 or later. For YAML, install the dependency in requirements.txt in the same Python
environment used by Plain. Set PYTHONPATH to this directory, including when launching a native
executable or service. Use PLAIN_PYTHON to select that Python interpreter when needed; XML and TOML
use only Python's standard library.

From a program next to format-functions.eng:

```plain
use "format-functions.eng".
read the file "settings.toml" into source.
set tree to the parsed structure of source in "toml" from "settings.toml".
say the text at the path "service.name" in tree.
write (the formatted document of tree in "toml" for "saved.toml") to the file "saved.toml".
```

The library accepts document text and a diagnostic filename; it does not access files or networks
itself. Read files with Plain and pass the matching filename; use a safe application-owned label for
submitted text. Pass the returned JSON text to standard Plain path reads, or decode it into an
authored Plain kind when the shape is known. Pass JSON text back to generate a document. Input and
generated document text is capped at 1,000,000 UTF-8 bytes. The mapping is structural, not a promise
about comments, indentation or byte-for-byte formatting.

| Format | Plain-facing representation and limits |
| --- | --- |
| XML | Object with `name` (text), `attributes` (object of text values), and ordered `children` (text and nested objects). Mixed content and repeated child names remain in sequence. Attribute insertion order is preserved. XML names are lexical, including prefixes and namespace declaration attributes; no namespace expansion. No DTDs. Comments, processing instructions, CDATA spelling, and text outside the document element are not retained. |
| YAML | Safe-loader subset: string-keyed mappings with unique keys, arrays, text, signed 64-bit whole numbers, finite decimals, yes/no and null. Uses the safe loader's historical implicit scalar rules; quote plain words such as `on` to force text. Dates, tags, anchors, aliases, merges and multiple documents are not supported. |
| TOML | A top-level table with string keys, nested tables, arrays, text, signed 64-bit whole numbers, finite decimals and yes/no. Date/time values and null are unsupported. Writes may use inline tables rather than table headers. |

Malformed source text raises an ordinary catchable Python error including the supplied filename,
one-based line and one-based position. Underspecified write models and unsupported whole-document
values use position 1:1 if no source position is available. The app can catch the error and decide
what to display. Output is reparsed before being returned to verify the structure did not change.
Content is not decoded with unsafe YAML constructors or external XML entity resolution. Structural
depth, token and node limits are documented in the helper; an HTTP service should still cap request
and process load before calling any subprocess.

Executable examples:
- roundtrip.eng reads the three reference.* files and writes roundtrip.* in the current directory.
  Run it from a temporary directory containing copies of the inputs.
- diagnostics.eng catches and prints three malformed-source reports from broken.*.
- site.eng exercises the same library under fixed allowlisted loopback GET routes; use only the
  shipped fixtures for this example.

From the repository root, verify with:
```sh
python -m unittest discover -s standard-formats
cargo build --release --manifest-path compiler-rs/Cargo.toml
python standard-formats/verify_modes.py compiler-rs/target/release/plain
```
