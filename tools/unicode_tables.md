# Offline Unicode table intermediate (01.11 prerequisite)

Run `python3 tools/unicode_tables.py UCD_ROOT trusted-pins.json new-tables.json`.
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

The independently reviewed manifest is a JSON object with "version": "16.0.0"
and "sha256": an object mapping each of those seven relative paths to a
lowercase SHA-256 hex digest of the original bytes. Do not generate pins from
an untrusted directory. Hashes bind headerless files such as UnicodeData.txt;
structural checks alone cannot establish provenance, completeness, or licensing.
The generator preserves the supplied license in the output. Verify the notice
before redistribution and retain it in any derived packages. No upstream data,
pins or license are bundled here. Tests use an invented miniature dataset.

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

This is not a runtime implementation. Still needed: verification against genuine
pinned inputs, compact Python/C emitters and Rust embedding, recursive canonical
decomposition, ordering, blocked recomposition and algorithmic Hangul, Final_Sigma
context using Cased and Case_Ignorable, extended grapheme break rules including
Indic conjuncts, emoji ZWJ and regional indicators, Unicode conformance tests,
language surfaces and cross-backend acceptance. Do not change legacy text keys.

Run `python3 -m unittest discover -s tests -p test_unicode_tables.py`.
