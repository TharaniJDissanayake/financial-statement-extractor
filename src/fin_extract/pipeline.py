"""Runs the stages in order and assembles the output record."""

from __future__ import annotations

import re
from decimal import Decimal
from pathlib import Path

from . import models as M
from .ingest import ingest
from .locate import locate
from .mapping import Mapper
from .metadata import read_metadata
from .notes import link_notes, _precision
from .reconcile import TEMPLATE_IDS, UNMAPPED_KEY, StmtLine, build_note_lines, reconcile
from .settings import load
from .tables import Cell, Row, statement_rows
from .validate import (Check, balance_check, find_profit_row, note_checks, sense_checks, statement_checks, status)

_OCI_HEADER = re.compile(r"^other comprehensive (income|loss)\b|items that (will|may)", re.I)

# The lines shown in Figure 1 of the case-study brief (YHI).
CASE_STUDY_LINES = [
    "revenue",
    "other income",
    "changes in inventories of finished goods and work in progress",
    "raw materials and consumables used",
    "selling and distribution expenses",
    "auditors’ remuneration",
    "bad and doubtful debt expenses",
]


class UnsupportedDocument(Exception):
    pass


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("'", "’")).strip().lower()


def _full_units(v: Decimal, mult: int) -> int | float:
    x = v * mult
    return int(x) if x == x.to_integral_value() else float(x)


def _values(row: Row, years: list[str], mult: int) -> dict[str, M.Value]:
    return {y: M.Value(printed=row.values[y].printed, value=_full_units(row.values[y].value, mult))
            for y in years if y in row.values}


def build_statement_lines(rows: list[Row], mapper: Mapper) -> list[StmtLine]:
    out: list[StmtLine] = []
    section: str | None = None
    oci = False
    seen_profit = False
    for i, r in enumerate(rows):
        if r.row_type == "header":
            if _OCI_HEADER.search(r.label):
                oci = True
            else:
                section = mapper.section_kind(r.label) or section
        if seen_profit:
            oci = True
        line = StmtLine(id=f"L{i + 1}", row=r, section=section, is_oci=oci, mapping=None)
        if r.row_type == "line_item" and not oci:
            line.mapping = mapper.map_statement_line(r, section)
        out.append(line)
        if r.row_type == "total":
            if find_profit_row([r]) is not None:
                seen_profit = True
            # A subtotal closes an income or expense block.
            if re.match(r"^total\b", r.label, re.I):
                section = None
    return out


def extract(pdf_path: str | Path, case_study: bool = False) -> M.ExtractionOut:
    doc = ingest(pdf_path)
    try:
        loc = locate(doc)
    except LookupError:
        if doc.unsupported_pages:
            raise UnsupportedDocument(
                f"no P&L found in the text layer; {len(doc.unsupported_pages)} of {len(doc.pages)} pages are "
                "scanned or garbled and need OCR, which is not supported yet") from None
        raise
    unsupported_stmt = [p for p in loc.pages if doc.page(p).read_method != "text"]
    if unsupported_stmt:
        raise UnsupportedDocument(
            f"statement page(s) {unsupported_stmt} are scanned or garbled; OCR is not supported yet")
    meta = read_metadata(doc, loc)
    years = [y.label for y in meta.years]
    mapper = Mapper()
    names = load("template_rules")["template_names"]
    flags: list[str] = list(meta.flags)
    if doc.unsupported_pages:
        flags.append(f"pages without a usable text layer (not read): {doc.unsupported_pages}")

    # Stage 4: statement rows.
    rows = statement_rows([doc.page(p).words for p in loc.pages], years)
    if case_study:
        rows = [r for r in rows if _norm(r.label) in CASE_STUDY_LINES]
        flags.append("case-study mode: statement restricted to the Figure 1 lines; credits summed as positives")

    # Stage 7 (statement lines), then Stages 5-6 (notes).
    if mapper.detect_industry([r.label for r in rows]):
        flags.append("financial-services P&L detected: interest/dividend income is revenue; "
                     "only interest on borrowings is PL_7")
    stmt = build_statement_lines(rows, mapper)
    links = link_notes(doc, rows, years, loc.pages[-1] + 1, stmt_scale=meta.scale)
    for i, ls in links.items():
        stmt[i].links = ls

    # Stage 7 (note lines) and Stage 8.
    note_lines = build_note_lines(stmt, mapper, years)
    recon = reconcile(stmt, note_lines, years, case_study=case_study)
    flags += recon.flags

    # Stage 9.
    tol = max((_precision(r) for r in rows if r.values), default=Decimal(1)) / 2
    checks: list[Check] = []
    checks += note_checks(stmt, years)
    if not case_study:
        checks += statement_checks(rows, years, tol)
        checks += balance_check(recon, find_profit_row(rows), years, tol * 4)
    checks += sense_checks(stmt, years)
    st, reasons = status(checks)

    # Output.
    by_row = {id(s.row): s for s in stmt}
    lines_out = []
    for s in stmt:
        lf = [f for l in s.links for f in l.flags] + (s.mapping.flags if s.mapping else [])
        if s.is_oci and s.row.row_type == "line_item":
            lf.append("other comprehensive income: not mapped")
        method = s.mapping.method if s.mapping else ("not_mapped:oci" if s.is_oci and s.row.row_type == "line_item"
                                                     else f"not_mapped:{s.row.row_type}")
        lines_out.append(M.LineOut(
            id=s.id, label=s.row.label, row_type=s.row.row_type, section=s.section,
            notes=[l.ref for l in s.links] or ([] if not s.row.note_cell else [s.row.note_cell]),
            values=_values(s.row, years, meta.multiplier),
            template_id=s.template_id, method=method,
            confidence=s.mapping.confidence if s.mapping else None,
            page=s.row.page, position=M.Position(x=s.row.x0, y=s.row.y), flags=lf))

    notes_out = []
    for nl in note_lines:
        b = nl.belongs_to
        belongs = b.row.label if b else None
        belongs_id = b.id if b else None
        if nl.belongs_to_group:
            belongs = "group: " + ", ".join(g.row.label for g in nl.belongs_to_group)
            belongs_id = ",".join(g.id for g in nl.belongs_to_group)
        notes_out.append(M.NoteLineOut(
            note=nl.section.ref, note_title=nl.section.title, table=nl.table.index + 1,
            table_heading=nl.table.heading, label=nl.row.label,
            values=_values(nl.row, years, meta.multiplier),
            template_id=nl.mapping.template_id, method=nl.mapping.method, confidence=nl.mapping.confidence,
            belongs_to=belongs, belongs_to_id=belongs_id,
            linked_from=nl.parent.row.label, moved=nl.moved, attribution=nl.attribution,
            page=nl.row.page, flags=nl.flags))

    tv_out = [M.TemplateValueOut(
        template_id=v.template_id, template_name=names.get(v.template_id, "Unmapped lines"),
        year=v.year, calculation=v.calculation, value=_full_units(v.value, meta.multiplier), sources=v.sources)
        for v in recon.values]

    statement = M.StatementOut(
        entity=meta.entity, entity_printed=meta.entity_printed, title=meta.title,
        statement_type=loc.statement_type, period_end=meta.period_end, years=years,
        year_columns=[M.YearColumnOut(label=y.label, period_end=y.period_end) for y in meta.years],
        currency=meta.currency, currency_source=meta.currency_source, scale=meta.scale,
        unit_printed=meta.unit_printed, rounding=meta.rounding, pages=loc.pages, read_method="text",
        unsupported_pages=doc.unsupported_pages)

    review_flags = sorted({f for nl in note_lines for f in nl.flags} | {f for l in lines_out for f in l.flags})
    return M.ExtractionOut(
        source_file=str(pdf_path), mode="case_study" if case_study else "full", statement=statement,
        lines=lines_out, notes=notes_out, template_values=tv_out,
        checks=[M.CheckOut(check=c.check, year=c.year, result=c.result, detail=c.detail) for c in checks],
        status=st, review_reasons=reasons, flags=flags + review_flags)
