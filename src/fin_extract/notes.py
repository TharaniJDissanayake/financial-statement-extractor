"""Stages 5-6 - Note reference parsing, note location and note extraction.

Stage 5 turns each note cell into normalised references ("4 (b)" -> "4(b)",
"B.1, B.2" -> ["B.1", "B.2"], "C4" -> "C.4").

Stage 6 builds a note index from headings in the styles seen in the samples
("3. REVENUE", "NOTE 2 : REVENUE", "4 Other income ..."); "(continued)"
headings extend a note over several pages. Every table in a note is extracted
with Stage 4, and the table whose total equals the statement line is marked as
the one that explains it. Tax reconciliations and deferred-tax tables are
recognised by their wording and kept, but marked as excluded.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal

from .ingest import Document, Line, group_lines
from .settings import load
from .tables import Columns, Row, build_rows, columns_at

# --------------------------------------------------------------------------
# Stage 5 - note references
# --------------------------------------------------------------------------

_REF = re.compile(r"([A-Z]\.?\d{1,2}|\d{1,2})(?:\.(\d{1,2}))?\s*(\(\s*[a-z]{1,4}\s*\))?")


def parse_refs(cell: str) -> list[str]:
    """'3' -> ['3'];  '4 (b)' -> ['4(b)'];  'B.1, B.2' -> ['B.1', 'B.2'];  'C4' -> ['C.4']."""
    refs: list[str] = []
    for part in re.split(r"[,;&]|\band\b", cell or ""):
        part = part.strip()
        if not part:
            continue
        if re.fullmatch(r"\(\s*[a-z]{1,4}\s*\)", part) and refs:
            # a bare "(b)" continues the previous number: "3(a), (b)"
            base = re.sub(r"\(.*\)$", "", refs[-1])
            refs.append(base + part.replace(" ", ""))
            continue
        m = _REF.fullmatch(part)
        if not m:
            continue
        num = m.group(1)
        if re.fullmatch(r"[A-Z]\d{1,2}", num):  # OCR dropped the dot: C4 -> C.4
            num = f"{num[0]}.{num[1:]}"
        if m.group(2):
            num = f"{num}.{m.group(2)}"
        sub = (m.group(3) or "").replace(" ", "")
        refs.append(num + sub)
    return refs


def split_ref(ref: str) -> tuple[str, str | None]:
    m = re.fullmatch(r"(.+?)(\([a-z]{1,4}\))?", ref)
    return m.group(1), (m.group(2)[1:-1] if m.group(2) else None)


# --------------------------------------------------------------------------
# Stage 6a - note index
# --------------------------------------------------------------------------

_HEADING = re.compile(
    r"^(?P<prefix>note\s*)?(?P<num>\d{1,2}|[A-Z]\.\d{1,2})\s*(?:\.(?!\d)|:|\s)\s*[:\-–]?\s*(?P<title>[A-Za-z(].*)$",
    re.I,
)
_CONTINUED = re.compile(r"\(\s*continued\s*\)|\bcont(inued|'d)\b", re.I)
_SUBHEAD = re.compile(r"^\(?(?P<letter>[a-h])\)\s+(?P<title>\S.*)$")


@dataclass
class Segment:
    page: int
    y0: float
    y1: float


@dataclass
class NoteRegion:
    number: str
    title: str
    heading_x: float
    segments: list[Segment] = field(default_factory=list)

    @property
    def pages(self) -> list[int]:
        return sorted({s.page for s in self.segments})


def _title_ok(title: str, has_prefix: bool) -> bool:
    letters = [c for c in title if c.isalpha()]
    if len(letters) < 3:
        return False
    upper = sum(c.isupper() for c in letters) / len(letters)
    return has_prefix or upper >= 0.6


def _clean_heading_title(title: str) -> str:
    t = re.sub(r"(\s+\$)+\s*$", "", title)  # "REVENUE $ $"
    t = _CONTINUED.sub("", t)
    return re.sub(r"\s+", " ", t).strip(" -–:")


def _nice(title: str) -> str:
    return title.capitalize() if title.isupper() else title


def _match_heading(lines: list[Line], i: int, page_width: float) -> tuple[str, str, float] | None:
    ln = lines[i]
    if ln.x0 > page_width * 0.25 or len(ln.words) > 14:
        return None
    text = ln.text.strip()
    # "1." on its own line with the title on the next line.
    if re.fullmatch(r"\d{1,2}\.", text) and i + 1 < len(lines) and abs(lines[i + 1].yc - ln.yc) <= 14:
        text = f"{text} {lines[i + 1].text.strip()}"
    if re.search(r"\d,\d{3}|\d\.\d", text.split(None, 1)[-1]):
        return None  # a data row, not a heading
    m = _HEADING.match(text)
    if not m or not _title_ok(m.group("title"), bool(m.group("prefix"))):
        return None
    num = m.group("num").upper()
    if num.isdigit() and not (1 <= int(num) <= 60):
        return None
    return num, _clean_heading_title(m.group("title")), ln.x0


def build_note_index(doc: Document, first_page: int) -> dict[str, NoteRegion]:
    """Find note headings from `first_page` onward; each note runs to the next heading."""
    marks: list[tuple[int, float, str, str, float]] = []
    for page in doc.pages[first_page - 1 :]:
        if page.read_method != "text":
            continue
        lines = group_lines(page.words)
        for i, ln in enumerate(lines):
            h = _match_heading(lines, i, page.width)
            if h:
                marks.append((page.number, ln.y0, *h))

    index: dict[str, NoteRegion] = {}
    for k, (pg, y, num, title, x) in enumerate(marks):
        end_pg, end_y = (marks[k + 1][0], marks[k + 1][1]) if k + 1 < len(marks) else (len(doc.pages), 1e9)
        region = index.get(num)
        if region is None:
            region = index[num] = NoteRegion(number=num, title=_nice(title), heading_x=x)
        for p in range(pg, end_pg + 1):
            if doc.page(p).read_method != "text":
                continue
            y0 = y if p == pg else 0.0
            y1 = end_y if p == end_pg else 1e9
            if y1 > y0:
                region.segments.append(Segment(p, y0, y1))
    return index



# --------------------------------------------------------------------------
# Stage 6b - note tables
# --------------------------------------------------------------------------


@dataclass
class NoteTable:
    note: str  # e.g. "3" or "4(a)"
    index: int  # position inside the note
    heading: str  # sub-heading or first header row
    rows: list[Row]
    total: Row | None
    unit: str | None = None  # units | thousands | millions (None: not printed)
    excluded: str | None = None  # reason when the table is not a P&L breakdown

    @property
    def lines(self) -> list[Row]:
        return [r for r in self.rows if r.row_type == "line_item"]

    def total_value(self, year: str) -> Decimal | None:
        if self.total is not None:
            return self.total.value(year)
        vals = [r.value(year) for r in self.lines]
        return sum((v for v in vals if v is not None), Decimal(0)) if vals else None

    def lines_sum(self, year: str) -> Decimal:
        return sum((r.value(year) or Decimal(0) for r in self.lines), Decimal(0))


@dataclass
class NoteSection:
    ref: str  # "3", "3(d)"
    number: str
    sub: str | None
    title: str
    pages: list[int]
    tables: list[NoteTable]
    found: bool = True

    @property
    def text_only(self) -> bool:
        return not any(t.lines for t in self.tables)


def _excluded(texts: list[str], patterns: list[re.Pattern]) -> str | None:
    blob = " ".join(texts)
    for p in patterns:
        m = p.search(blob)
        if m:
            return f"excluded: '{m.group(0)}'"
    return None


def _split_tables(rows: list[Row]) -> list[list[Row]]:
    """Split a note's rows into tables.

    A table ends after a total row. A new table also starts at a header row that
    follows rows with values when the header is a sub-heading ("(b) ..."), sits
    under an underline rule, or opens a new page of the note.
    """
    tables: list[list[Row]] = []
    cur: list[Row] = []
    for r in rows:
        if r.row_type == "header" and any(x.has_values for x in cur):
            new_page = cur[-1].page != r.page
            if r.after_rule or new_page or _SUBHEAD.match(r.label):
                tables.append(cur)
                cur = []
        cur.append(r)
        if r.row_type == "total":
            tables.append(cur)
            cur = []
    if cur:
        tables.append(cur)
    return [t for t in tables if any(r.has_values for r in t)]


def _promote_outdented_totals(table: list[Row]) -> None:
    """Citigroup 4(a): a closing row printed left of the items it sums is a total."""
    items = [r for r in table if r.row_type == "line_item"]
    if len(items) < 3:
        return
    last = items[-1]
    others = items[:-1]
    if table[-1] is last and min(r.x0 for r in others) - last.x0 > 8:
        last.row_type = "total"


def _merge_running_totals(tables: list[NoteTable], years: list[str]) -> list[NoteTable]:
    """Long Reef 3(a): 'Total Depreciation 851,329' then 'ROU amortisation 157,026' then
    'Total Depreciation and Amortisation 1,008,355'. The second total includes the first."""
    out: list[NoteTable] = []
    for t in tables:
        prev = out[-1] if out else None
        if (
            prev is not None and prev.total is not None and t.total is not None and t.lines
            and prev.excluded == t.excluded
            and all(prev.total.value(y) is not None and t.total.value(y) is not None
                    and prev.total.value(y) + t.lines_sum(y) == t.total.value(y) for y in years)
        ):
            prev.rows = prev.rows + t.rows
            prev.total = t.total
            continue
        out.append(t)
    for i, t in enumerate(out):
        t.index = i
    return out


def _section_lines(doc: Document, region: NoteRegion) -> list[tuple[Line, Columns | None]]:
    """All lines of a note, each with the year columns in force at that point of its page.

    A year-header line itself is returned with None (it is not a table row)."""
    out: list[tuple[Line, Columns | None]] = []
    for seg in region.segments:
        cols: Columns | None = None
        lines = group_lines(doc.page(seg.page).words)
        for k, ln in enumerate(lines):
            found = columns_at(lines, k)
            if found:
                cols = found
            if seg.y0 <= ln.y0 < seg.y1:
                out.append((ln, None if found else cols))
    return out


def extract_section(doc: Document, region: NoteRegion, sub: str | None, years: list[str], excl: list[re.Pattern]) -> NoteSection:
    lines = _section_lines(doc, region)

    # Sub-sections "(a) ...", "(b) ..." (only when a sub-reference is wanted).
    sub_title = None
    if sub:
        start = end = None
        for k, (ln, _) in enumerate(lines):
            m = _SUBHEAD.match(ln.text.strip())
            if m and ln.x0 <= region.heading_x + 25:
                if start is None and m.group("letter") == sub:
                    start, sub_title = k, m.group("title").strip()
                elif start is not None:
                    end = k
                    break
        lines = lines[start:end] if start is not None else []

    # Build rows run by run, wherever year columns are known.
    runs: list[tuple[Columns, list[Row]]] = []
    run: list[Line] = []
    run_cols: Columns | None = None

    def flush():
        nonlocal run
        if run and run_cols is not None:
            runs.append((run_cols, build_rows(run, run_cols)))
        run = []

    for ln, cols in lines:
        if cols is None:
            continue  # a column-header line or text before any columns
        if run_cols is not None and cols is not run_cols:
            flush()
        run_cols = cols
        if set(years) <= {y for y, _ in cols.years}:
            run.append(ln)
    flush()

    rows: list[Row] = []
    unit_of: dict[int, str | None] = {}
    for cols, rs in runs:
        for r in rs:
            unit_of[id(r)] = cols.unit
        rows += rs

    tables: list[NoteTable] = []
    context = sub_title or ""  # a sub-heading carries across the tables beneath it
    for trows in _split_tables(rows):
        heads = [r.label for r in trows if r.row_type == "header"]
        sub_heads = [h for h in heads if _SUBHEAD.match(h)]
        if sub_heads:
            context = sub_heads[0]
        _promote_outdented_totals(trows)
        total = trows[-1] if trows[-1].row_type == "total" else None
        reason = _excluded([context, *heads, *(r.label for r in trows)], excl)
        units = [unit_of.get(id(r)) for r in trows if r.has_values]
        tables.append(NoteTable(note=region.number + (f"({sub})" if sub else ""), index=len(tables),
                                heading=(sub_heads or heads or [context])[0], rows=trows, total=total,
                                unit=next((u for u in units if u), None), excluded=reason))
    tables = _merge_running_totals(tables, years)

    ref = region.number + (f"({sub})" if sub else "")
    title = region.title + (f" - {sub_title}" if sub_title else "")
    return NoteSection(ref=ref, number=region.number, sub=sub, title=title, pages=region.pages, tables=tables,
                       found=not sub or sub_title is not None)


# --------------------------------------------------------------------------
# Stage 6c - link statement lines to note tables
# --------------------------------------------------------------------------


@dataclass
class NoteLink:
    """One statement line's link to one note section.

    `matched` is the table whose total equals the statement line. When the
    reference sits on a total row (Long Reef), the note is matched against the
    group of lines that total covers: `group` lists those statement row indices
    and `group_matches` maps note table index -> statement row index (the total
    row itself when a table restates the whole group).
    """

    ref: str
    section: NoteSection
    matched: NoteTable | None
    sign: int  # multiply note values by this to express them in the statement's sign
    flags: list[str] = field(default_factory=list)
    group: list[int] = field(default_factory=list)
    group_matches: dict[int, int] = field(default_factory=dict)
    other_units: list[int] = field(default_factory=list)  # tables printed in another scale

    @property
    def is_group(self) -> bool:
        return bool(self.group)


def _precision(row: Row) -> Decimal:
    decs = max((len(c.printed.split(".")[1].rstrip(")")) if "." in c.printed else 0) for c in row.values.values())
    return Decimal(1).scaleb(-decs)


def _equal_abs(stmt: Row, table: NoteTable, years: list[str]) -> int | None:
    """Sign (+1 / -1) to convert note values to statement terms if the table totals to the row, else None."""
    tol = _precision(stmt) / 2
    pairs = [(stmt.value(y), table.total_value(y)) for y in years]
    if any(sv is None or tv is None or abs(abs(sv) - abs(tv)) > tol for sv, tv in pairs):
        return None
    # Signs can flip between statement and note (Citigroup): take each note line's
    # sign from how the note adds up, then express it in the statement's sign.
    return next((1 if (sv > 0) == (tv > 0) else -1 for sv, tv in pairs if sv and tv), 1)


def match_table(tables: list[NoteTable], stmt: Row, years: list[str]) -> tuple[NoteTable | None, int]:
    """The note table whose total equals the statement line in every year (absolute values)."""
    fallback: tuple[NoteTable | None, int] = (None, 1)
    for t in tables:
        sign = _equal_abs(stmt, t, years)
        if sign is None:
            continue
        if t.excluded is None:
            return t, sign
        if fallback[0] is None:
            fallback = (t, sign)
    return fallback


def _group_of(rows: list[Row], i: int) -> list[int]:
    """Line items covered by the total on row i: those since the previous total."""
    start = max((k for k in range(i) if rows[k].row_type == "total"), default=-1) + 1
    return [k for k in range(start, i) if rows[k].row_type == "line_item"]


def note_index_and_cfg(doc: Document, first_page: int):
    cfg = load("template_rules")
    excl = [re.compile(p, re.I) for p in cfg["excluded_tables"]]
    return build_note_index(doc, first_page), excl


def link_notes(doc: Document, stmt_rows: list[Row], years: list[str], first_page: int,
               stmt_scale: str | None = None) -> dict[int, list[NoteLink]]:
    """For every statement row with a note cell, extract and match each referenced note."""
    index, excl = note_index_and_cfg(doc, first_page)
    links: dict[int, list[NoteLink]] = {}
    cache: dict[str, NoteSection] = {}
    for i, row in enumerate(stmt_rows):
        for ref in parse_refs(row.note_cell):
            num, sub = split_ref(ref)
            region = index.get(num)
            if region is None:
                section = NoteSection(ref=ref, number=num, sub=sub, title="", pages=[], tables=[], found=False)
            else:
                section = cache.get(ref) or extract_section(doc, region, sub, years, excl)
                cache[ref] = section

            # Tables printed in another scale ($000 in a $Million statement) are not comparable.
            same_scale = [t for t in section.tables if not (stmt_scale and t.unit and t.unit != stmt_scale)]
            other_units = [t.index for t in section.tables if t not in same_scale]
            link = NoteLink(ref=ref, section=section, matched=None, sign=1, other_units=other_units)

            if section.found:
                link.matched, link.sign = match_table(same_scale, row, years)
                if row.row_type == "total":
                    link.group = _group_of(stmt_rows, i)
                    for t in same_scale:
                        if t.excluded:
                            continue
                        for k in link.group:
                            s = _equal_abs(stmt_rows[k], t, years)
                            if s is not None:
                                link.group_matches[t.index] = k
                                break
                        else:
                            if link.matched is t:
                                link.group_matches[t.index] = i
                    if link.matched is None and link.group_matches:
                        # The sign comes from any table matched to a group line.
                        t_idx, k = next(iter(link.group_matches.items()))
                        link.sign = _equal_abs(stmt_rows[k], section.tables[t_idx], years) or 1

            if not section.found:
                link.flags.append(f"note {ref} not found")
            elif section.text_only:
                link.flags.append(f"note {ref} has no table; statement value used as it is")
            elif not same_scale:
                link.flags.append(f"note {ref} tables are printed in another scale; statement value used as it is")
            elif link.matched is None and not link.group_matches:
                link.flags.append(f"no table in note {ref} totals to '{row.label or 'unlabelled total'}'")
            elif link.matched is not None and link.matched.excluded:
                link.flags.append(f"note {ref} matched only a {link.matched.excluded} table")
            if other_units:
                link.flags.append(f"note {ref}: {len(other_units)} table(s) in another scale ignored")
            links.setdefault(i, []).append(link)
    return links
