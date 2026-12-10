"""Stage 7 - Template ID mapping (sections 4.1-4.4 of the design).

Layer 1: ordered keyword rules from template_rules.yaml; the first match wins.
         PL_1 keywords apply only to income lines.
Layer 2: context - the statement section (income or expenses), the parent
         statement line of a note line, and the note's purpose.
Fallback: an expense line no rule places goes to PL_6 with lower confidence;
         an income line no rule places is left unmapped and flagged.
(Layer 3, the embedding model, is not part of this clean-text release.)

Totals, headers, other comprehensive income and excluded note tables are
never mapped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .settings import load
from .tables import Row

UNMAPPED = None


@dataclass
class Mapping:
    template_id: str | None
    method: str
    confidence: float
    flags: list[str] = field(default_factory=list)


class Mapper:
    def __init__(self) -> None:
        cfg = load("template_rules")
        self.names: dict[str, str] = cfg["template_names"]
        self.rules = [
            (r["id"], r["name"], [re.compile(k, re.I) for k in r["keywords"]], r.get("income_only", False))
            for r in cfg["rules"]
        ]
        self.hints = [re.compile(k, re.I) for k in cfg["other_expense_hints"]]
        self.flag_patterns = [(re.compile(f["pattern"], re.I), f["message"]) for f in cfg.get("flag_patterns", [])]
        self.income_words = [re.compile(k, re.I) for k in cfg["income_words"]]
        self.income_sections = [re.compile(k, re.I) for k in cfg["income_sections"]]
        self.expense_sections = [re.compile(k, re.I) for k in cfg["expense_sections"]]
        fs = cfg.get("financial_services", {})
        self.fs_detect = [re.compile(k, re.I) for k in fs.get("detect", [])]
        self.fs_min_hits = fs.get("min_hits", 2)
        self.fs_pl7_kept = [re.compile(k, re.I) for k in fs.get("pl7_note_lines_kept", [])]
        self.fs_trading_costs = [re.compile(k, re.I) for k in fs.get("trading_cost_lines", [])]
        self.financial_services = False

    def detect_industry(self, labels: list[str]) -> bool:
        """Financial-services P&L: enough broker/trading wording on the statement."""
        hits = sum(1 for p in self.fs_detect if any(p.search(l) for l in labels))
        self.financial_services = hits >= self.fs_min_hits
        return self.financial_services

    # -- helpers -----------------------------------------------------------

    def looks_like_income(self, label: str) -> bool:
        return any(p.search(label) for p in self.income_words) or any(
            p.search(label) for _, name, kws, income_only in self.rules if income_only for p in kws
        )

    def section_kind(self, header: str) -> str | None:
        if any(p.search(header) for p in self.expense_sections):
            return "expense"
        if any(p.search(header) for p in self.income_sections):
            return "income"
        return None

    def _rule(self, label: str, is_income: bool) -> tuple[str, str, str] | None:
        for tid, name, kws, income_only in self.rules:
            if income_only and not is_income:
                continue
            for p in kws:
                m = p.search(label)
                if m:
                    return tid, name, m.group(0)
        return None

    def _flags(self, label: str) -> list[str]:
        return [msg for p, msg in self.flag_patterns if p.search(label)]

    # -- statement lines ---------------------------------------------------

    def map_statement_line(self, row: Row, section: str | None) -> Mapping:
        """Map a statement line item. `section` is 'income', 'expense' or None."""
        label = row.label
        if section == "income":
            is_income = True
        elif section == "expense":
            is_income = False
        else:
            # No section header: an income word plus a positive value in at least one year.
            is_income = self.looks_like_income(label) and any(c.value > 0 for c in row.values.values())

        if self.financial_services and any(p.search(label) for p in self.fs_trading_costs):
            return Mapping(UNMAPPED, "context:industry_trading_cost", 0.8,
                           [f"'{label}' is a cost of trading in a financial-services P&L; left unmapped"])

        hit = self._rule(label, is_income)
        if hit:
            tid, name, kw = hit
            conf = 0.95 if not (tid == "PL_1" and section is None) else 0.9
            return Mapping(tid, f"rule:{name}", conf, self._flags(label))
        if section == "income":
            # Section 4.3: a line under "Revenue" or "Income" is income, so PL_1.
            return Mapping("PL_1", "context:income_section", 0.8)
        if is_income:
            return Mapping(UNMAPPED, "unmapped:income_no_rule", 0.0, [f"income line '{label}' fits no Template ID"])
        if any(p.search(label) for p in self.hints):
            return Mapping("PL_6", "rule:other_expense", 0.9, self._flags(label))
        return Mapping("PL_6", "fallback:other_expense", 0.6, self._flags(label))

    # -- note lines --------------------------------------------------------

    def map_note_line(self, row: Row, parent_id: str | None, parent_is_income: bool, heading: str = "") -> Mapping:
        """A note line starts with its parent's ID and moves only on a clear rule match.

        When the line has no parent (a note linked from a total row) its table
        heading is used as context, e.g. '(a) Depreciation and Amortisation'.
        """
        label = row.label
        line_is_income = self.looks_like_income(label) or (
            parent_id is None and bool(heading) and self.looks_like_income(heading)
        )

        # Section 4.3 "Industry": only interest on borrowings stays in PL_7.
        if self.financial_services and parent_id == "PL_7" and not any(p.search(label) for p in self.fs_pl7_kept):
            return Mapping(UNMAPPED, "context:industry_trading_cost", 0.8,
                           [f"'{label}' interest is a cost of trading, not borrowings; left unmapped"])

        # Section 4.3: income printed inside an expense note (YHI note 6) moves out of the
        # parent ID and is left unmapped; PL_1 keywords are not applied to it.
        if not parent_is_income and line_is_income and not re.search(r"\bexpense", label, re.I):
            return Mapping(UNMAPPED, "context:income_in_expense_note", 0.7,
                           [f"income line '{label}' inside an expense note left unmapped"])

        hit = self._rule(label, parent_is_income)
        if hit:
            tid, name, kw = hit
            if tid == parent_id:
                return Mapping(tid, f"rule:{name}", 0.95)
            return Mapping(tid, f"rule:{name}", 0.9, self._flags(label))
        if parent_id is not None:
            return Mapping(parent_id, "context:parent", 0.8)
        if heading:
            hit = self._rule(heading, parent_is_income)
            if hit:
                return Mapping(hit[0], f"context:table_heading:{hit[1]}", 0.75)
        if parent_is_income:
            return Mapping(UNMAPPED, "unmapped:income_no_rule", 0.0, [f"income line '{label}' fits no Template ID"])
        return Mapping("PL_6", "fallback:other_expense", 0.6)
