"""``infereval structure <eta.json> --benchmark <bench.json> [-o <out.json>]``.

CLI front-end for :mod:`infereval.structure`. Runs the four structural
coherence checks (containment closure, RSR role consistency, base-case
stability, thin-margin agreement) against a derived ⟨B, I_M⟩ and prints
a human-readable report. With ``-o`` it also writes the report as JSON —
the file ``infereval report --structure`` reads. Phase 2.1 of the
construct-validity infrastructure (R13), plus the within-run part of R22.
"""

from __future__ import annotations

import json
import logging
import sys
import textwrap
from pathlib import Path

import click

from infereval.benchmark import Benchmark
from infereval.evaluation import Evaluation
from infereval.structure import (
    DEFAULT_THIN_MARGIN_THRESHOLD,
    StructuralCheck,
    run_all_checks,
    structural_report_to_dict,
)

log = logging.getLogger(__name__)

_WRAP = 78


def _format_rate(check: StructuralCheck) -> str:
    if check.items_checked == 0:
        return "n/a (no items in scope)"
    pct = (check.items_satisfying / check.items_checked) * 100
    return f"{check.items_satisfying} / {check.items_checked} = {pct:.1f}%"


@click.command(
    "structure",
    help="Run structural coherence checks against an evaluation's derived ⟨B, I_M⟩.",
)
@click.argument(
    "evaluation_path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
)
@click.option(
    "--benchmark",
    "benchmark_path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    required=True,
    help="Path to the source benchmark JSON. Required because the "
    "structural checks need each item's rsr_target, which the evaluation "
    "file does not carry (role tags are copied into the evaluation file; "
    "the checks read them from the benchmark).",
)
@click.option(
    "--thin-margin-threshold",
    type=float,
    default=DEFAULT_THIN_MARGIN_THRESHOLD,
    show_default=True,
    help=(
        "Plurality-margin cutoff: model-vs-analyst agreements whose "
        "margin is strictly below it are flagged as thin (could flip on "
        "a re-run). At the default 0.4 with five samples, a 3-to-2 split "
        "(margin 0.2) is flagged; a 3-1-1 split (margin exactly 0.4) and "
        "a 4-to-1 split (margin 0.6) pass. Raise to be stricter, lower "
        "to be more permissive."
    ),
)
@click.option(
    "-o",
    "--output",
    "output_path",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help=(
        "Optional path to persist the structural report as JSON. The "
        "report renderer (`infereval report --structure`) consumes this "
        "artifact to count anomalies in section 4, list them in section "
        "4b, and apply the structural audit cap to the verdict."
    ),
)
def structure_cmd(
    evaluation_path: Path,
    benchmark_path: Path,
    thin_margin_threshold: float,
    output_path: Path | None,
) -> None:
    """Run the four structural coherence checks and print the report.

    With ``-o``, also write the report as JSON for ``infereval report
    --structure``.
    """
    log.info(
        "structure.cli.start evaluation=%s benchmark=%s "
        "thin_margin_threshold=%s output=%s",
        evaluation_path,
        benchmark_path,
        thin_margin_threshold,
        output_path,
    )

    try:
        evaluation = Evaluation.load(evaluation_path)
    except Exception as exc:  # noqa: BLE001
        click.echo(f"ERROR: could not load evaluation: {exc}", err=True)
        sys.exit(2)

    try:
        benchmark = Benchmark.load(benchmark_path)
    except Exception as exc:  # noqa: BLE001
        click.echo(f"ERROR: could not load benchmark: {exc}", err=True)
        sys.exit(2)

    if evaluation.benchmark_id != benchmark.id:
        click.echo(
            f"ERROR: evaluation references benchmark_id={evaluation.benchmark_id!r} "
            f"but the supplied --benchmark has id={benchmark.id!r}",
            err=True,
        )
        sys.exit(2)

    report = run_all_checks(
        evaluation, benchmark, thin_margin_threshold=thin_margin_threshold
    )
    for check in report.checks:
        log.info(
            "structure.cli.check name=%s items_checked=%d items_satisfying=%d "
            "anomalies=%d anomaly_item_ids=%s",
            check.name,
            check.items_checked,
            check.items_satisfying,
            len(check.anomalies),
            [a.item_id for a in check.anomalies],
        )

    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(structural_report_to_dict(report), indent=2) + "\n",
            encoding="utf-8",
        )
        log.info("structure.cli.wrote output=%s", output_path)

    click.echo("structural coherence report")
    click.echo("===========================")
    click.echo("")
    click.echo(f"evaluation:  {report.evaluation_id}")
    click.echo(f"benchmark:   {report.benchmark_id}")
    click.echo("")

    for check in report.checks:
        # Friendly section headers.
        if check.name == "containment_closure":
            click.echo("Containment closure:")
            if check.items_checked == 0:
                click.echo(
                    "  No self-implications (no item has Γ ∩ Δ ≠ ∅) — "
                    "check vacuously satisfied."
                )
            else:
                click.echo(
                    f"  Self-implications (Γ ∩ Δ ≠ ∅): {check.items_checked} item(s)"
                )
                click.echo(
                    "  All such items are in I_M by construction "
                    "(containment, clause i)."
                )
        elif check.name == "rsr_role_consistency":
            click.echo("RSR role consistency:")
            if check.items_checked == 0:
                click.echo(
                    "  No role-tagged items in scope "
                    "(need rsr_target + a base-inference reference)."
                )
            else:
                click.echo(f"  Role-consistent verdicts: {_format_rate(check)}")
                if check.anomalies:
                    click.echo(f"  Anomalies ({len(check.anomalies)}):")
                    for a in check.anomalies:
                        click.echo(
                            textwrap.fill(
                                f"    - {a.item_id}: expected {a.expected}, "
                                f"got {a.actual}. {a.explanation}",
                                width=_WRAP,
                                subsequent_indent="      ",
                                break_long_words=False,
                                break_on_hyphens=False,
                            )
                        )
        elif check.name == "base_case_stability":
            click.echo("Base-case stability:")
            if check.items_checked == 0:
                click.echo(
                    "  No target has multiple base-inference items — "
                    "check vacuously satisfied."
                )
            else:
                click.echo(
                    f"  Base-stable items: {_format_rate(check)}"
                )
                if check.anomalies:
                    click.echo(f"  Anomalies ({len(check.anomalies)}):")
                    for a in check.anomalies:
                        click.echo(
                            textwrap.fill(
                                f"    - {a.item_id}: {a.explanation}",
                                width=_WRAP,
                                subsequent_indent="      ",
                                break_long_words=False,
                                break_on_hyphens=False,
                            )
                        )
        elif check.name == "thin_margin_agreement":
            click.echo(
                f"Thin-margin agreements (threshold {thin_margin_threshold:.2f}):"
            )
            if check.items_checked == 0:
                click.echo(
                    "  No model-vs-analyst agreements in scope — "
                    "check vacuously satisfied."
                )
            else:
                click.echo(
                    f"  Confidently-supported agreements: {_format_rate(check)}"
                )
                if check.anomalies:
                    click.echo(
                        f"  Thin agreements ({len(check.anomalies)}, "
                        "could flip on a re-run):"
                    )
                    for a in check.anomalies:
                        click.echo(
                            textwrap.fill(
                                f"    - {a.item_id}: {a.actual}",
                                width=_WRAP,
                                subsequent_indent="      ",
                                break_long_words=False,
                                break_on_hyphens=False,
                            )
                        )
        click.echo("")

    if report.all_satisfied:
        click.echo("All structural checks passed.")
    else:
        click.echo(
            f"Structural anomalies: {report.total_anomalies} flagged. "
            "Review the lines above."
        )
    if output_path is not None:
        click.echo("")
        click.echo(f"OK: wrote {output_path}")
    log.info(
        "structure.cli.done evaluation_id=%s benchmark_id=%s anomalies=%d",
        report.evaluation_id,
        report.benchmark_id,
        report.total_anomalies,
    )
