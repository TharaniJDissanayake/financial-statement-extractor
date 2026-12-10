"""Stage 1 - Ingest and page triage.

Reads every page's text layer with PyMuPDF, keeps each word with its bounding
box, strips the ASIC lodgement stamp, and classifies the page as text,
image-only or garbled. Only text pages are supported (no OCR yet).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

# The ASIC stamp: "Page 7 of 33 DocId: 7EDI57749 ACN : 058 091 375".
_DOCID = re.compile(r"^DocId:?$", re.I)
_PAGE_X_OF_Y = re.compile(r"^Page\s+\d+\s+of\s+\d+$", re.I)
_ASIC_FORM = re.compile(r"ASIC Form 388|Form 388 - Copy of financial statements", re.I)

# Triage thresholds.
MIN_WORDS_FOR_TEXT = 15
MIN_REAL_WORD_RATIO = 0.5
_REAL_WORD = re.compile(r"^[A-Za-z][a-z]{2,}[.,:;)]?$|^[A-Z]{3,}[.,:;)]?$|^[\d,.()$%\-–]+$")


@dataclass
class Word:
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    page: int  # 1-based PDF page number

    @property
    def yc(self) -> float:
        return (self.y0 + self.y1) / 2

    @property
    def xc(self) -> float:
        return (self.x0 + self.x1) / 2


@dataclass
class Page:
    number: int  # 1-based PDF page number
    width: float
    height: float
    words: list[Word] = field(default_factory=list)
    read_method: str = "text"  # text | image-only | garbled
    confidence: float = 1.0
    is_asic_cover: bool = False

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)


@dataclass
class Document:
    path: str
    pages: list[Page]

    def page(self, number: int) -> Page:
        return self.pages[number - 1]

    @property
    def unsupported_pages(self) -> list[int]:
        return [p.number for p in self.pages if p.read_method != "text"]


@dataclass
class Line:
    """Words that share a y position, ordered left to right."""

    words: list[Word]

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)

    @property
    def y0(self) -> float:
        return min(w.y0 for w in self.words)

    @property
    def y1(self) -> float:
        return max(w.y1 for w in self.words)

    @property
    def yc(self) -> float:
        return (self.y0 + self.y1) / 2

    @property
    def x0(self) -> float:
        return min(w.x0 for w in self.words)

    @property
    def page(self) -> int:
        return self.words[0].page


def group_lines(words: list[Word], tol: float = 3.0) -> list[Line]:
    """Group words into lines by vertical centre, top to bottom."""
    lines: list[list[Word]] = []
    for w in sorted(words, key=lambda w: (w.yc, w.x0)):
        if lines and abs(w.yc - sum(x.yc for x in lines[-1]) / len(lines[-1])) <= tol:
            lines[-1].append(w)
        else:
            lines.append([w])
    return [Line(sorted(ws, key=lambda w: w.x0)) for ws in lines]


def _strip_asic_stamp(words: list[Word]) -> list[Word]:
    """Remove the 'Page x of y DocId ... ACN ...' stamp.

    The stamp's words share a y band with the 'DocId' word. On some pages
    'Page x of y' is split onto its own lines, so those are removed by pattern.
    """
    docid_bands = [(w.y0 - 2, w.y1 + 2) for w in words if _DOCID.match(w.text)]
    if not docid_bands:
        return words

    def in_band(w: Word) -> bool:
        return any(lo <= w.yc <= hi for lo, hi in docid_bands)

    kept = [w for w in words if not in_band(w)]

    # Loose "Page" / "3" / "of" / "39" sequences left over (stamp split across lines).
    out: list[Word] = []
    i = 0
    while i < len(kept):
        seq = kept[i : i + 4]
        if (
            len(seq) == 4
            and seq[0].text == "Page"
            and seq[1].text.isdigit()
            and seq[2].text == "of"
            and seq[3].text.isdigit()
        ):
            i += 4
            continue
        out.append(kept[i])
        i += 1
    return out


_FOOTER = re.compile(r"^(\d{1,3}(\s+\d{1,3})?\s*\|?\s*(Page)?|Page\s*\|?\s*\d{1,3})$", re.I)


def _strip_page_footer(words: list[Word], height: float) -> list[Word]:
    """Remove printed page numbers at the foot of the page ('24 | Page', '37 34', '10')."""
    bottom = [ln for ln in group_lines(words) if ln.y0 > height * 0.88]
    drop = {id(w) for ln in bottom if _FOOTER.match(ln.text.strip()) for w in ln.words}
    return [w for w in words if id(w) not in drop]


def _triage(page: Page, has_images: bool) -> tuple[str, float]:
    n = len(page.words)
    if n < MIN_WORDS_FOR_TEXT:
        if has_images:
            return "image-only", 0.0
        return "text", 1.0  # genuinely near-empty page (e.g. a blank or cover)
    real = sum(1 for w in page.words if _REAL_WORD.match(w.text))
    ratio = real / n
    if ratio < MIN_REAL_WORD_RATIO:
        return "garbled", round(ratio, 2)
    return "text", round(ratio, 2)


def ingest(pdf_path: str | Path) -> Document:
    """Read every page of the PDF into words with coordinates."""
    doc = pymupdf.open(str(pdf_path))
    pages: list[Page] = []
    for i, p in enumerate(doc):
        number = i + 1
        raw = p.get_text("words", sort=True)
        words = [
            Word(text=w[4], x0=w[0], y0=w[1], x1=w[2], y1=w[3], page=number)
            for w in raw
            if w[4].strip()
        ]
        words = _strip_asic_stamp(words)
        words = _strip_page_footer(words, p.rect.height)
        page = Page(number=number, width=p.rect.width, height=p.rect.height, words=words)
        page.is_asic_cover = bool(_ASIC_FORM.search(page.text))
        page.read_method, page.confidence = _triage(page, bool(p.get_images()))
        pages.append(page)
    return Document(path=str(pdf_path), pages=pages)
