# fin-extract: P&L and notes extraction from annual report PDFs

This is a Python command-line tool that implements Task 1 of the design in
[`docs/Tharani Dissanayake - Solution Document.pdf`](docs/). It reads a lodged
annual report PDF and writes one JSON record containing:

- the profit and loss statement, with every line's note references, printed values and year columns;
- every line of every linked note;
- a Template ID (PL_1 to PL_8) for each statement and note line;
- the final value of each Template ID, with its calculation;
- the arithmetic checks, and an overall status of `accepted` or `needs_review`.

It runs fully offline and uses only open-source libraries. There is no OCR, no
embedding model and no LLM or API call at runtime. This release covers PDFs with
a clean text layer.

| Report | P&L page | Status | Notes |
|---|---|---|---|
| YHI (Australia) Pty Limited | 8 | accepted | Reproduces the case study's worked example (see `--case-study-mode`) |
| Citigroup Global Markets Australia Holdings | 8 | accepted | $Million; financial-services rules for interest and dividends |
| Long Reef Golf Club Limited | 36 | needs_review | Correctly flags an addition error printed in the report's note 3 (4,545 + 17,236 ≠ 21,690) |

## Setup

You need Python 3.11 and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
```

The report PDFs are not in the repository. Put them in `data/` under these names:

```
data/YHI_PTY_LTD.pdf
data/CITIGROUP.pdf
data/LONG_REEF_GOLF_CLUB_LTD.pdf
```

## Running

```bash
uv run extract data/YHI_PTY_LTD.pdf --out output/yhi.json
uv run extract data/CITIGROUP.pdf --out output/citigroup.json
uv run extract data/LONG_REEF_GOLF_CLUB_LTD.pdf --out output/long_reef.json
```

The JSON goes to `--out`, or to stdout if you leave it out. A short summary is
printed to stderr:

```
YHI (Australia) Pty Limited - STATEMENT OF PROFIT OR LOSS AND OTHER COMPREHENSIVE INCOME (PDF page [8]), AUD units, years ['2024', '2023']
ID                                     2024                                  2023
PL_1                   38,403,987 + 383,018                  35,363,211 + 314,453
PL_3        (5,160,436 − 489,732) + 489,732       (5,188,431 − 439,814) + 439,814
PL_4                             26,232,209                            26,019,221
...
checks: 30 passed, 0 failed -> status: accepted
```

### Case-study mode

```bash
uv run extract data/YHI_PTY_LTD.pdf --case-study-mode --out output/yhi_case_study.json
```

This mode reproduces the brief's Figure 1 worked example exactly:

- the statement is restricted to the seven Figure 1 lines;
- credits printed without brackets are summed as positives;
- the superannuation line from note 5 is added to PL_3 without a matching subtraction, because the line that contains it ("Employee benefits expenses") is not in the extract.

The result is PL_1 `38,403,987 + 383,018`, PL_3 `489,732`, PL_4 `26,232,209` and PL_6 `43,273 + 2,930,489 + 48,470 + 13,276`.

The default (full) mode differs on two figures, by design (section 4.6 of the design document):

- PL_3 is 5,160,436, because the full statement includes Employee benefits expenses, which already contains the superannuation.
- PL_6 nets the two credits.

The balance check is skipped in case-study mode, because a partial statement cannot add up to profit for the year.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | JSON written |
| 1 | no P&L statement found |
| 2 | unsupported document: the statement page is scanned or garbled and needs OCR |

## Tests

```bash
uv run pytest
```

| Test file | What it covers |
|---|---|
| `tests/test_parsing.py` | Number parsing and note-reference parsing (needs no PDFs) |
| `tests/test_yhi.py` | YHI end to end: P&L found on PDF page 8; Revenue 38,403,987 / 35,363,211 with note 3; note 3 lines sum to Revenue; PL_1 2024 = 38,403,987 + 383,018; Employee benefits 5,160,436 → PL_3; superannuation 489,732 attributed to PL_3; and the case-study figures |
| `tests/test_other_reports.py` | Citigroup and Long Reef regression checks |

Tests whose PDF is missing from `data/` are skipped.

## Project layout

```
src/fin_extract/
  ingest.py      Stage 1  words and boxes per page, ASIC stamp and footer removal, page triage
  locate.py      Stage 2  find the P&L page(s)
  metadata.py    Stage 3  entity, title, period end, year columns, currency, scale
  tables.py      Stage 4  rows, columns, row types, number parsing
  notes.py       Stages 5-6  note references, note index, note tables, matching
  mapping.py     Stage 7  Template ID rules and context
  reconcile.py   Stage 8  moves between Template IDs, double-count guard, calculations
  validate.py    Stage 9  arithmetic checks and status
  pipeline.py    runs the stages and assembles the output
  models.py      pydantic models for the output JSON
  cli.py         command-line entry point (typer)
  config/
    titles.yaml          statement title patterns and locator weights
    template_rules.yaml  Template ID keywords, excluded-table wording, industry rules
```

## What each stage does

**1. Ingest** (`ingest.py`)
- Reads every page with PyMuPDF (`page.get_text("words")`), keeping each word's bounding box.
- Removes the ASIC lodgement stamp ("Page x of y DocId … ACN …") and printed page footers, so they don't pollute titles or numbers.
- Classifies each page as `text`, `image-only` (a scan) or `garbled` (a broken font encoding, detected by too few real words). Only `text` pages are read.

**2. Locate** (`locate.py`)
- Scores every text page as a P&L candidate.
- Points are given for:
  - a title from `titles.yaml` in the top 30% of the page (it must be most of its line, so prose doesn't count);
  - year headers;
  - a Note column;
  - rows of numbers;
  - a "profit/loss for the year" line.
- Points are taken off for:
  - contents pages;
  - prose that mentions "profit or loss";
  - pages headed by another statement or "Notes to the financial statements".
- A statement that continues onto the next page is joined.

**3. Metadata** (`metadata.py`)
- Reads the entity name above the title and the period from "for the year ended 31 December 2024".
- Finds the year columns and their positions, which Stage 4 uses.
- Reads the scale from the unit heading: `$` means units, `$'000` thousands, `$M` or `$Million` millions.
- If the header doesn't state the currency or rounding, the rest of the report is searched for wording such as "presented in Australian dollars" or "rounded to the nearest hundred thousand dollars". When no currency is printed, AUD is assumed and flagged.

**4. Tables** (`tables.py`)
- Groups words into lines by y position.
- Assigns each word to the label, the Note column or a year column (nearest column centre).
- Joins fragments into rows:
  - values printed a few points off their label (Long Reef);
  - labels that wrap onto a second line (YHI, Citigroup);
  - note references floating between rows.
- Gives each row a type: `header`, `line_item` or `total`.
- Parses numbers: `(x)` is negative, `-` is zero, and commas and stray spaces are removed (Long Reef prints `1, 040,797`). The printed text is always kept.

**5–6. Notes** (`notes.py`)
- Parses note references: `3`, `3(a)`, `4 (b)` → `4(b)`, `B.1, B.2` → `[B.1, B.2]`, `C4` → `C.4`.
- Builds a note index from headings such as "3. REVENUE" and "NOTE 2 : REVENUE"; "(continued)" headings extend a note across pages.
- Extracts every table in each note. Tables are split at totals, sub-headings ("(a)", "(b)"), underline rules and page breaks. A running subtotal is merged into the table that continues it (Long Reef 3(a)).
- Marks the table whose total equals the statement line (absolute values, so sign flips are handled).
- When the reference sits on a total row (Long Reef), matches each note table against the lines that total covers.
- Recognises tax reconciliations and deferred-tax tables by their wording. They are kept but not mapped.
- Ignores tables printed in a different scale (Citigroup's `$000` related-party note in a `$Million` statement) and flags them.

**7. Mapping** (`mapping.py`)
- Applies ordered keyword rules from `template_rules.yaml`; the first match wins.
- PL_1 keywords apply only to income lines.
- Context rules:
  - a line under "Revenue" is income;
  - a note line inherits its statement line's ID unless a rule clearly says otherwise;
  - income printed inside an expense note (YHI note 6) is left unmapped and flagged;
  - in a financial-services P&L, only interest on borrowings stays in PL_7.
- Expense lines no rule places go to PL_6. Income lines no rule places are left unmapped and flagged.
- Totals, headers and other comprehensive income are never mapped.

**8. Reconcile** (`reconcile.py`)
- Final value of a line's ID = statement value − note lines moved to other IDs; each moved line is added to its own ID. The calculation is kept as text.
- Double-count guard: a line from a non-matching table in a matched note goes to the only statement line with the same ID, and is flagged as inferred. YHI's superannuation is shown as `(5,160,436 − 489,732) + 489,732`.
- Costs disclosed in a note hanging off a group total (Long Reef's employment costs and depreciation) are moved out of the group's PL_6 lines as a group, and flagged.

**9. Validate** (`validate.py`)
- Each note table adds up to its printed total.
- The matched note table equals its statement line.
- Line items add up to each subtotal and to profit before tax and profit for the year.
- The signed sum of all Template IDs plus unmapped lines equals profit for the year.
- Every check runs for both years.
- Negative income lines and low-confidence mappings are reported as warnings, which don't block acceptance.
- The status is `accepted` only when every check passes; otherwise it is `needs_review`, with the reasons listed.

## Output format

The JSON follows section 5 of the design.

| Part | Contents |
|---|---|
| `statement` | Entity, title, period end, year columns with their period-end dates, currency, scale, rounding, PDF pages, reading method, pages that could not be read |
| `lines` | Every statement row: label, row type, section, note references, printed and parsed values per year, Template ID, mapping method, confidence, page and position, flags |
| `notes` | Every note line: note reference and title, table number, label, values, Template ID, method, the statement line it belongs to, whether it moved, how it was attributed, flags |
| `template_values` | PL_1 to PL_8 plus `unmapped`, per year: calculation text, value, source lines |
| `checks`, `status`, `review_reasons`, `flags` | The arithmetic checks, the overall status, why review is needed, and everything flagged for a reviewer |

Values appear twice: `printed` exactly as in the report, and `value` as a
number in full units. For example, Citigroup's `108.8` ($Million) has a
`value` of 108800000.

In `template_values`, both income and expenses are shown as positive amounts,
as in the case study. A credit printed without brackets among expenses reduces
its ID. Unmapped amounts keep the statement's signs.

## Limitations

- **No OCR yet.**
  - Only pages with a clean text layer are read. Scanned (image-only) and garbled pages are detected in Stage 1 and listed under `statement.unsupported_pages`.
  - If the P&L itself is on such a page, or the whole report is scanned, the tool stops with exit code 2 and the message "unsupported: … need OCR, which is not supported yet". This applies to B&E Foods, Clark Equipment and AusNet from the sample set.
  - The design's next step is Tesseract, with the sum checks catching misreads.
- **No embedding layer yet.** Labels that the keyword and context rules can't place fall back to PL_6 (expenses) or are left unmapped (income), with low confidence and a flag.
- **Wide notes are not read.** Examples are segment columns or one column per related party (Citigroup note 26). Such notes are reported as having no matching table, and the statement value is used as printed.
- **Several notes on one line** (`B.1, B.2`) are parsed and extracted, but each note is matched on its own. Matching a combination of tables is not implemented yet.
- **Layouts:** the rules were tuned on three reports. Other layouts may need new title patterns or keywords in the YAML files, which can be added without code changes.
- **Licence:** PyMuPDF is AGPL. For commercial use, buy a licence or swap in pdfplumber/pypdfium2.
