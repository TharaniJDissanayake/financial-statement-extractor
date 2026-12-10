"""Command-line entry point: `uv run extract report.pdf --out report.json`."""

from __future__ import annotations

from pathlib import Path

import typer

from .pipeline import UnsupportedDocument, extract

app = typer.Typer(add_completion=False, help="Extract the P&L, its notes and Template ID values from an annual report PDF.")


@app.command()
def main(
    pdf: Path = typer.Argument(..., exists=True, dir_okay=False, help="Annual report PDF (clean text layer)."),
    out: Path = typer.Option(None, "--out", "-o", help="Where to write the JSON record. Prints to stdout if omitted."),
    case_study_mode: bool = typer.Option(
        False, "--case-study-mode",
        help="Reproduce the brief's Figure 1 worked example: only the Figure 1 lines, credits summed as positives."),
    summary: bool = typer.Option(True, "--summary/--no-summary", help="Print a short summary to stderr."),
) -> None:
    try:
        result = extract(pdf, case_study=case_study_mode)
    except UnsupportedDocument as e:
        typer.echo(f"unsupported: {e}", err=True)
        raise typer.Exit(code=2)
    except LookupError as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(code=1)

    text = result.model_dump_json(indent=2)
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
    else:
        typer.echo(text)

    if summary:
        s = result.statement
        typer.echo(f"\n{s.entity} - {s.title} (PDF page {s.pages}), {s.currency} {s.scale}, years {s.years}", err=True)
        years = s.years
        width = max(len(v.calculation) for v in result.template_values) if result.template_values else 20
        width = min(width, 60)
        typer.echo(f"{'ID':9} " + "  ".join(f"{y:>{width}}" for y in years), err=True)
        by = {(v.template_id, v.year): v for v in result.template_values}
        for tid in dict.fromkeys(v.template_id for v in result.template_values):
            typer.echo(f"{tid:9} " + "  ".join(f"{by[(tid, y)].calculation[:width]:>{width}}" for y in years), err=True)
        failed = [c for c in result.checks if c.result == "fail"]
        passed = sum(c.result == "pass" for c in result.checks)
        typer.echo(f"checks: {passed} passed, {len(failed)} failed -> status: {result.status}", err=True)
        for r in result.review_reasons:
            typer.echo(f"  - {r}", err=True)
        if out:
            typer.echo(f"written: {out}", err=True)


if __name__ == "__main__":
    app()
