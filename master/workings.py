"""The quarter's workings workbook: a template imported on Reference data, and the quarter's file written from it.

Import template (Reference data) keeps one workbook in data/workings (never in git: it may hold client
statements); each import replaces the one before. The Tracker's Import only reads a workbook, it keeps nothing.
Download template writes a copy of the template with:

  * the Dashboard table holding exactly the Tracker's platform × fund × group rows for the quarter picked
    (Fund, Quarter end, Platform, Group and Status typed in; Note blank; the formula columns written for every
    row from the table's own calculated-column formulas), and
  * the Rate_Card table holding the portal's rate card, no longer refreshed from the old master list workbook.

Everything else in the file is copied byte for byte. The file is edited at the XML level, not through openpyxl:
openpyxl would drop the Status drop-down and some colour rules (Excel 2010+ extensions) when saving. Excel works
the formulas out when the file is opened; save it there before importing it.
"""
import json
import posixpath
import re
import zipfile
from datetime import date, datetime
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape, unescape

from django.conf import settings
from django.utils import timezone

from .dashboard_import import LABEL, STATUS_IN, _norm

REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"


class WorkingsError(Exception):
    """The template can't be used (no Dashboard table, content below the table, ...)."""


# ---------------------------------------------------------------- where the template is kept

def _dir():
    return Path(getattr(settings, "WORKINGS_DIR", Path(settings.BASE_DIR) / "data" / "workings"))


def template_path():
    return _dir() / "template.xlsx"


def template_info():
    """What's kept: {"file", "saved", "facts"}, or None when there's no template yet."""
    meta = _dir() / "template.json"
    if not (meta.exists() and template_path().exists()):
        return None
    try:
        info = json.loads(meta.read_text(encoding="utf-8"))
        info["saved_at"] = datetime.fromisoformat(info["saved"])
        return info
    except (ValueError, KeyError):
        return None


def save_template(data, filename):
    """Keep `data` as the template, replacing the one kept. Raises WorkingsError if it can't be one."""
    facts = template_facts(data)
    d = _dir()
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / "template.xlsx.tmp"
    tmp.write_bytes(data)
    tmp.replace(template_path())
    (d / "template.json").write_text(json.dumps({
        "file": filename, "saved": timezone.now().isoformat(timespec="seconds"), "facts": facts}, indent=1),
        encoding="utf-8")


# ---------------------------------------------------------------- the xlsx package

class _Package:
    def __init__(self, data):
        try:
            z = zipfile.ZipFile(BytesIO(data))
        except zipfile.BadZipFile:
            raise WorkingsError("The template isn't an Excel workbook.")
        self.infos = z.infolist()
        self.parts = {i.filename: z.read(i.filename) for i in self.infos}
        self.removed = set()

    def text(self, name):
        return self.parts[name].decode("utf-8")

    def put(self, name, text):
        self.parts[name] = text.encode("utf-8")

    def drop(self, name):
        if name in self.parts:
            del self.parts[name]
            self.removed.add(name)

    def rels(self, part):
        """[(Id, Type, target part)] for a part."""
        folder, base = posixpath.split(part)
        rp = posixpath.join(folder, "_rels", base + ".rels")
        if rp not in self.parts:
            return []
        out = []
        for m in re.finditer(r"<Relationship\b[^>]*/>", self.text(rp)):
            a = dict(re.findall(r'(\w+)="([^"]*)"', m.group(0)))
            if a.get("TargetMode") == "External":
                continue
            target = a["Target"]
            target = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join(folder, target))
            out.append((a["Id"], a["Type"], target))
        return out

    def drop_rel(self, part, target):
        folder, base = posixpath.split(part)
        rp = posixpath.join(folder, "_rels", base + ".rels")
        if rp in self.parts:
            rel_target = posixpath.relpath(target, folder) if folder else target
            t = re.sub(r'<Relationship\b[^>]*Target="/?(?:' + re.escape(rel_target) + "|" + re.escape(target)
                       + r')"[^>]*/>', "", self.text(rp))
            self.put(rp, t)

    def drop_override(self, part):
        ct = "[Content_Types].xml"
        self.put(ct, re.sub(r'<Override\b[^>]*PartName="/' + re.escape(part) + r'"[^>]*/>', "", self.text(ct)))

    def save(self):
        out = BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            names = [i.filename for i in self.infos if i.filename in self.parts]
            names.sort(key=lambda n: n != "[Content_Types].xml")
            for n in names:
                z.writestr(n, self.parts[n])
        return out.getvalue()


def _col_num(col):
    n = 0
    for ch in col:
        n = n * 26 + ord(ch) - 64
    return n


def _col_name(n):
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _split_ref(ref):
    m = re.fullmatch(r"\$?([A-Z]+)\$?(\d+):\$?([A-Z]+)\$?(\d+)", ref)
    if not m:
        raise WorkingsError(f"Can't read the range {ref}.")
    return m.group(1), int(m.group(2)), m.group(3), int(m.group(4))


def _serial(d):
    return (d - date(1899, 12, 30)).days


def _attr(tag, name):
    m = re.search(r'\b' + name + r'="([^"]*)"', tag)
    return m.group(1) if m else None


class _Book:
    """The workbook's sheets and tables, found through the package's relationships."""

    def __init__(self, pkg):
        self.pkg = pkg
        wb = pkg.text("xl/workbook.xml")
        rels = {i: t for i, _, t in pkg.rels("xl/workbook.xml")}
        self.sheets = {}                                   # sheet name -> part
        self.sheet_index = {}                              # sheet name -> position (localSheetId)
        for n, m in enumerate(re.finditer(r"<sheet\b[^>]*/>", wb)):
            name = unescape(_attr(m.group(0), "name"), {"&quot;": '"', "&apos;": "'"})
            self.sheets[name] = rels.get(_attr(m.group(0), "r:id"))
            self.sheet_index[name] = n
        self.tables = {}                                   # table name -> {"part", "sheet", "ref", "xml"}
        for sname, spart in self.sheets.items():
            for _, typ, target in pkg.rels(spart):
                if typ == REL + "table" and target in pkg.parts:
                    x = pkg.text(target)
                    head = re.search(r"<table\b[^>]*>", x).group(0)
                    self.tables[_attr(head, "name")] = {"part": target, "sheet": sname, "sheet_part": spart,
                                                        "ref": _attr(head, "ref")}

    def table(self, name):
        for k, v in self.tables.items():
            if k.lower() == name.lower():
                return v
        return None

    def columns(self, tname):
        """[(header, calculated formula or None, is array)] in the table's column order."""
        x = self.pkg.text(self.tables[tname]["part"])
        out = []
        for m in re.finditer(r"<tableColumn\b([^>]*?)(/>|>(.*?)</tableColumn>)", x, re.S):
            name = unescape(_attr(m.group(1), "name") or "", {"&quot;": '"', "&apos;": "'", "&#10;": "\n"})
            f = re.search(r"<calculatedColumnFormula\b([^>]*)>(.*?)</calculatedColumnFormula>", m.group(3) or "", re.S)
            out.append((name, unescape(f.group(2)) if f else None, bool(f and 'array="1"' in f.group(1))))
        return out


# ---------------------------------------------------------------- what the template holds

def _read_cells(data, sheet, ref):
    import openpyxl
    wb = openpyxl.load_workbook(BytesIO(data), read_only=True, data_only=True)
    try:
        if sheet not in wb.sheetnames:
            return []
        c1, r1, c2, r2 = _split_ref(ref)
        return [list(r) for r in wb[sheet].iter_rows(min_row=r1, max_row=r2, min_col=_col_num(c1),
                                                     max_col=_col_num(c2), values_only=True)]
    finally:
        wb.close()


def template_facts(data):
    """The things the Dashboard formulas depend on: table names (a platform's amount needs a table named after
    it), the platforms the Rate mismatches formula counts, the funds in FundCode and the Status list."""
    pkg = _Package(data)
    book = _Book(pkg)
    dash = book.table("Dashboard")
    if not dash:
        raise WorkingsError("The workbook has no table named Dashboard.")
    cols = book.columns("Dashboard")
    mismatch = next((f for h, f, _ in cols if _norm(h) == "rate mismatches" and f), "")
    funds = []
    fc = book.table("FundCode")
    if fc:
        rows = _read_cells(data, fc["sheet"], fc["ref"])
        if rows:
            head = [_norm(h) for h in rows[0]]
            i = head.index("fund") if "fund" in head else 0
            funds = [str(r[i]).strip() for r in rows[1:] if r and r[i] not in (None, "")]
    statuses = []
    sx = pkg.text(dash["sheet_part"])
    status_col = _status_column(book)
    for m in re.finditer(r"<x14:dataValidation\b.*?</x14:dataValidation>|<dataValidation\b.*?</dataValidation>", sx, re.S):
        block = m.group(0)
        sq = re.search(r'<xm:sqref>([^<]+)</xm:sqref>|sqref="([^"]+)"', block)
        f1 = re.search(r"<(?:xm:f|formula1)>([^<]+)</", block)
        if sq and f1 and status_col and re.match(status_col + r"\d", (sq.group(1) or sq.group(2)).strip()):
            src = unescape(f1.group(1))
            if "!" in src:
                sheet, ref = src.rsplit("!", 1)
                rows = _read_cells(data, sheet.strip("'"), ref.replace("$", ""))
                statuses = [str(r[0]).strip() for r in rows if r and r[0] not in (None, "")]
    return {"tables": sorted(book.tables), "mismatch_platforms": re.findall(r'"([^"]+)"\s*,\s*COUNTIFS', mismatch),
            "funds": funds, "statuses": statuses}


def _status_column(book):
    dash = book.tables[next(k for k in book.tables if k.lower() == "dashboard")]
    c1 = _split_ref(dash["ref"])[0]
    for n, (h, _, _) in enumerate(book.columns(next(k for k in book.tables if k.lower() == "dashboard"))):
        if _norm(h) == "status":
            return _col_name(_col_num(c1) + n)
    return None


def notes_for(rows, facts):
    """What the template can't work out for these Tracker rows: (problems, info) in words."""
    tables = {t.lower() for t in facts.get("tables", [])}
    problems, info = [], []
    funds = {f.lower() for f in facts.get("funds", [])}
    missing_funds = sorted({r["fund"].short_name or r["fund"].code for r in rows
                            if funds and (r["fund"].short_name or r["fund"].code).lower() not in funds})
    if missing_funds:
        problems.append(f"{', '.join(missing_funds)} {'is' if len(missing_funds) == 1 else 'are'} not in the "
                        "workbook's FundCode table (Helper), so the APIR code and amount won't work out. "
                        "Add the fund there.")
    plats = sorted({r["platform"].name for r in rows})
    manual = [p for p in plats if p.lower() not in tables]
    if manual:
        info.append(f"No platform table for {', '.join(manual)}: type those amounts into the Dashboard.")
    return problems, info


# ---------------------------------------------------------------- writing the new workbook

_REF = re.compile(r"(?<![A-Za-z0-9_.$\]])(\$?)([A-Z]{1,3})(\$?)(\d+)(?![A-Za-z0-9_(\[])")


def _shift(formula, delta):
    """Move the relative row references in a formula down `delta` rows, as Excel does when it fills a formula
    down. Text in quotes and structured references ([...]) are left alone."""
    if not delta:
        return formula
    out, i, depth = [], 0, 0
    chunk = []

    def flush():
        s = "".join(chunk)
        out.append(_REF.sub(lambda m: m.group(0) if m.group(3) else
                            f"{m.group(1)}{m.group(2)}{int(m.group(4)) + delta}", s))
        chunk.clear()
    while i < len(formula):
        ch = formula[i]
        if ch == '"' and depth == 0:
            flush()
            j = formula.index('"', i + 1) if '"' in formula[i + 1:] else len(formula) - 1
            while j + 1 < len(formula) and formula[j + 1] == '"':        # "" inside a string
                j = formula.index('"', j + 2)
            out.append(formula[i:j + 1])
            i = j + 1
            continue
        if ch == "[":
            if depth == 0:
                flush()
            depth += 1
            out.append(ch)
        elif ch == "]" and depth:
            depth -= 1
            out.append(ch)
        elif depth:
            out.append(ch)
        else:
            chunk.append(ch)
        i += 1
    flush()
    return "".join(out)


_ROW = re.compile(r"<row\b[^>]*?(?:/>|>.*?</row>)", re.S)
_CELL = re.compile(r'<c\b([^>]*?)(?:/>|>(.*?)</c>)', re.S)


def _row_num(row_xml):
    return int(_attr(row_xml[:200], "r"))


def _has_content(row_xml):
    return any(t in row_xml for t in ("<v>", "<v ", "<f>", "<f ", "<is>"))


def _prototype(rows, first, last):
    """Per column: the style and cell-metadata attributes the table's data cells use, a formula found in it
    ((formula, is array, row) – for columns whose formula isn't a table calculated column, like Rebate Amount,
    which is typed on some rows), and the first data row's attributes (spans, height) without its number."""
    style, cm, sample, row_attrs = {}, {}, {}, ""
    for r in rows:
        n = _row_num(r)
        if not first <= n <= last:
            continue
        if not row_attrs:
            head = re.match(r"<row\b([^>]*?)/?>", r).group(1)
            row_attrs = re.sub(r'\s(?:r|hidden|collapsed|outlineLevel)="[^"]*"', "", head)
        for m in _CELL.finditer(r):
            col = re.match(r"[A-Z]+", _attr(m.group(1), "r")).group(0)
            if col not in style and _attr(m.group(1), "s") is not None:
                style[col] = _attr(m.group(1), "s")
            if col not in cm and _attr(m.group(1), "cm") is not None:
                cm[col] = _attr(m.group(1), "cm")
            f = re.search(r"<f\b([^>]*)>(.*?)</f>", m.group(2) or "", re.S)
            if col not in sample and f and 't="shared"' not in f.group(1):
                sample[col] = (unescape(f.group(2)), 't="array"' in f.group(1), n)
    return style, cm, sample, row_attrs


def _cell(ref, style, value=None, kind=None):
    s = f' s="{style}"' if style is not None else ""
    if value is None or value == "":
        return f'<c r="{ref}"{s}/>'
    if kind == "num":
        return f'<c r="{ref}"{s}><v>{value}</v></c>'
    return f'<c r="{ref}"{s} t="inlineStr"><is><t xml:space="preserve">{escape(str(value))}</t></is></c>'


def _formula_cell(ref, style, cm, formula, array):
    s = f' s="{style}"' if style is not None else ""
    c = f' cm="{cm}"' if (cm is not None and array) else ""
    f = f'<f t="array" ref="{ref}">' if array else "<f>"
    return f'<c r="{ref}"{s}{c}>{f}{escape(formula)}</f></c>'


def _replace_rows(xml, first, old_last, new_rows, what):
    """Swap the table's data rows for `new_rows` [(n, xml)]. Blank formatted rows below the table that the new
    rows reach are dropped; anything else in the way stops the export."""
    m = re.search(r"<sheetData\s*/>|<sheetData>(.*?)</sheetData>", xml, re.S)
    rows = _ROW.findall(m.group(1) or "") if m.group(0) != "<sheetData/>" else []
    new_last = new_rows[-1][0] if new_rows else first - 1
    keep = []
    for r in rows:
        n = _row_num(r)
        if n < first:
            keep.append((n, r))
        elif n <= old_last:
            continue
        elif n <= new_last:
            if _has_content(r):
                raise WorkingsError(f"There's something on the {what} sheet just below its table (row {n}). "
                                    "Move it further down in the workbook, import it again, then download.")
        else:
            keep.append((n, r))
    allrows = sorted(keep + new_rows)
    body = "<sheetData>" + "".join(r for _, r in allrows) + "</sheetData>"
    xml = xml[:m.start()] + body + xml[m.end():]
    last_row = allrows[-1][0] if allrows else 1
    dim = re.search(r'<dimension ref="([^"]+)"/>', xml)
    if dim:
        start, _, end = dim.group(1).partition(":")
        end_col = re.match(r"[A-Z]+", end or start).group(0)
        xml = xml.replace(dim.group(0), f'<dimension ref="{start}:{end_col}{last_row}"/>')
    return xml


def _stretch(xml, first, old_last, new_last):
    """Ranges that covered the table's data rows (drop-downs, colour rules) now cover the new rows."""
    def fix(m):
        c1, r1, c2, r2 = m.group(1), int(m.group(2)), m.group(3), int(m.group(4))
        return f"{c1}{r1}:{c2}{new_last}" if r1 == first and r2 == old_last else m.group(0)
    rng = re.compile(r"([A-Z]{1,3})(\d+):([A-Z]{1,3})(\d+)")
    xml = re.sub(r'sqref="([^"]*)"', lambda m: 'sqref="' + rng.sub(fix, m.group(1)) + '"', xml)
    return re.sub(r"<xm:sqref>([^<]*)</xm:sqref>", lambda m: "<xm:sqref>" + rng.sub(fix, m.group(1)) + "</xm:sqref>", xml)


def _retable(pkg, t, new_last):
    """Table and its filter cover the new rows; any filter or sort left on it is cleared so every row shows."""
    x = pkg.text(t["part"])
    c1, r1, c2, _ = _split_ref(t["ref"])
    ref = f"{c1}{r1}:{c2}{new_last}"
    x = re.sub(r'(<table\b[^>]*?\sref=")[^"]+(")', r"\g<1>" + ref + r"\2", x, count=1)
    x = re.sub(r'(<autoFilter\b[^>]*?\sref=")[^"]+(")', r"\g<1>" + ref + r"\2", x, count=1)
    x = re.sub(r"<filterColumn\b[^>]*/>|<filterColumn\b.*?</filterColumn>|<sortState\b.*?</sortState>", "", x, flags=re.S)
    pkg.put(t["part"], x)
    return x


def _workbook_label(status, statuses):
    """The workbook's Status drop-down value for a Tracker status."""
    exact = [s for s in statuses if _norm(s) == _norm(LABEL[status])]
    if exact:
        return exact[0]
    mapped = [s for s in statuses if STATUS_IN.get(_norm(s)) == status]
    return mapped[0] if mapped else LABEL[status]


def build(data, year, q, rows, rate_rows):
    """The new workbook's bytes, from the template's bytes.

    `rows` are the Tracker rows for (year, q) with their tracking; `rate_rows` the rate card as dicts with
    fund_code, fund_name, platform ("All" for every platform), group, effective_from and rate."""
    from .rates import quarter_bounds
    if not rows:
        raise WorkingsError(f"The {year} Q{q} Tracker has no rows to write.")
    facts = template_facts(data)
    pkg = _Package(data)
    book = _Book(pkg)
    quarter_end = quarter_bounds(year, q)[1]
    tables = {t.lower() for t in book.tables}

    # ---- Dashboard
    name = next(k for k in book.tables if k.lower() == "dashboard")
    dash = book.tables[name]
    c1, first_head, c2, old_last = _split_ref(dash["ref"])
    first = first_head + 1
    cols = book.columns(name)
    sx = pkg.text(dash["sheet_part"])
    old_rows = _ROW.findall(re.search(r"<sheetData>(.*?)</sheetData>|<sheetData\s*/>", sx, re.S).group(1) or "")
    style, cm, sample, row_attrs = _prototype(old_rows, first, old_last)
    letters = [_col_name(_col_num(c1) + i) for i in range(len(cols))]
    role = {}
    for (head, _, _), col in zip(cols, letters):
        h = _norm(head)
        for key, names in (("fund", ("fund",)), ("period", ("quarter end", "rebate period")), ("platform", ("platform",)),
                           ("group", ("group", "rebate group")), ("status", ("status",)), ("note", ("note", "notes")),
                           ("amount", ("rebate amount", "amount"))):
            if h in names:
                role[col] = key
    if not {"fund", "platform", "group", "status"} <= set(role.values()):
        raise WorkingsError("The Dashboard table needs the columns Fund, Platform, Group and Status.")
    statuses = facts["statuses"]
    new = []
    for i, r in enumerate(rows):
        n = first + i
        cells = []
        for (head, formula, array), col in zip(cols, letters):
            ref = f"{col}{n}"
            k = role.get(col)
            base = first
            if not formula and col in sample:          # not a calculated column: copy the formula a row uses
                formula, array, base = sample[col]
            if formula and not (k == "amount" and r["platform"].name.lower() not in tables):
                cells.append(_formula_cell(ref, style.get(col), cm.get(col), _shift(formula, n - base), array))
            elif k == "fund":
                cells.append(_cell(ref, style.get(col), r["fund"].short_name or r["fund"].code))
            elif k == "period":
                cells.append(_cell(ref, style.get(col), _serial(quarter_end), "num"))
            elif k == "platform":
                cells.append(_cell(ref, style.get(col), r["platform"].name))
            elif k == "group":
                cells.append(_cell(ref, style.get(col), r["group"].name if r["group"] else ""))
            elif k == "status":
                cells.append(_cell(ref, style.get(col), _workbook_label(r["status"], statuses)))
            else:                                      # Note, a manual amount, anything else typed: blank
                cells.append(_cell(ref, style.get(col)))
        new.append((n, f'<row r="{n}"{row_attrs}>' + "".join(cells) + "</row>"))
    new_last = new[-1][0]
    sx = _replace_rows(sx, first, old_last, new, "Dashboard")
    sx = _stretch(sx, first, old_last, new_last)
    pkg.put(dash["sheet_part"], sx)
    _retable(pkg, dash, new_last)

    # ---- Rate_Card: the portal's rate card, as a plain table
    rc = book.table("Rate_Card")
    if rc:
        rname = next(k for k in book.tables if k.lower() == "rate_card")
        rcols = book.columns(rname)
        rc1, rhead, _, rold_last = _split_ref(rc["ref"])
        rfirst = rhead + 1
        rx = pkg.text(rc["sheet_part"])
        rold = _ROW.findall(re.search(r"<sheetData>(.*?)</sheetData>|<sheetData\s*/>", rx, re.S).group(1) or "")
        rstyle, rcm, _, rattrs = _prototype(rold, rfirst, rold_last)
        rletters = [_col_name(_col_num(rc1) + i) for i in range(len(rcols))]
        field = {"fund code": "fund_code", "fund name": "fund_name", "platform": "platform",
                 "rebate group": "group", "effective from": "effective_from", "rate": "rate"}
        rnew = []
        for i, e in enumerate(rate_rows):
            n = rfirst + i
            cells = []
            for (head, formula, array), col in zip(rcols, rletters):
                ref = f"{col}{n}"
                key = field.get(_norm(head))
                if formula:
                    cells.append(_formula_cell(ref, rstyle.get(col), rcm.get(col), _shift(formula, n - rfirst), array))
                elif key == "effective_from":
                    cells.append(_cell(ref, rstyle.get(col), _serial(e[key]), "num"))
                elif key == "rate":
                    cells.append(_cell(ref, rstyle.get(col), repr(float(e[key])), "num"))
                elif key:
                    cells.append(_cell(ref, rstyle.get(col), e[key]))
                else:
                    cells.append(_cell(ref, rstyle.get(col)))
            rnew.append((n, f'<row r="{n}"{rattrs}>' + "".join(cells) + "</row>"))
        rnew_last = rnew[-1][0] if rnew else rfirst
        rx = _replace_rows(rx, rfirst, rold_last, rnew, "Rate_Card")
        rx = _stretch(rx, rfirst, rold_last, rnew_last)
        pkg.put(rc["sheet_part"], rx)
        tx = _retable(pkg, rc, rnew_last)
        _detach_query(pkg, book, rc, tx)

    # ---- Excel works everything out when the file is opened
    for _, typ, target in pkg.rels("xl/workbook.xml"):
        if typ == REL + "calcChain":
            pkg.drop(target)
            pkg.drop_rel("xl/workbook.xml", target)
            pkg.drop_override(target)
    wb = pkg.text("xl/workbook.xml")
    calc = re.search(r"<calcPr\b[^>]*?/>", wb)
    if calc:
        tag = re.sub(r'\sfullCalcOnLoad="[^"]*"', "", calc.group(0))
        wb = wb.replace(calc.group(0), tag[:-2].rstrip() + ' fullCalcOnLoad="1"/>')
    else:
        wb = wb.replace("</workbook>", '<calcPr fullCalcOnLoad="1"/></workbook>')
    pkg.put("xl/workbook.xml", wb)
    return pkg.save()


def _detach_query(pkg, book, rc, table_xml):
    """Rate_Card was loaded by Power Query from the old master list workbook. Make it a plain table, so a
    Refresh All can't put the old rates back."""
    qparts = [t for _, typ, t in pkg.rels(rc["part"]) if typ == REL + "queryTable"]
    if not qparts and 'tableType="queryTable"' not in table_xml:
        return
    x = re.sub(r'\stableType="queryTable"', "", table_xml)
    x = re.sub(r'\s(?:queryTableFieldId|uniqueName)="[^"]*"', "", x)
    pkg.put(rc["part"], x)
    folder, base = posixpath.split(rc["part"])
    pkg.drop(posixpath.join(folder, "_rels", base + ".rels"))
    for qp in qparts:
        qx = pkg.text(qp) if qp in pkg.parts else ""
        qname, conn = _attr(qx, "name"), _attr(qx, "connectionId")
        pkg.drop(qp)
        pkg.drop_override(qp)
        wb = pkg.text("xl/workbook.xml")
        if qname:
            idx = book.sheet_index.get(rc["sheet"])
            wb = re.sub(r'<definedName\b[^>]*name="' + re.escape(qname) + r'"[^>]*localSheetId="' + str(idx)
                        + r'"[^>]*>.*?</definedName>|<definedName\b[^>]*localSheetId="' + str(idx) + r'"[^>]*name="'
                        + re.escape(qname) + r'"[^>]*>.*?</definedName>', "", wb, flags=re.S)
            wb = re.sub(r"<definedNames>\s*</definedNames>", "", wb)
            pkg.put("xl/workbook.xml", wb)
        for _, typ, target in pkg.rels("xl/workbook.xml"):
            if typ == REL + "connections" and conn and target in pkg.parts:
                cx = re.sub(r'<connection\b[^>]*\bid="' + re.escape(conn) + r'"[^>]*?(?:/>|>.*?</connection>)', "",
                            pkg.text(target), flags=re.S)
                if "<connection " in cx or "<connection>" in cx:
                    pkg.put(target, cx)
                else:
                    pkg.drop(target)
                    pkg.drop_rel("xl/workbook.xml", target)
                    pkg.drop_override(target)


def rate_rows():
    """The portal's rate card in the workbook's Rate_Card columns."""
    from .models import RateCardEntry
    out = []
    for e in RateCardEntry.objects.select_related("fund", "platform", "group").order_by(
            "fund__code", "group__name", "platform__name", "effective_from"):
        out.append({"fund_code": e.fund.code, "fund_name": e.fund.name,
                    "platform": e.platform.name if e.platform else "All", "group": e.group.name,
                    "effective_from": e.effective_from, "rate": e.rate})
    return out


def filename(year, q):
    return f"Rebate Tracker Q{q} {year}.xlsx"
