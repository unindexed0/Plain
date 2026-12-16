"""Opt-in PDF tables through Plain's Python-function interface."""
from io import BytesIO
from pathlib import Path
import os
import tempfile
from xml.sax.saxutils import escape

from PIL import Image as Raster
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Image, LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle


def write_table(title, headers, keys, rows, destination, font_path, logo_path):
    """Write a paginated table; return its supplied destination on success."""
    columns = len(headers)
    if not 1 <= columns <= 6 or len(keys) != columns or len(set(keys)) != columns:
        raise ValueError("Use one to six columns with distinct keys.")
    if not 0 <= len(rows) <= 10000:
        raise ValueError("A PDF table can hold at most 10000 rows.")
    if any(not isinstance(row, dict) or any(key not in row for key in keys) for row in rows):
        raise ValueError("Every PDF row must have all of the requested keys.")
    if Path(font_path).stat().st_size > 16 * 1024 * 1024:
        raise ValueError("The TrueType font is too large.")
    face = TTFont("PlainPDF-Table", font_path)
    pdfmetrics.registerFont(face)
    glyphs = face.face.charToGlyph
    normal = ParagraphStyle("Cell", fontName=face.fontName, fontSize=10, leading=13,
                            splitLongWords=True, allowWidows=False, allowOrphans=False)
    heading = ParagraphStyle("Title", parent=normal, fontSize=16, leading=20)

    def para(value, style=normal):
        if isinstance(value, int) and not isinstance(value, bool):
            value = str(value)
        if (not isinstance(value, str) or len(value) > 180
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)):
            raise ValueError("PDF cells need whole numbers or at most 180 printable characters.")
        if any(not glyphs.get(ord(ch)) for ch in value):
            raise ValueError("The embedded font does not cover every character in the document.")
        return Paragraph(escape(value), style)

    body = [para(title, heading), Spacer(1, 10)]
    if logo_path:
        with open(logo_path, "rb") as f:
            raw = f.read(4 * 1024 * 1024 + 1)
        if len(raw) > 4 * 1024 * 1024:
            raise ValueError("The PNG logo is too large.")
        with Raster.open(BytesIO(raw), formats=["PNG"]) as image:
            w, h = image.size
            if w * h > 2_000_000 or getattr(image, "n_frames", 1) != 1:
                raise ValueError("Use a single PNG frame of at most 2000000 pixels.")
            image.load()
            thumbnail = BytesIO()
            image.convert("RGB").save(thumbnail, format="PNG")
        thumbnail.seek(0)
        scale = min(72 / w, 48 / h)
        body.extend([Image(thumbnail, width=w * scale, height=h * scale, hAlign="LEFT"), Spacer(1, 10)])

    cells = [[para(label) for label in headers]]
    cells.extend([para(row[key]) for key in keys] for row in rows)
    table = LongTable(cells, colWidths=[(A4[0] - 84) / columns] * columns,
                      repeatRows=1, splitByRow=1, splitInRow=0)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#d6e4f0")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f5f7fa")]),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LINEBELOW", (0, 0), (-1, 0), 0.5, colors.HexColor("#40536b")),
    ]))
    body.append(table)
    path = Path(destination)
    if path.suffix.lower() != ".pdf":
        raise ValueError("The output filename must end with .pdf.")
    # Rendering or validation failure must not truncate a prior invoice.
    fd, scratch = tempfile.mkstemp(dir=path.parent, prefix=".plain-pdf-")
    os.close(fd)
    try:
        SimpleDocTemplate(scratch, pagesize=A4, leftMargin=36, rightMargin=36,
                          topMargin=36, bottomMargin=36, title=title).build(body)
        os.replace(scratch, path)
    finally:
        Path(scratch).unlink(missing_ok=True)
    return destination
