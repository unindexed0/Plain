# Offline Unicode table intermediate (01.11 prerequisite)

Run `python3 tools/unicode_tables.py UCD_ROOT tools/unicode16-pins.json new-tables.json`.
This tool never downloads anything. Inputs are Unicode 16.0.0 only. Supply
the following paths relative to UCD_ROOT, with the applicable unmodified
Unicode data copyright and license notice as LICENSE.txt:

- UnicodeData.txt
- SpecialCasing.txt
- DerivedNormalizationProps.txt
- DerivedCoreProperties.txt
- auxiliary/GraphemeBreakProperty.txt
- emoji/emoji-data.txt
- LICENSE.txt

The input manifest is a JSON object with "version": "16.0.0"
and "sha256": an object mapping each of those seven relative paths to a
lowercase SHA-256 hex digest of the original bytes. Do not generate pins from
an untrusted directory. Hashes bind headerless files such as UnicodeData.txt;
structural checks alone cannot establish provenance, completeness, or licensing.
The generator preserves the supplied license in the output. Verify the notice
before redistribution and retain it in any derived packages. The six
Unicode data inputs and both test files match the supplied Unicode 16.0.0
UCD.zip (SHA-256 c86dd81f2b14a43b0cc064aa5f89aa7241386801e35c59c7984e579832634eb2).
The Unicode License v3 notice is a separate pinned input, not an archive
member. Its full text is preserved in plainc/unicode16.json; it can be
recovered byte-for-byte by UTF-8 encoding the JSON license field without
adding a newline. The archive and conformance files are not bundled.

Schema 1 is deterministic ASCII JSON. All code points are decimal integers.
The source manifest and license accompany these arrays:

- ccc: [code point, nonzero canonical combining class]; otherwise zero.
- decompose: [code point, direct canonical sequence]. Ignore compatibility tags.
- compose: [first, second, composite] without full composition exclusions.
- lower and upper: [code point, sequence], identity if absent. Locale-neutral
  full mappings only, not case folding. conditional entries are
  [code point, context, lowercase sequence, uppercase sequence].
- properties: inclusive [start, end] for boolean properties (default false),
  [start, end, value] for GCB (default Other) and InCB (default None).

The Python reference in plainc/unicode16.py loads this JSON without
using host Unicode tables. Run the fast offline tests with:

    python3 -m unittest discover -s tests -p 'test_unicode*.py'

For conformance, supply NormalizationTest.txt and auxiliary/GraphemeBreakTest.txt
from the pinned UCD.zip. Run:

    python3 tools/check_unicode16.py UCD_ROOT

The checker validates both file hashes, all five NFC columns of every listed
normalization row, and all listed grapheme boundaries. It does not check
unlisted code points or exhaustively test case mappings. This reference adds
no Plain syntax and does not alter legacy text comparisons or account keys.
Native implementation and language-level parity are separate work.
