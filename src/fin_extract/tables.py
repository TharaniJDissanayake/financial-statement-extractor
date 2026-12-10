"""Stage 4 - Table reconstruction.

Rebuilds rows and columns from word positions:

* words are grouped into lines by y position;
* each word is put in the label area, the note column, or a year column
  (value columns are found from the year headers, matched by nearest centre);
* fragments are joined into rows: values printed slightly above or below
  their label (Long Reef), labels that wrap onto a second line (YHI, Citigroup),
  and note references floating between rows;
* each row gets a type: header (no numbers), line_item, or total.

Numbers: brackets mean negative, a dash means zero, commas and stray spaces
are removed. The printed text is always kept beside the parsed value.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal

from .ingest import Line, Word, group_lines

# --------------------------------------------------------------------------
# Number parsing
# --------------------------------------------------------------------------

_DASHES = {"-", "–", "—", "−", "--", "nil", "Nil"}
_NUM = re.compile(r"^\(?-?\$?(\d{1,3}(,\d{3})+|\d+)(\.\d+)?\)?$")
_YEAR = re.compile(r"^(19|20)\d{2}$")
_RULE = re.compile(r"^[_=\-–—]{3,}$")
_UNIT = re.compile(r"^\$?['’]?000$|^\$\s*(m|mn|million|millions|bn|billion)$|^AUD$|^A\$$", re.I)


def is_dash(text: str) -> bool:
    return text.strip() in _DASHES


def is_number(text: str) -> bool:
    """True for a printed amount: 1,234  (1,234)  1234.5  or a dash."""
    t = text.strip()
    return is_dash(t) or bool(_NUM.match(t))


def parse_number(text: str) -> Decimal | None:
    """Parse a printed amount. Brackets mean negative, a dash means zero."""
    t = text.strip().replace(" ", "")
    if is_dash(t):
        return Decimal(0)
    if not _NUM.match(t):
        return None
    neg = t.startswith("(") or t.startswith("-")
    core = t.strip("()").lstrip("-").lstrip("$").replace(",", "")
    val = Decimal(core)
    return -val if neg else val


def is_year(text: str) -> bool:
    return bool(_YEAR.match(text.strip()))


def merge_split_numbers(words: list[Word]) -> list[Word]:
    """Re-join numbers split by a stray space, e.g. Long Reef's '1, 040,797'."""
    out: list[Word] = []
    for w in words:
        if (
            out
            and re.match(r"^\(?\d{1,3},$", out[-1].text)
            and re.match(r"^\d{3}(,\d{3})*\)?$", w.text)
            and w.x0 - out[-1].x1 < 8
        ):
            prev = out.pop()
            out.append(Word(prev.text + w.text, prev.x0, min(prev.y0, w.y0), w.x1, max(prev.y1, w.y1), w.page))
        else:
            out.append(w)
    return out


# --------------------------------------------------------------------------
# Rows
# --------------------------------------------------------------------------

_TOTAL = re.compile(
    r"^total\b"
    r"|\b(profit|loss|surplus|deficit|result)\b\s*(\(loss\)\s*)?(before|after|for|attributable)\b"
    r"|^net (profit|loss|surplus|deficit)\b"
    r"|^gross (profit|margin)\b"
    r"|\bebitda?\b"
    r"|comprehensive (income|loss)\b.*\b(for the|after|attributable)\b"
    r"|^other comprehensive (income|loss)\s*$",
    re.I,
)
_NOTE_TOKEN = re.compile(r"^(\d{1,2}|[A-Z]\.?\d{1,2})(\.\d{1,2})?(\([a-z]{1,4}\))?,?$|^\([a-z]{1,4}\),?$")


@dataclass
class Cell:
    printed: str
    value: Decimal  # in printed scale (e.g. 108.8 for $Million)


@dataclass
class Row:
    label: str
    note_cell: str
    values: dict[str, Cell]
    row_type: str  # header | line_item | total
    page: int
    y: float
    x0: float  # x of the first label word (indentation)
    after_rule: bool = False  # an underline rule sits directly above the row

    @property
    def has_values(self) -> bool:
        return bool(self.values)

    def value(self, year: str) -> Decimal | None:
        c = self.values.get(year)
        return c.value if c else None


@dataclass
class _Frag:
    label_words: list[Word] = field(default_factory=list)
    note_words: list[Word] = field(default_factory=list)
    values: dict[str, Word] = field(default_factory=dict)
    y: float = 0.0
    page: int = 0
    after_rule: bool = False

    @property
    def label(self) -> str:
        return " ".join(w.text for w in self.label_words).strip()

    @property
    def x0(self) -> float:
        return min((w.x0 for w in self.label_words), default=9999.0)


@dataclass
class Columns:
    """Year value columns plus an optional note column band."""

    years: list[tuple[str, float]]  # (label, x centre)
    note_band: tuple[float, float] | None = None
    unit: str | None = None  # units | thousands | millions, from the line under the years

    @property
    def tolerance(self) -> float:
        xs = sorted(x for _, x in self.years)
        gap = min((b - a for a, b in zip(xs, xs[1:])), default=80.0)
        return max(25.0, 0.45 * gap)

    @property
    def left_edge(self) -> float:
        return min(x for _, x in self.years) - self.tolerance

    def year_for(self, w: Word) -> str | None:
        best = min(self.years, key=lambda y: abs(w.xc - y[1]))
        return best[0] if abs(w.xc - best[1]) <= self.tolerance else None


def unit_scale(token: str | None) -> str | None:
    """'$' -> units, "$'000" / '$000' -> thousands, '$Million' / '$M' -> millions."""
    if not token:
        return None
    t = token.strip().replace("’", "'")
    if t == "$":
        return "units"
    if re.fullmatch(r"\$?'?000", t):
        return "thousands"
    if re.fullmatch(r"\$\s*(m|mn|million|millions)", t, re.I):
        return "millions"
    if re.fullmatch(r"\$\s*(bn|billion)", t, re.I):
        return "billions"
    return None


def columns_at(lines: list[Line], k: int, year_labels: list[str] | None = None) -> Columns | None:
    """Columns if lines[k] is a year header line; the unit is read from it or the line below."""
    ln = lines[k]
    yw = [w for w in ln.words if is_year(w.text)]
    if len(yw) < 2 or len(yw) < len(ln.words) - 3:
        return None
    if year_labels and not set(year_labels) <= {w.text for w in yw}:
        return None
    cols = Columns(years=[(w.text, w.xc) for w in yw])
    note = next((w for w in ln.words if w.text.lower().strip(".") in ("note", "notes")), None)
    if note:
        cols.note_band = (note.x0 - 15, note.x1 + 15)
    nearby = list(ln.words) + (list(lines[k + 1].words) if k + 1 < len(lines) and lines[k + 1].y0 - ln.y1 < 20 else [])
    for w in nearby:
        sc = unit_scale(w.text)
        if sc and abs(w.xc - min(cols.years, key=lambda y: abs(w.xc - y[1]))[1]) <= cols.tolerance:
            cols.unit = sc
            break
    return cols


def find_columns(lines: list[Line], year_labels: list[str] | None = None) -> tuple[Columns, float] | None:
    """Find the year header line in a block of lines. Returns the columns and the header's bottom y."""
    for k, ln in enumerate(lines):
        cols = columns_at(lines, k, year_labels)
        if cols:
            return cols, ln.y1
    return None


def _split_line(ln: Line, cols: Columns) -> _Frag | None:
    words = merge_split_numbers(ln.words)
    f = _Frag(y=ln.yc, page=ln.page)
    for w in words:
        t = w.text
        if t == "$" or _RULE.match(t) or (w.x0 >= cols.left_edge - 5 and _UNIT.match(t)):
            continue
        if cols.note_band and cols.note_band[0] <= w.xc <= cols.note_band[1] and _NOTE_TOKEN.match(t):
            f.note_words.append(w)
            continue
        if w.x0 >= cols.left_edge - 5 and is_number(t):
            yr = cols.year_for(w)
            if yr and yr not in f.values:
                f.values[yr] = w
                continue
        if w.x0 >= cols.left_edge - 5 and is_year(t):
            continue  # a repeated year header
        f.label_words.append(w)
    if not (f.label_words or f.note_words or f.values):
        return None
    return f


def _merge_fragments(frags: list[_Frag]) -> list[_Frag]:
    # (a) values printed a few points above or below their label (Long Reef).
    for f in frags:
        if f.values and not f.label_words:
            cands = [g for g in frags if g is not f and g.label_words and not g.values and abs(g.y - f.y) <= 7]
            if cands:
                # A label can straddle its values (Citigroup: label / values / "Company"):
                # every label piece within reach joins the topmost one.
                cands.sort(key=lambda g: g.y)
                g = cands[0]
                for extra in cands[1:]:
                    g.label_words += extra.label_words
                    g.note_words += extra.note_words
                    extra.label_words, extra.note_words = [], []
                g.values, g.note_words = f.values, g.note_words + f.note_words
                g.after_rule = g.after_rule or f.after_rule
                f.values, f.note_words = {}, []
    frags = [f for f in frags if f.label_words or f.values or f.note_words]

    # (b) a label that wraps: "Total comprehensive loss attributable to members" / "of the entity".
    out: list[_Frag] = []
    for f in frags:
        prev = out[-1] if out else None
        starts_lower = bool(f.label_words) and f.label_words[0].text[:1].islower()
        if prev and prev.page == f.page and f.label_words and abs(f.y - prev.y) <= 14:
            if starts_lower and not prev.values and prev.label_words:
                f.label_words = prev.label_words + f.label_words
                f.note_words = prev.note_words + f.note_words
                f.after_rule = f.after_rule or prev.after_rule
                out[-1] = f
                continue
            if not f.values and not f.note_words and prev.values and abs(f.y - prev.y) <= 10 and len(f.label_words) <= 3:
                prev.label_words += f.label_words  # trailing word such as "Company"
                continue
        out.append(f)

    # (c) a note reference on its own line: attach to the nearest row with values.
    final: list[_Frag] = []
    orphans = [f for f in out if f.note_words and not f.label_words and not f.values]
    for f in out:
        if f in orphans:
            continue
        final.append(f)
    for o in orphans:
        cands = [g for g in final if g.values and not g.note_words and g.page == o.page and abs(g.y - o.y) <= 14]
        if cands:
            min(cands, key=lambda g: abs(g.y - o.y)).note_words = o.note_words
    return final


def row_type(label: str, has_values: bool) -> str:
    if not has_values:
        return "header"
    if not label or _TOTAL.search(label):
        return "total"
    return "line_item"


def build_rows(lines: list[Line], cols: Columns, stop: re.Pattern | None = None) -> list[Row]:
    """Turn a block of lines (already below the column header) into typed rows."""
    frags: list[_Frag] = []
    pending_rule = False
    for ln in lines:
        if stop and stop.search(ln.text):
            break
        if all(_RULE.match(w.text) for w in ln.words):
            pending_rule = True
            continue
        f = _split_line(ln, cols)
        if f is None:
            continue
        # Long prose with no amounts ends a table body; keep it out of the rows.
        if not f.values and len(f.label_words) > 14:
            continue
        f.after_rule = pending_rule
        pending_rule = False
        frags.append(f)

    rows = []
    for f in _merge_fragments(frags):
        values = {yr: Cell(w.text, parse_number(w.text)) for yr, w in f.values.items()}
        rows.append(
            Row(
                label=f.label,
                note_cell=" ".join(w.text for w in f.note_words),
                values=values,
                row_type=row_type(f.label, bool(values)),
                page=f.page,
                y=round(f.y, 1),
                x0=round(f.x0, 1),
                after_rule=f.after_rule,
            )
        )
    return rows


_STATEMENT_END = re.compile(r"should be read in conjunction|accompanying notes form part|notes to the financial statements are", re.I)


def statement_rows(pages_words: list[list[Word]], year_labels: list[str]) -> list[Row]:
    """Rows of the statement across one or more pages."""
    rows: list[Row] = []
    for words in pages_words:
        lines = group_lines(words)
        found = find_columns(lines, year_labels)
        if not found:
            continue
        cols, header_y = found
        body = [ln for ln in lines if ln.y0 > header_y]
        rows += build_rows(body, cols, stop=_STATEMENT_END)
    return rows
