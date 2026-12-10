"""End-to-end tests on YHI (Australia) Pty Limited - the case study's worked example."""

from __future__ import annotations

from pathlib import Path

import pytest

from fin_extract.ingest import ingest
from fin_extract.locate import locate
from fin_extract.pipeline import extract

PDF = Path(__file__).resolve().parents[1] / "data" / "YHI_PTY_LTD.pdf"
pytestmark = pytest.mark.skipif(not PDF.exists(), reason="place YHI_PTY_LTD.pdf in data/")


@pytest.fixture(scope="module")
def result():
    return extract(PDF)


@pytest.fixture(scope="module")
def case_study():
    return extract(PDF, case_study=True)


def _line(result, label):
    return next(l for l in result.lines if l.label == label)


def _tv(result, tid, year):
    return next(v for v in result.template_values if v.template_id == tid and v.year == year)


def test_asic_stamp_removed():
    doc = ingest(PDF)
    assert not any("DocId" in p.text for p in doc.pages)


def test_pl_found_on_pdf_page_8():
    loc = locate(ingest(PDF))
    assert loc.pages == [8]
    assert loc.title == "STATEMENT OF PROFIT OR LOSS AND OTHER COMPREHENSIVE INCOME"


def test_metadata(result):
    s = result.statement
    assert s.entity == "YHI (Australia) Pty Limited"
    assert s.period_end == "2024-12-31"
    assert s.years == ["2024", "2023"]
    assert (s.currency, s.scale, s.rounding) == ("AUD", "units", "none")


def test_revenue_line_with_note_3(result):
    rev = _line(result, "Revenue")
    assert rev.notes == ["3"]
    assert rev.values["2024"].printed == "38,403,987"
    assert rev.values["2024"].value == 38_403_987
    assert rev.values["2023"].value == 35_363_211
    assert rev.template_id == "PL_1"


def test_note_3_lines_sum_to_revenue(result):
    note3 = [n for n in result.notes if n.note == "3"]
    assert [n.label for n in note3] == ["Sale of Goods", "Service income"]
    for year, revenue in (("2024", 38_403_987), ("2023", 35_363_211)):
        assert sum(n.values[year].value for n in note3) == revenue
    assert all(n.template_id == "PL_1" and not n.moved for n in note3)
    checks = {(c.check, c.year): c.result for c in result.checks}
    assert checks[("note 3 lines = Revenue", "2024")] == "pass"
    assert checks[("note 3 lines = Revenue", "2023")] == "pass"


def test_pl1_is_revenue_plus_other_income(result):
    tv = _tv(result, "PL_1", "2024")
    assert tv.calculation == "38,403,987 + 383,018"
    assert tv.value == 38_403_987 + 383_018
    assert _tv(result, "PL_1", "2023").calculation == "35,363,211 + 314,453"


def test_employee_benefits_maps_to_pl3(result):
    emp = _line(result, "Employee benefits expenses")
    assert emp.values["2024"].value == -5_160_436
    assert emp.template_id == "PL_3"


def test_superannuation_attributed_to_pl3(result):
    sup = next(n for n in result.notes if n.label == "Defined contribution superannuation expense")
    assert sup.note == "5"
    assert sup.values["2024"].value == 489_732
    assert sup.template_id == "PL_3"
    assert sup.belongs_to == "Employee benefits expenses"
    assert sup.attribution == "inferred"
    tv = _tv(result, "PL_3", "2024")
    assert tv.calculation == "(5,160,436 − 489,732) + 489,732"
    assert tv.value == 5_160_436


def test_auditors_remuneration_stays_pl6(result):
    assert _line(result, "Auditors’ Remuneration").template_id == "PL_6"
    for label in ("Auditing Services", "Taxation Services"):
        assert next(n for n in result.notes if n.label == label).template_id == "PL_6"


def test_interest_income_moves_out_of_finance_costs(result):
    assert _line(result, "Finance costs").template_id == "PL_7"
    moved = [n for n in result.notes if n.note == "6" and n.moved]
    assert {n.label for n in moved} == {"Interest income – Lease receivables", "Interest income"}
    assert all(n.template_id is None for n in moved)
    assert _tv(result, "PL_7", "2024").value == 391_898  # interest expense on lease liabilities


def test_tax_reconciliation_not_mapped(result):
    recon = [n for n in result.notes if n.note == "7" and n.attribution == "excluded"]
    assert recon and all(n.template_id is None for n in recon)


def test_balance_and_status(result):
    bal = [c for c in result.checks if c.check.startswith("signed sum")]
    assert len(bal) == 2 and all(c.result == "pass" for c in bal)
    assert result.status == "accepted"


def test_case_study_mode_reproduces_figure_1(case_study):
    expected = {
        ("PL_1", "2024"): "38,403,987 + 383,018",
        ("PL_1", "2023"): "35,363,211 + 314,453",
        ("PL_3", "2024"): "489,732",
        ("PL_3", "2023"): "439,814",
        ("PL_4", "2024"): "26,232,209",
        ("PL_4", "2023"): "26,019,221",
        ("PL_6", "2024"): "43,273 + 2,930,489 + 48,470 + 13,276",
        ("PL_6", "2023"): "2,064,453 + 2,531,224 + 47,812 + 59,493",
        ("PL_2", "2024"): "-",
        ("PL_5", "2024"): "-",
        ("PL_7", "2024"): "-",
        ("PL_8", "2024"): "-",
    }
    for (tid, year), calc in expected.items():
        assert _tv(case_study, tid, year).calculation == calc, (tid, year)
    assert len(case_study.lines) == 7
