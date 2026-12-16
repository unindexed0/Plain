"""Bounded .xlsx bridge for Plain's existing Python-function interface."""
import ast
import io
from datetime import date, datetime, time
import json
import math
import os
from pathlib import Path
import re
import tempfile
from zipfile import ZipFile
from xml.etree import ElementTree as ET

MAX_FILE = 16 << 20
SHEETS, ROWS, COLS, CELLS = 16, 2048, 64, 32768
COORD = re.compile(r"([A-Z]{1,2})([1-9][0-9]{0,3})")
NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
FIRST_DATE = date(1900, 3, 1)


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate workbook JSON member.")
        result[key] = value
    return result


def _number(value):
    if (type(value) not in (int, float) or abs(value) > 999999999999999 or not math.isfinite(value)
            or float(format(value, ".15g")) != value):
        raise ValueError("Expected a finite Excel number within 15 significant digits.")
    return value


def _formula(value):
    # Write only local scalar arithmetic; no functions, cross-sheet links, or DDE.
    if not isinstance(value, str) or not re.fullmatch(r"=[A-Z0-9 .+*/()-]{1,120}", value):
        raise ValueError("Expected a local arithmetic formula.")
    if "**" in value or "//" in value or re.search(r"(?<![A-Z0-9])0[BOX][0-9A-F]", value):
        raise ValueError("Unsupported operator.")
    try:
        nodes = ast.walk(ast.parse(value[1:].strip(), mode="eval"))
        for node in nodes:
            if isinstance(node, ast.Name):
                _coord(node.id)
            elif isinstance(node, ast.Constant):
                _number(node.value)
            elif not isinstance(node, (ast.Expression,ast.BinOp,ast.UnaryOp,ast.Load,ast.Add,ast.Sub,ast.Mult,ast.Div,ast.UAdd,ast.USub)):
                raise ValueError("Unsupported formula.")
    except SyntaxError:
        raise ValueError("Malformed arithmetic formula.") from None
    return value


def _coord(value):
    found = COORD.fullmatch(value) if isinstance(value,str) else None
    if not found:
        raise ValueError("Expected an uppercase cell address within A1:BL2048.")
    col = 0
    for char in found[1]:
        col = col*26 + ord(char)-64
    row = int(found[2])
    if col>COLS or row>ROWS:
        raise ValueError("Cell address is outside A1:BL2048.")
    return row,col


def _path(filename):
    p = Path(filename)
    if p.suffix.lower() != ".xlsx":
        raise ValueError("Expected an .xlsx filename.")
    return p


def _value(kind,value):
    if kind == "number":
        return _number(value)
    if kind == "text" and type(value) is str and 0 < len(value) <= 32767:
        if any(not (c in "\t\n\r" or 0x20<=ord(c)<=0xd7ff or 0xe000<=ord(c)<=0xfffd or ord(c)>=0x10000) for c in value):
            raise ValueError("Text contains an unsupported XML character.")
        return value
    if kind == "date" and isinstance(value,str) and re.fullmatch(r"\d{4}-\d\d-\d\d",value):
        result=date.fromisoformat(value)
        if result>=FIRST_DATE:
            return result
    if kind == "formula":
        return _formula(value)
    raise ValueError("Expected text, number, date or formula with a matching value.")


def write(filename, data):
    """Write an explicit typed workbook, replacing the destination only on success."""
    from xlsxwriter import Workbook
    p = _path(filename)
    if not isinstance(data,str) or len(data.encode())>MAX_FILE:
        raise ValueError("Workbook JSON is too large.")
    sheets = json.loads(data,object_pairs_hook=_pairs)
    if type(sheets) is not list or not 1<=len(sheets)<=SHEETS:
        raise ValueError("Expected 1 to 16 sheets.")
    names=set()
    total=0
    prepared=[]
    for sheet in sheets:
        if type(sheet) is not dict or set(sheet)!={"name","cells"} or type(sheet["cells"]) is not dict:
            raise ValueError("Each sheet needs a name and a cell map.")
        name=sheet["name"]
        if type(name) is not str or not re.fullmatch(r"[A-Za-z0-9_ -]{1,31}",name) or not name.strip() or name.lower() in names or name.lower()=="history":
            raise ValueError("Expected a unique 1-31 character basic sheet name.")
        names.add(name.lower())
        total+=len(sheet["cells"])
        if total>CELLS:
            raise ValueError("Too many populated cells.")
        cells=[]
        for addr,value in sheet["cells"].items():
            if type(value) is not dict or set(value)!={"kind","value"}:
                raise ValueError("A cell needs an explicit kind and value. Omit blank cells.")
            r,c=_coord(addr)
            kind=value["kind"]
            cells.append((r-1,c-1,kind,_value(kind,value["value"])))
        prepared.append((name,cells))
    fd,tmp=tempfile.mkstemp(prefix=".plain-excel-",suffix=".xlsx",dir=p.parent)
    os.close(fd)
    try:
        with Workbook(tmp,{"strings_to_urls":False,"strings_to_formulas":False}) as book:
            fmt=book.add_format({"num_format":"yyyy-mm-dd"})
            for name,cells in prepared:
                sheet=book.add_worksheet(name)
                for r,c,kind,value in cells:
                    if kind=="date":
                        rc=sheet.write_datetime(r,c,value,fmt)
                    elif kind=="formula":
                        rc=sheet.write_formula(r,c,value,None,"")
                    else:
                        rc=(sheet.write_string if kind=="text" else sheet.write_number)(r,c,value)
                    if rc:
                        raise ValueError("Excel writer rejected a cell.")
        if os.stat(tmp).st_size>MAX_FILE:
            raise ValueError("Workbook file is too large.")
        os.replace(tmp,p)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return str(p)


def _inspect(f):
    with ZipFile(f) as bundle:
        parts=bundle.infolist()
        if len(parts)>128 or sum(x.file_size for x in parts)>32<<20:
            raise ValueError("Workbook archive is too large.")
        seen=set()
        for part in parts:
            name=part.filename.casefold()
            if (name in seen or not re.fullmatch(r"[a-z0-9_. /\[\]-]+",name)
                    or any(s in ("",".","..") for s in name.split("/"))
                    or part.flag_bits & 1 or part.file_size>MAX_FILE
                    or not name.endswith((".xml",".rels")) or "externallink" in name or "macro" in name):
                raise ValueError("Unsupported workbook archive part.")
            seen.add(name)
            raw=bundle.read(part)
            xml=raw.decode("utf-8-sig")
            if "\0" in xml or "<!DOCTYPE" in xml or "<!ENTITY" in xml:
                raise ValueError("Unsafe workbook XML declaration.")
            tree=ET.fromstring(xml)
            if any(x.get("TargetMode","").lower()=="external" for x in tree
                   if x.tag.endswith("}Relationship")):
                raise ValueError("External workbook relationships are unsupported.")
            # Validate the cell records by namespace, not by ZIP path:
            # an internal relationship need not use the default sheet filename.
            if tree.tag == NS+"worksheet" or next(tree.iter(NS+"row"),None) is not None or next(tree.iter(NS+"c"),None) is not None:
                if tree.find(NS+"mergeCells") is not None:
                    raise ValueError("Merged cells are unsupported.")
                for row in tree.iter(NS+"row"):
                    if not 1<=int(row.get("r","0"))<=ROWS:
                        raise ValueError("Worksheet exceeds the row limit.")
                positions=set()
                for cell in tree.iter(NS+"c"):
                    addr=cell.get("r")
                    _coord(addr)
                    if addr in positions:
                        raise ValueError("Duplicate worksheet cell.")
                    positions.add(addr)


def read(filename):
    """Return canonical typed JSON; blank cells are absent, and formulas unevaluated."""
    from openpyxl import load_workbook
    p=_path(filename)
    with p.open("rb") as source:
        snapshot=source.read(MAX_FILE+1)
    if len(snapshot)>MAX_FILE:
        raise ValueError("Workbook file is too large.")
    with io.BytesIO(snapshot) as f:
        _inspect(f)
        f.seek(0)
        book=load_workbook(f,read_only=True,data_only=False,keep_links=False)
        try:
            if not 1<=len(book.worksheets)<=SHEETS or len(book.worksheets)!=len(book.sheetnames):
                raise ValueError("Expected 1 to 16 ordinary worksheets.")
            output=[]
            total=0
            for sheet in book.worksheets:
                cells={}
                sheet.reset_dimensions()
                for row in sheet.iter_rows(max_row=ROWS,max_col=COLS):
                    for cell in row:
                        value=cell.value
                        if value is None:
                            continue
                        total+=1
                        if total>CELLS:
                            raise ValueError("Too many populated cells.")
                        if cell.data_type=="f" and type(value) is str:
                            kind="formula"
                        elif type(value) is datetime and value.time()==time() and value.date()>=FIRST_DATE:
                            kind,value="date",value.date().isoformat()
                        elif type(value) is date and value>=FIRST_DATE:
                            kind,value="date",value.isoformat()
                        elif type(value) in (int,float):
                            kind,value="number",_number(value)
                        elif type(value) is str and cell.data_type in ("s","inlineStr"):
                            kind="text"
                        else:
                            raise ValueError("Unsupported cell type or date/time.")
                        cells[cell.coordinate]={"kind":kind,"value":value}
                output.append({"name":sheet.title,"cells":cells})
            return json.dumps(output,ensure_ascii=False,separators=(",",":"))
        finally:
            book.close()
