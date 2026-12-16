# Excel workbooks from Plain

The optional bridge uses openpyxl to read and XlsxWriter to write, through
Plain's existing Python-function interface. No grammar or bundled binaries are
added. Install both dependencies in the trusted Python environment used by
Plain. Add the repository's stdlib directory to PYTHONPATH; do not use an
untrusted working directory or a same-named untrusted Python module.

    set savebook to the Python function "plain_excel.write" taking text and text and giving back text.
    set openbook to the Python function "plain_excel.read" taking text and giving back text.

Write takes an .xlsx filename and a workbook JSON string. It validates the
whole workbook before writing, atomically replaces the file and returns the
filename. Read returns typed compact JSON. Failures are Plain errors of kind
"python".

A workbook is an ordered array of sheets with keys "name" and "cells". Each
sheet has a sparse map from uppercase cell addresses to records with keys
"kind" and "value". Kinds are text, number, date (ISO calendar date) and
formula (unevaluated text starting with =). Omit a blank cell; zero is an
explicit number. An identifier like 0012 or text beginning with = is still
text. The writer accepts local arithmetic with cell references, numeric
literals, parentheses and +, -, * and /. The reader can report other ordinary
formula strings as metadata; these are not necessarily writable. Neither
operation evaluates formulas; do not use the library as a sanitizer.

The profile supports 1-16 sheets, A1:BL2048, 32,768 populated cells, and at
most 16 MiB compressed or 32 MiB expanded data. Writing uses basic unique
sheet names of at most 31 characters. Numbers are finite within 15 significant
digits; calendar dates start at 1900-03-01. Empty strings, dates with times,
booleans, errors, merged cells, macros, external relationships and rich
workbook objects are outside the profile. Formatting and cached formula
results are not preserved except for the calendar-date cell format.

In an isolated working directory copy examples/xlsx/book.json, then run
plain run /path/to/examples/xlsx/book.eng. It creates report.xlsx and reads
it back. The separate examples/xlsx/read.eng reads that file again.
tests/xlsx_roundtrip.py uses both native compilers and optionally the installed
LibreOffice for independent-editor verification.
