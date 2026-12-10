"""Stage 3 - Statement header and metadata.

Reads the entity name, statement title, period end, the year columns (with
their x positions, used by Stage 4), currency and scale. When the column
header does not state the currency or the rounding, the rest of the report is
searched for wording such as "presented in Australian dollars" or "rounded to
the nearest thousand dollars".
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

from .ingest import Document, Line, group_lines
from .locate import Located
from .tables import is_year

_MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july",
     "august", "september", "october", "november", "december"], start=1)}
_PERIOD = re.compile(
    r"(?:year|period)\s+ended\s+(\d{1,2})\s+([A-Za-z]+)\s*,?\s+((?:19|20)\d{2})", re.I
)
_REG_NO = re.compile(r"^(A\.?B\.?N|A\.?C\.?N)\b", re.I)

# Scale from the column unit heading.
_SCALE_TOKENS = [
    (re.compile(r"^\$?\s*'?000$|^\$'000$|^\$000$", re.I), "thousands", 1_000),
    (re.compile(r"^\$\s*(m|mn|million|millions)$", re.I), "millions", 1_000_000),
    (re.compile(r"^\$\s*(bn|billion)$", re.I), "billions", 1_000_000_000),
    (re.compile(r"^\$$"), "units", 1),
]

# Report-wide fallbacks.
_ROUNDING_TEXT = [
    (re.compile(r"nearest\s+(one\s+)?hundred\s+thousand\s+dollars", re.I), "nearest $100,000"),
    (re.compile(r"nearest\s+(one\s+)?million\s+dollars|nearest\s+\$\s*m(illion)?\b", re.I), "nearest $1,000,000"),
    (re.compile(r"nearest\s+(one\s+)?thousand\s+dollars|nearest\s+\$'?000", re.I), "nearest $1,000"),
    (re.compile(r"nearest\s+(whole\s+)?dollar", re.I), "nearest $1"),
]
_CURRENCY_TEXT = re.compile(r"(presented|expressed|reported)\s+in\s+Australian\s+dollars|Australian\s+dollars?\s*\(\s*AUD|\bAUD\b", re.I)

_KEEP_UPPER = {"pty", "ltd"}  # handled by explicit casing below


@dataclass
class YearColumn:
    label: str  # as printed, e.g. "2024"
    period_end: str  # ISO date
    x0: float
    x1: float

    @property
    def xc(self) -> float:
        return (self.x0 + self.x1) / 2


@dataclass
class Metadata:
    entity: str
    entity_printed: str
    title: str
    period_end: str | None
    years: list[YearColumn]
    currency: str
    currency_source: str  # header | report_text | assumed
    scale: str  # units | thousands | millions | billions
    multiplier: int
    unit_printed: str | None
    rounding: str  # e.g. "none", "nearest $100,000"
    header_y: float  # y below which the table body starts
    flags: list[str] = field(default_factory=list)


def _nice_case(name: str) -> str:
    """'YHI (AUSTRALIA) PTY LIMITED' -> 'YHI (Australia) Pty Limited'."""
    out = []
    for word in name.split():
        core = word.strip("()")
        if core.isupper() and len(core) <= 3 and core.lower() not in ("pty", "ltd", "the", "and", "of"):
            out.append(word)  # short acronym such as YHI
        else:
            out.append(re.sub(r"[A-Za-z][A-Za-z'’]*", lambda m: m.group(0).capitalize(), word))
    return " ".join(out)


def _find_entity(lines: list[Line], title_y: float) -> str:
    above = [ln for ln in lines if ln.y1 <= title_y + 1 and not _REG_NO.match(ln.text.strip())]
    for ln in above:
        t = ln.text.strip()
        if re.search(r"\b(pty|ltd|limited|inc|club|trust|group|corporation|company)\b", t, re.I):
            return t
    return above[0].text.strip() if above else ""


def _period_end(text: str) -> date | None:
    m = _PERIOD.search(text)
    if not m:
        return None
    month = _MONTHS.get(m.group(2).lower())
    if not month:
        return None
    return date(int(m.group(3)), month, int(m.group(1)))


def _shift_year(d: date, years: int) -> date:
    try:
        return d.replace(year=d.year + years)
    except ValueError:  # 29 February
        return d.replace(year=d.year + years, day=28)


def read_metadata(doc: Document, loc: Located) -> Metadata:
    page = doc.page(loc.pages[0])
    lines = group_lines(page.words)
    flags: list[str] = []

    title_line = next((ln for ln in lines if loc.title.split()[0] in ln.text and loc.title[:20].lower() in ln.text.lower()), lines[0])
    entity_printed = _find_entity(lines, title_line.y0)

    # Period end: on the statement page first, then anywhere in the report.
    pe = _period_end(page.text)
    if pe is None:
        pe = next((d for p in doc.pages if (d := _period_end(p.text))), None)
        if pe:
            flags.append("period end taken from elsewhere in the report")
        else:
            flags.append("period end not found")

    # Year columns: the first line holding two or more years.
    year_line = next(ln for ln in lines if sum(is_year(w.text) for w in ln.words) >= 2)
    year_words = [w for w in year_line.words if is_year(w.text)]
    years: list[YearColumn] = []
    for w in year_words:
        if pe:
            col_end = _shift_year(pe, int(w.text) - pe.year)
            years.append(YearColumn(w.text, col_end.isoformat(), w.x0, w.x1))
        else:
            years.append(YearColumn(w.text, f"{w.text}-12-31", w.x0, w.x1))
    if pe and years and years[0].label != str(pe.year):
        flags.append(f"first year column {years[0].label} does not match period end {pe.isoformat()}")

    # Unit heading: the tokens directly under (or on) the year line within the year columns.
    unit_printed = None
    scale, mult = None, None
    candidates = [ln for ln in lines if year_line.y0 - 2 <= ln.y0 <= year_line.y1 + 25]
    header_y = year_line.y1
    for ln in candidates:
        for w in ln.words:
            if is_year(w.text):
                continue
            if not any(abs(w.xc - y.xc) < 40 for y in years):
                continue
            for rx, sc, m in _SCALE_TOKENS:
                if rx.match(w.text.strip()):
                    unit_printed, scale, mult = w.text, sc, m
                    header_y = max(header_y, ln.y1)
                    break
            if scale:
                break
        if scale:
            break

    report_text = " ".join(p.text for p in doc.pages if p.read_method == "text")
    rounding = None
    for rx, label in _ROUNDING_TEXT:
        if rx.search(report_text):
            rounding = label
            break
    if scale is None:
        if rounding == "nearest $1,000":
            scale, mult = "thousands", 1_000
        elif rounding in ("nearest $1,000,000", "nearest $100,000"):
            scale, mult = "millions", 1_000_000
        else:
            scale, mult = "units", 1
        flags.append("scale not printed in column header; inferred")
    if rounding is None or (scale == "units" and rounding == "nearest $1"):
        rounding = "none" if scale == "units" else f"nearest ${mult:,}"

    has_dollar = unit_printed is not None and "$" in unit_printed
    if _CURRENCY_TEXT.search(report_text):
        currency, csrc = "AUD", "report_text"
    elif has_dollar:
        currency, csrc = "AUD", "assumed"
        flags.append("currency printed as '$' only; AUD assumed")
    else:
        currency, csrc = "AUD", "assumed"
        flags.append("no currency printed; AUD assumed")

    return Metadata(
        entity=_nice_case(entity_printed),
        entity_printed=entity_printed,
        title=loc.title,
        period_end=pe.isoformat() if pe else None,
        years=years,
        currency=currency,
        currency_source=csrc,
        scale=scale,
        multiplier=mult,
        unit_printed=unit_printed,
        rounding=rounding,
        header_y=header_y,
        flags=flags,
    )
