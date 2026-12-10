"""Unit tests for number and note-reference parsing (no PDFs needed)."""

from decimal import Decimal

import pytest

from fin_extract.ingest import Word
from fin_extract.notes import parse_refs
from fin_extract.tables import merge_split_numbers, parse_number


@pytest.mark.parametrize(
    "text, expected",
    [
        ("38,403,987", Decimal("38403987")),
        ("(26,232,209)", Decimal("-26232209")),
        ("-", Decimal(0)),
        ("–", Decimal(0)),
        ("108.8", Decimal("108.8")),
        ("(4.3)", Decimal("-4.3")),
        ("1, 040,797", Decimal("1040797")),
        ("Revenue", None),
    ],
)
def test_parse_number(text, expected):
    assert parse_number(text) == expected


def test_merge_split_numbers():
    words = [Word("1,", 377, 0, 385, 10, 1), Word("040,797", 388, 0, 422, 10, 1)]
    merged = merge_split_numbers(words)
    assert [w.text for w in merged] == ["1,040,797"]


@pytest.mark.parametrize(
    "cell, refs",
    [
        ("3", ["3"]),
        ("3(a)", ["3(a)"]),
        ("4 (b)", ["4(b)"]),
        ("B.1, B.2", ["B.1", "B.2"]),
        ("C4", ["C.4"]),
        ("", []),
    ],
)
def test_parse_refs(cell, refs):
    assert parse_refs(cell) == refs
