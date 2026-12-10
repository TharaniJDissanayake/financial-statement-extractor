"""Stage 8 - Reconciliation (sections 4.5 and 4.8 of the design).

For every statement line with notes:

    final value of the line's ID = statement value - note lines moved to other IDs

and each moved note line is added to its own ID (or to "unmapped"). Note lines
with the same ID as their statement line do not move. Because money only moves
between IDs, the final values add up to the statement.

Double-count guard: a note line from a table that is *not* the one totalling
to the statement line is attributed to the statement line with the same
Template ID. With exactly one such line the attribution is made and flagged as
inferred; otherwise the line is kept as supporting detail and flagged. The
guard only runs when the note itself was matched, so a note that could not be
read reliably never moves money.

Group allocation (section 4.8, Long Reef): when the note hangs off a total
row and discloses a cost with no statement line of its own (employment costs,
depreciation), the amount is moved out of the group's PL_6 lines as a group.

All arithmetic is done in "statement terms" (income positive, expenses
negative, as printed). Template values are shown the case-study way: income
positive and expenses positive.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from .mapping import Mapper, Mapping
from .notes import NoteLink, NoteSection, NoteTable
from .tables import Row

TEMPLATE_IDS = ["PL_1", "PL_2", "PL_3", "PL_4", "PL_5", "PL_6", "PL_7", "PL_8"]
UNMAPPED_KEY = "unmapped"
ZERO = Decimal(0)


@dataclass
class StmtLine:
    id: str
    row: Row
    section: str | None  # income | expense | None
    is_oci: bool
    mapping: Mapping | None  # None for headers and totals
    links: list[NoteLink] = field(default_factory=list)

    @property
    def template_id(self) -> str | None:
        return self.mapping.template_id if self.mapping else None

    @property
    def is_mappable(self) -> bool:
        return self.row.row_type == "line_item" and not self.is_oci

    def value(self, year: str) -> Decimal:
        return self.row.value(year) or ZERO


@dataclass
class Move:
    """An amount (statement terms) taken out of a statement line (or a group of lines) and given to an ID."""

    source: StmtLine | None
    target: str  # template id or UNMAPPED_KEY
    amounts: dict[str, Decimal]
    note_line: "NoteLine"
    source_group: list[StmtLine] = field(default_factory=list)

    @property
    def source_key(self) -> str | None:
        if self.source is not None:
            return self.source.template_id or UNMAPPED_KEY
        if self.source_group:
            return self.source_group[0].template_id
        return None


@dataclass
class NoteLine:
    section: NoteSection
    table: NoteTable
    row: Row
    mapping: Mapping
    parent: StmtLine  # the statement line whose note reference led here
    link: NoteLink
    role: str  # matched_table | restated_table | other_table | excluded_table
    sign: int  # converts printed note values to statement terms
    belongs_to: StmtLine | None = None  # statement line the amount sits in
    moved: bool = False
    attribution: str = "matched"  # matched | restated | inferred | group | supporting | excluded
    flags: list[str] = field(default_factory=list)
    belongs_to_group: list[StmtLine] = field(default_factory=list)

    def amount(self, year: str) -> Decimal:
        return (self.row.value(year) or ZERO) * self.sign


@dataclass
class TemplateValue:
    template_id: str
    year: str
    calculation: str
    value: Decimal  # display convention, printed scale
    sources: list[str]


@dataclass
class Reconciliation:
    note_lines: list[NoteLine]
    moves: list[Move]
    values: list[TemplateValue]
    signed: dict[str, dict[str, Decimal]]  # key -> year -> statement-terms total
    flags: list[str]


def _fmt(x: Decimal) -> str:
    return f"{abs(x):,}"


def _excluded_method(reason: str) -> str:
    word = reason.split("'")[1] if "'" in reason else reason
    return "excluded:" + word.lower().replace(" ", "_")


def build_note_lines(stmt: list[StmtLine], mapper: Mapper, years: list[str]) -> list[NoteLine]:
    """Map every line of every referenced note and record which table it came from."""
    owner: dict[tuple[str, int], tuple[StmtLine, NoteLink, str]] = {}
    sections: dict[str, tuple[NoteSection, StmtLine, NoteLink]] = {}
    for i, s in enumerate(stmt):
        for link in s.links:
            sections.setdefault(link.section.ref, (link.section, s, link))
            if link.matched is not None and not link.is_group:
                owner[(link.section.ref, link.matched.index)] = (s, link, "matched_table")
            for t_idx, k in link.group_matches.items():
                role = "restated_table" if k == i else "matched_table"
                owner[(link.section.ref, t_idx)] = (stmt[k], link, role)

    out: list[NoteLine] = []
    for ref, (section, first_parent, first_link) in sections.items():
        for table in section.tables:
            own = owner.get((ref, table.index))
            parent, link, role = own if own else (first_parent, first_link, "other_table")
            if first_link.is_group and not own:
                group = [stmt[k] for k in first_link.group]
                parent_id = None
                parent_income = bool(group) and all(g.template_id == "PL_1" for g in group)
            else:
                parent_id = parent.template_id
                parent_income = parent.section == "income" or parent_id == "PL_1"
            for row in table.rows:
                if row.row_type != "line_item":
                    continue
                if table.index in link.other_units:
                    out.append(NoteLine(section, table, row, Mapping(None, "excluded:other_scale", 1.0), parent, link,
                                        "excluded_table", link.sign, attribution="excluded",
                                        flags=[f"table printed in {table.unit}; not compared with the statement"]))
                    continue
                if table.excluded:
                    out.append(NoteLine(section, table, row, Mapping(None, _excluded_method(table.excluded), 1.0),
                                        parent, link, "excluded_table", link.sign, attribution="excluded"))
                    continue
                if role == "restated_table":
                    # The table repeats the statement lines of the group (Long Reef note 3 "Expenses").
                    same = next((stmt[k] for k in link.group if _same_values(stmt[k].row, row, years)), None)
                    if same is None:
                        m = Mapping(None, "not_mapped:restated_total", 1.0)
                    else:
                        m = Mapping(same.template_id, "context:restates_statement_line", 0.95)
                    nl = NoteLine(section, table, row, m, same or parent, link, role, link.sign)
                    nl.belongs_to = same
                    out.append(nl)
                    continue
                m = mapper.map_note_line(row, parent_id, parent_income, heading=table.heading)
                out.append(NoteLine(section, table, row, m, parent, link, role, link.sign, flags=list(m.flags)))
    return out


def _same_values(a: Row, b: Row, years: list[str]) -> bool:
    return all(a.value(y) is not None and b.value(y) is not None and abs(a.value(y)) == abs(b.value(y)) for y in years)


def reconcile(stmt: list[StmtLine], note_lines: list[NoteLine], years: list[str], case_study: bool = False) -> Reconciliation:
    flags: list[str] = []
    moves: list[Move] = []
    mappable = [s for s in stmt if s.is_mappable]

    for nl in note_lines:
        if nl.role in ("excluded_table", "restated_table"):
            if nl.role == "restated_table":
                nl.attribution = "restated"
            continue
        tid = nl.mapping.template_id
        target = tid or UNMAPPED_KEY
        amounts = {y: nl.amount(y) for y in years}

        if nl.role == "matched_table":
            nl.belongs_to = nl.parent
            nl.attribution = "matched"
            if tid != nl.parent.template_id:
                nl.moved = True
                moves.append(Move(nl.parent, target, amounts, nl))
            continue

        # Double-count guard: a line from another table in the note.
        link = nl.link
        note_matched = link.matched is not None or bool(link.group_matches)
        same_id = [s for s in mappable if tid is not None and s.template_id == tid]
        group = [stmt[k] for k in link.group]
        group_pl6 = [g for g in group if g.template_id == "PL_6"]

        if not note_matched and not case_study:
            nl.attribution = "supporting"
            nl.flags.append("kept as supporting detail (no table in this note matched the statement line)")
        elif tid is not None and tid != nl.parent.template_id and len(same_id) == 1:
            nl.belongs_to = same_id[0]
            nl.attribution = "inferred"
            nl.flags.append(f"attributed to '{same_id[0].row.label}' (only {tid} statement line); inferred")
            # Moved out of and back into the same ID: shown in the calculation, net zero.
            moves.append(Move(same_id[0], target, amounts, nl))
        elif link.is_group and tid not in (None, "PL_6") and not same_id and group_pl6:
            nl.attribution = "group"
            nl.belongs_to_group = group_pl6
            nl.moved = True
            nl.flags.append(f"moved out of the {len(group_pl6)} PL_6 lines in the group as a group; "
                            "assumes the disclosed cost sits inside them")
            moves.append(Move(None, target, amounts, nl, source_group=group_pl6))
        elif case_study and tid is not None and not same_id:
            # The brief's extract omits the statement line that holds this amount.
            nl.attribution = "inferred"
            nl.flags.append(f"added to {tid}; the statement line that contains it is not in the extract")
            moves.append(Move(None, target, amounts, nl))
        else:
            nl.attribution = "supporting"
            if tid is None or tid == nl.parent.template_id:
                nl.flags.append("kept as supporting detail (not part of the matched note table)")
            else:
                why = "no" if not same_id else f"{len(same_id)}"
                nl.flags.append(f"kept as supporting detail ({why} {tid} statement lines to attribute it to)")

    # Signed totals per key (statement terms).
    keys = TEMPLATE_IDS + [UNMAPPED_KEY]
    signed: dict[str, dict[str, Decimal]] = {k: {y: ZERO for y in years} for k in keys}
    for s in mappable:
        k = s.template_id or UNMAPPED_KEY
        for y in years:
            signed[k][y] += s.value(y)
    for mv in moves:
        for y in years:
            if mv.source_key is not None:
                signed[mv.source_key][y] -= mv.amounts[y]
            signed[mv.target][y] += mv.amounts[y]

    values = [_template_value(k, y, mappable, moves, case_study) for k in keys for y in years]
    return Reconciliation(note_lines, moves, values, signed, flags)


def _display(tid: str, x: Decimal, case_study: bool) -> Decimal:
    """Income positive, expenses positive. Case-study mode sums every term as a positive."""
    if case_study:
        return abs(x)
    return x if tid in ("PL_1", UNMAPPED_KEY) else -x


def _source_label(s: StmtLine) -> str:
    refs = ", ".join(l.ref for l in s.links)
    return f"{s.row.label} (note {refs})" if refs else s.row.label


def _signed_text(d: Decimal) -> str:
    return f"− {_fmt(d)}" if d >= 0 else f"+ {_fmt(d)}"


def _template_value(tid: str, year: str, lines: list[StmtLine], moves: list[Move], case_study: bool) -> TemplateValue:
    parts: list[tuple[Decimal, str]] = []  # (display value, text)
    sources: list[str] = []

    # Lines moved out of as a group (Long Reef) are shown as one bracketed term.
    group_moves = [m for m in moves if m.source_group and m.source_key == tid and m.amounts[year] != 0]
    grouped = {id(g) for m in group_moves for g in m.source_group}

    for s in lines:
        if (s.template_id or UNMAPPED_KEY) != tid or id(s) in grouped:
            continue
        base = _display(tid, s.value(year), case_study)
        outs = [m for m in moves if m.source is s and m.amounts[year] != 0]
        if outs:
            total = base
            inner = [_fmt(base) if base >= 0 else f"-{_fmt(base)}"]
            for m in outs:
                d = _display(tid, m.amounts[year], case_study)
                total -= d
                inner.append(_signed_text(d))
            parts.append((total, "(" + " ".join(inner) + ")"))
        else:
            parts.append((base, _fmt(base)))
        sources.append(_source_label(s))

    if group_moves:
        members = [s for s in lines if id(s) in grouped]
        total = ZERO
        inner = []
        for k, s in enumerate(members):
            d = _display(tid, s.value(year), case_study)
            total += d
            inner.append(_fmt(d) if k == 0 else (f"+ {_fmt(d)}" if d >= 0 else f"− {_fmt(d)}"))
            sources.append(_source_label(s))
        for m in group_moves:
            d = _display(tid, m.amounts[year], case_study)
            total -= d
            inner.append(_signed_text(d))
        parts.append((total, "(" + " ".join(inner) + ")"))

    for m in moves:
        if m.target != tid or m.amounts[year] == 0:
            continue
        d = _display(tid, m.amounts[year], case_study)
        parts.append((d, _fmt(d)))
        sources.append(f"{m.note_line.row.label} (note {m.note_line.section.ref})")

    if not parts:
        return TemplateValue(tid, year, "-", ZERO, [])
    calc = ""
    for i, (val, text) in enumerate(parts):
        neg = val < 0 and not text.startswith("(")
        if i == 0:
            calc = f"−{text}" if neg else text
        else:
            calc += f" − {text}" if neg else f" + {text}"
    value = sum((v for v, _ in parts), ZERO)
    return TemplateValue(tid, year, calc, value, list(dict.fromkeys(sources)))
