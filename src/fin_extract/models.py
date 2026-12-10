"""Output JSON schema (section 5 of the design), defined with pydantic."""

from __future__ import annotations

from pydantic import BaseModel, Field


class Value(BaseModel):
    printed: str
    value: int | float  # full units (printed value x scale)


class YearColumnOut(BaseModel):
    label: str
    period_end: str


class StatementOut(BaseModel):
    entity: str
    entity_printed: str
    title: str
    statement_type: str
    period_end: str | None
    years: list[str]
    year_columns: list[YearColumnOut]
    currency: str
    currency_source: str
    scale: str
    unit_printed: str | None
    rounding: str
    pages: list[int]
    read_method: str
    unsupported_pages: list[int] = Field(default_factory=list)


class Position(BaseModel):
    x: float
    y: float


class LineOut(BaseModel):
    id: str
    label: str
    row_type: str
    section: str | None
    notes: list[str]
    values: dict[str, Value]
    template_id: str | None
    method: str | None
    confidence: float | None
    page: int
    position: Position
    flags: list[str] = Field(default_factory=list)


class NoteLineOut(BaseModel):
    note: str
    note_title: str
    table: int
    table_heading: str
    label: str
    values: dict[str, Value]
    template_id: str | None
    method: str
    confidence: float
    belongs_to: str | None
    belongs_to_id: str | None
    linked_from: str
    moved: bool
    attribution: str
    page: int
    flags: list[str] = Field(default_factory=list)


class TemplateValueOut(BaseModel):
    template_id: str
    template_name: str
    year: str
    calculation: str
    value: int | float  # full units, income and expenses both shown positive
    sources: list[str]


class CheckOut(BaseModel):
    check: str
    year: str | None
    result: str
    detail: str = ""


class ExtractionOut(BaseModel):
    source_file: str
    mode: str  # full | case_study
    statement: StatementOut
    lines: list[LineOut]
    notes: list[NoteLineOut]
    template_values: list[TemplateValueOut]
    checks: list[CheckOut]
    status: str
    review_reasons: list[str]
    flags: list[str]
