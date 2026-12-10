"""Regression tests for the other clean-text reports: Citigroup and Long Reef."""

from __future__ import annotations

from pathlib import Path

import pytest

from fin_extract.pipeline import extract

DATA = Path(__file__).resolve().parents[1] / "data"
CITI = DATA / "CITIGROUP.pdf"
LONG_REEF = DATA / "LONG_REEF_GOLF_CLUB_LTD.pdf"


def _tv(result, tid, year):
    return next(v for v in result.template_values if v.template_id == tid and v.year == year)


@pytest.fixture(scope="module")
def citi():
    if not CITI.exists():
        pytest.skip("place CITIGROUP.pdf in data/")
    return extract(CITI)


@pytest.fixture(scope="module")
def long_reef():
    if not LONG_REEF.exists():
        pytest.skip("place LONG_REEF_GOLF_CLUB_LTD.pdf in data/")
    return extract(LONG_REEF)


# -- Citigroup ($Million, financial services) -------------------------------


def test_citi_metadata(citi):
    s = citi.statement
    assert s.pages == [8]
    assert (s.scale, s.unit_printed, s.rounding) == ("millions", "$Million", "nearest $100,000")
    advisory = next(l for l in citi.lines if l.label == "Advisory fees")
    assert advisory.notes == ["3(a)"]
    assert advisory.values["2024"].value == 108_800_000


def test_citi_only_borrowings_interest_in_pl7(citi):
    pl7 = _tv(citi, "PL_7", "2024")
    assert pl7.calculation == "(580.8 − 75.8 − 309.5 − 32.3)"
    assert pl7.value == 163_200_000


def test_citi_dividend_expense_unmapped(citi):
    line = next(l for l in citi.lines if l.label == "Dividend expense - trading securities")
    assert line.template_id is None


def test_citi_related_party_note_in_other_scale_not_used(citi):
    assert _tv(citi, "PL_3", "2024").calculation == "95.0"


def test_citi_accepted(citi):
    assert citi.status == "accepted"


# -- Long Reef (notes on total rows, costs inside department lines) ---------


def test_long_reef_found_and_period(long_reef):
    assert long_reef.statement.pages == [36]
    assert long_reef.statement.period_end == "2024-06-30"


def test_long_reef_group_allocation(long_reef):
    # Design section 4.8.
    assert _tv(long_reef, "PL_6", "2024").value == 2_084_465
    assert _tv(long_reef, "PL_3", "2024").value == 4_706_637
    assert _tv(long_reef, "PL_5", "2024").value == 1_008_355
    assert _tv(long_reef, "PL_2", "2024").value == 1_863_302
    assert _tv(long_reef, "PL_7", "2024").value == 21_690


def test_long_reef_balances(long_reef):
    bal = [c for c in long_reef.checks if c.check.startswith("signed sum")]
    assert all(c.result == "pass" for c in bal)


def test_long_reef_flags_its_own_arithmetic_error(long_reef):
    # The report prints Interest 4,545 + 17,236 with a total of 21,690 (2024).
    assert long_reef.status == "needs_review"
    assert any("21,781 vs printed 21,690" in r for r in long_reef.review_reasons)
