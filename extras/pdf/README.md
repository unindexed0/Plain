# PDF tables from Plain

This local, opt-in standard-library adapter uses the existing Python function
interface. It does not add a runtime dependency to programs that do not use it.
Tested on Linux with CPython, ReportLab 4.4.10 and Pillow 13.0.0. Supply a
TrueType font whose license allows embedding. A plain font with the needed
glyphs is sufficient for Cyrillic and Latin; no script shaping, bidirectional
layout, or font fallback is promised.

Run the [Dispatch invoice example](../../examples/apps/dispatch-invoice.eng)
from a directory containing a Dispatch SQLite snapshot. Use a trusted font,
a PNG logo, and an output path you can write:

```sh
export PYTHONPATH=/path/to/Plain/extras/pdf
export PLAIN_PYTHON=/path/to/python3
plain run /path/to/Plain/examples/apps/dispatch-invoice.eng invoice.pdf /path/to/font.ttf logo.png
```

Pass an empty string instead of the logo filename if no image is needed. The
export orders the actual Dispatch records by delivery reference and does not
modify the rows. Run it against an existing snapshot. For sensitive row
data, keep the local output private.

`plain_pdf.write_table` accepts a title, column captions, corresponding record
keys, a list of records, destination, font filename and logo filename. It
returns the destination text after replacing the old file. A failed validation
or PDF build preserves a prior PDF. The title and cells are printable text
(up to 180 characters) or integers. Each table has 1-6 columns and at most
10,000 rows. Headers recur on each page, rows remain whole and intact, and
long cells wrap within a column. The optional image is a single-frame PNG
up to 4 MiB and 2,000,000 pixels. A missing glyph or a cell that cannot fit
fails instead of drawing an unreadable substitute. The default page is A4.
An empty row list still produces a title and table header.

To run the repeatable acceptance test with the known DejaVu Sans font, build
the Rust compiler, enable the native toolchain, and run:

```sh
python extras/pdf/verify_dispatch.py --font /usr/share/fonts/truetype/dejavu/DejaVuSans.ttf
```

The test adds fictional Cyrillic orders to a temporary database initialized by
the real Dispatch app. It checks PDF extraction, font embedding, raster
rendering, pagination and row identity using Poppler, through the interpreter
and the two native compiler paths. No network resource is used.
