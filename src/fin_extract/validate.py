"""Stage 9 - Validation (section 9 of the design).

Checks, each run for every year:

1. Note sum: every note table adds up to its own printed total, and the
   matched table's total equals the statement line it explains.
2. Statement sum: line items add up to each printed subtotal and total.
3. Balance: the signed sum of all Template ID values plus unmapped lines equals
   the statement's profit for the year.
4. Sense checks (warnings only): negative income lines, low-confidence mappings.

The report is "accepted" only when every check passes, otherwise "needs_review".
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from .notes import _precision
from .reconcile import UNMAPPED_KEY, Reconciliation, StmtLine
from .tables import Row

ZERO = Decimal(0)
PROFIT_FOR_YEAR = re.compile(
    r"\b(profit|loss|surplus|deficit)\b.*\b(for the (financial )?(year|period)|after (income )?tax|attributable to (the )?members)",
    re.I,
)
_SUM_ALL = re.compile(r"\b(profit|loss|surplus|deficit|comprehensive)\b", re.I)


@dataclass
class Check:
    check: str
    year: str | None
    result: str  # pass | fail | warning
    detail: str = ""


def _eq(a: Decimal | None, b: Decimal | None, tol: Decimal) -> bool:
    return a is not None and b is not None and abs(a - b) <= tol


def _fmt(x: Decimal | None) -> str:
    return "None" if x is None else f"{x:,}"


def find_profit_row(rows: list[Row]) -> Row | None:
    return next((r for r in rows if r.row_type == "total" and PROFIT_FOR_YEAR.search(r.label)), None)


def statement_checks(rows: list[Row], years: list[str], tol: Decimal) -> list[Check]:
    """Line items above each total add up to it."""
    checks: list[Check] = []
    last_total_idx = -1
    for i, r in enumerate(rows):
        if r.row_type != "total":
            continue
        # Profit and comprehensive-income totals sum every line above; "Total X" and
        # "Other comprehensive income ..." sum their own block.
        sum_all = _SUM_ALL.search(r.label) and not re.match(r"^other comprehensive", r.label, re.I)
        start = 0 if sum_all else last_total_idx + 1
        block = [x for x in rows[start:i] if x.row_type == "line_item"]
        name = r.label or f"unlabelled total on row {i + 1}"
        for y in years:
            got = sum((x.value(y) or ZERO for x in block), ZERO)
            ok = _eq(got, r.value(y), tol)
            checks.append(Check(f"statement lines = '{name}'", y, "pass" if ok else "fail",
                                "" if ok else f"lines sum {_fmt(got)} vs printed {_fmt(r.value(y))}"))
        last_total_idx = i
    return checks


def note_checks(stmt: list[StmtLine], years: list[str]) -> list[Check]:
    checks: list[Check] = []
    seen: set[tuple[str, int]] = set()
    for s in stmt:
        for link in s.links:
            for t in link.section.tables:
                key = (link.section.ref, t.index)
                if key in seen or t.total is None or t.excluded or t.index in link.other_units:
                    continue
                seen.add(key)
                tol = _precision(t.total) / 2
                for y in years:
                    got, want = t.lines_sum(y), t.total.value(y)
                    ok = _eq(got, want, tol * max(1, len(t.lines)))
                    checks.append(Check(f"note {link.section.ref} table {t.index + 1} lines = its total", y,
                                        "pass" if ok else "fail",
                                        "" if ok else f"lines sum {_fmt(got)} vs printed {_fmt(want)}"))
            # Matched table(s) equal the statement line(s) they explain.
            pairs: list[tuple[str, Row, object]] = []
            if link.matched is not None:
                pairs.append((s.row.label or "unlabelled total", s.row, link.matched))
            for t_idx, k in link.group_matches.items():
                row = stmt[k].row
                if row is not s.row:
                    pairs.append((row.label, row, link.section.tables[t_idx]))
            for label, row, table in pairs:
                tol = _precision(row) / 2
                for y in years:
                    sv, tv = row.value(y), table.total_value(y)
                    ok = sv is not None and tv is not None and abs(abs(sv) - abs(tv)) <= tol
                    checks.append(Check(f"note {link.ref} lines = {label}", y, "pass" if ok else "fail",
                                        "" if ok else f"note {_fmt(tv)} vs statement {_fmt(sv)}"))
            comparable = [t for t in link.section.tables if t.index not in link.other_units]
            if not pairs and link.section.found and not link.section.text_only:
                if comparable:
                    for y in years:
                        checks.append(Check(f"note {link.ref} has a table equal to {s.row.label}", y, "fail",
                                            "no note table totals to the statement line"))
                else:
                    checks.append(Check(f"note {link.ref} tables are in another scale; '{s.row.label}' used as printed",
                                        None, "warning"))
    return checks


def balance_check(recon: Reconciliation, profit: Row | None, years: list[str], tol: Decimal) -> list[Check]:
    out: list[Check] = []
    for y in years:
        total = sum((recon.signed[k][y] for k in recon.signed), ZERO)
        if profit is None:
            out.append(Check("signed sum of Template IDs + unmapped = profit for the year", y, "fail",
                             "profit for the year line not found"))
            continue
        ok = _eq(total, profit.value(y), tol)
        out.append(Check("signed sum of Template IDs + unmapped = profit for the year", y, "pass" if ok else "fail",
                         f"{_fmt(total)} vs '{profit.label}' {_fmt(profit.value(y))}"))
    return out


def sense_checks(stmt: list[StmtLine], years: list[str]) -> list[Check]:
    out: list[Check] = []
    for s in stmt:
        if not s.is_mappable or s.mapping is None:
            continue
        if s.template_id == "PL_1":
            for y in years:
                v = s.row.value(y)
                if v is not None and v < 0:
                    out.append(Check(f"income line '{s.row.label}' is negative", y, "warning"))
        if s.mapping.confidence < 0.7:
            out.append(Check(f"low-confidence mapping for '{s.row.label}' ({s.mapping.method})", None, "warning"))
    return out


def status(checks: list[Check]) -> tuple[str, list[str]]:
    failed = [f"{c.check} [{c.year}]: {c.detail}" if c.year else f"{c.check}: {c.detail}" for c in checks if c.result == "fail"]
    return ("accepted" if not failed else "needs_review"), failed
