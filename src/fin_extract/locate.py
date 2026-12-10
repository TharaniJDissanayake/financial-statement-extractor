"""Stage 2 - Statement locator.

Scores every text page as a P&L candidate: title match in the page header,
year headers, a Note column, rows of numbers, and a "profit for the year"
line. Contents pages, prose that mentions "profit or loss" and the other
primary statements are penalised. A statement that runs onto the next page is
joined.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .ingest import Document, Line, Page, group_lines
from .settings import load
from .tables import is_number, is_year

_PROFIT_LINE = re.compile(
    r"\b(profit|loss|surplus|deficit)\b.*\bfor the (financial )?(year|period)\b", re.I
)
_CONTENTS = re.compile(r"\b(contents|index)\b", re.I)


@dataclass
class PageScore:
    page: int
    score: float
    title: str | None
    reasons: list[str] = field(default_factory=list)


@dataclass
class Located:
    pages: list[int]
    title: str
    statement_type: str
    score: float
    candidates: list[PageScore]


def _clean_title(text: str) -> str:
    """Drop a trailing period clause ('FOR THE YEAR ENDED ...') that wrapped onto the title line."""
    return re.sub(r"\s+for(\s+the\b.*)?$", "", text.strip(), flags=re.I).strip()


def _compile(patterns: list[str]) -> list[re.Pattern]:
    return [re.compile(p, re.I) for p in patterns]


def _header_lines(page: Page, lines: list[Line]) -> list[Line]:
    cutoff = page.height * 0.30
    return [ln for ln in lines if ln.y0 <= cutoff]


def _looks_like_contents(lines: list[Line]) -> bool:
    """A contents page: a 'Contents' heading, or many lines that end in a small page number."""
    if any(_CONTENTS.search(ln.text) and len(ln.words) <= 4 for ln in lines[:25]):
        return True
    ending_in_page_no = sum(
        1
        for ln in lines
        if len(ln.words) >= 3 and ln.words[-1].text.isdigit() and int(ln.words[-1].text) < 200
        and not any("," in w.text for w in ln.words)
    )
    return ending_in_page_no >= 6


def score_page(page: Page, cfg: dict) -> PageScore:
    w = cfg["weights"]
    pl = _compile(cfg["profit_and_loss"])
    other = _compile(cfg["other_statements"])
    lines = group_lines(page.words)
    header = _header_lines(page, lines)
    header_text = " ".join(ln.text for ln in header)
    s = PageScore(page=page.number, score=0.0, title=None)

    # Title evidence: the title must be most of its line, so prose that merely
    # mentions "statement of profit or loss" does not count as a heading.
    for ln in header:
        text = _clean_title(ln.text)
        m = next((m for p in pl if (m := p.search(text))), None)
        if (
            m
            and len(ln.words) <= 12
            and m.start() <= 15
            and len(m.group(0)) / max(len(text), 1) >= 0.5
        ):
            s.score += w["title_in_header"]
            s.title = text
            s.reasons.append(f"title:{text[:60]}")
            break
    else:
        if any(p.search(page.text) for p in pl):
            s.score += w["title_in_body"]
            s.reasons.append("title in body")

    if any(len(ln.words) <= 8 and any(p.search(ln.text) for p in other) for ln in header):
        s.score += w["other_statement_penalty"]
        s.reasons.append("other statement title")

    # Table evidence.
    if any(sum(is_year(x.text) for x in ln.words) >= 2 for ln in lines):
        s.score += w["year_header"]
        s.reasons.append("year header")
    if any(x.text.lower().strip(".") in ("note", "notes") for ln in lines for x in ln.words):
        s.score += w["note_column"]
        s.reasons.append("note column")
    numeric_rows = sum(
        1 for ln in lines if sum(is_number(x.text) and not is_year(x.text) for x in ln.words) >= 2
    )
    s.score += min(numeric_rows * w["numeric_row"], w["numeric_row_cap"])
    s.reasons.append(f"numeric rows:{numeric_rows}")
    if any(_PROFIT_LINE.search(ln.text) for ln in lines):
        s.score += w["profit_line"]
        s.reasons.append("profit for the year line")

    # Penalties.
    if _looks_like_contents(lines):
        s.score += w["contents_penalty"]
        s.reasons.append("contents page")
    prose = sum(1 for ln in lines if len(ln.words) > 12 and "profit or loss" in ln.text.lower())
    if prose:
        s.score += max(prose * w["sentence_penalty"], w["sentence_penalty_cap"])
        s.reasons.append(f"prose mentions:{prose}")

    s.score = round(s.score, 2)
    return s


def locate(doc: Document) -> Located:
    cfg = load("titles")
    candidates = [
        score_page(p, cfg) for p in doc.pages if p.read_method == "text" and not p.is_asic_cover
    ]
    candidates.sort(key=lambda c: c.score, reverse=True)
    if not candidates or candidates[0].title is None:
        raise LookupError("No profit and loss statement found on any text page")
    best = candidates[0]
    pages = [best.page]

    # Join a continuation page when the profit-for-the-year line is not on the first page.
    first_lines = group_lines(doc.page(best.page).words)
    if not any(_PROFIT_LINE.search(ln.text) for ln in first_lines) and best.page < len(doc.pages):
        nxt = doc.page(best.page + 1)
        nxt_lines = group_lines(nxt.words)
        if any(_PROFIT_LINE.search(ln.text) for ln in nxt_lines):
            pages.append(nxt.number)

    title_l = best.title.lower()
    stype = "income_statement" if "income statement" in title_l else (
        "comprehensive_income" if "comprehensive income" in title_l else "profit_or_loss"
    )
    return Located(pages=pages, title=best.title, statement_type=stype, score=best.score, candidates=candidates[:5])
