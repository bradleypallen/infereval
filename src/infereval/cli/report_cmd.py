"""``infereval report`` — produce the construct-validity report.

Phase 3.1 of the construct-validity infrastructure (R16-R20). See
:mod:`infereval.report` for the underlying model and rendering.
"""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

import click

from infereval.benchmark import Benchmark
from infereval.evaluation import Evaluation
from infereval.metrics import MetricsReport, cell_summary, consensus_reference
from infereval.report import ConstructValidityClaims, render_markdown

log = logging.getLogger(__name__)


def _build_decomposition_cells(
    eta: Evaluation,
    benchmark: Benchmark,
    tags: tuple[str, ...],
    rsr_targets: tuple[str, ...],
) -> list[dict[str, object]]:
    """Compute per-cell summaries for ``--by-tag`` / ``--by-rsr-target``
    arguments and shape them for
    :func:`infereval.report.collect_negative_findings`.

    Logs each under-powered cell at INFO so the run is auditable.
    """
    report = MetricsReport(eta=eta, benchmark=benchmark)
    cells: list[dict[str, object]] = []
    for tag in tags:
        sub = report.by_tag(tag)
        cs = cell_summary(sub.eta, consensus_reference(sub.eta))
        title = f"By tag: {tag}"
        if cs.is_under_powered:
            log.info(
                "report.cli.under_powered_cell title=%r n_substantive=%d "
                "kappa_C=%s kappa_F=%s",
                title, cs.n_substantive, cs.cohens_kappa, cs.fleiss_kappa,
            )
        cells.append(
            {
                "title": title,
                "n_substantive": cs.n_substantive,
                "cohens_kappa": cs.cohens_kappa,
                "fleiss_kappa": cs.fleiss_kappa,
                "is_under_powered": cs.is_under_powered,
            }
        )
    for target_json in rsr_targets:
        try:
            spec = json.loads(target_json)
            X = frozenset(spec["X"])  # noqa: N806 -- mirrors the RSR-target notation ⟨X, A⟩
            A = frozenset(spec["A"])  # noqa: N806 -- mirrors the RSR-target notation ⟨X, A⟩
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            raise click.UsageError(
                f"--by-rsr-target must be JSON like "
                f'\'{{"X": ["sa"], "A": ["ra"]}}\': {exc}'
            ) from exc
        sub = report.by_rsr_target(X, A)
        cs = cell_summary(sub.eta, consensus_reference(sub.eta))
        title = (
            f"By RSR target: ⟨{{{','.join(sorted(X))}}}, "
            f"{{{','.join(sorted(A))}}}⟩"
        )
        if cs.is_under_powered:
            log.info(
                "report.cli.under_powered_cell title=%r n_substantive=%d "
                "kappa_C=%s kappa_F=%s",
                title, cs.n_substantive, cs.cohens_kappa, cs.fleiss_kappa,
            )
        cells.append(
            {
                "title": title,
                "n_substantive": cs.n_substantive,
                "cohens_kappa": cs.cohens_kappa,
                "fleiss_kappa": cs.fleiss_kappa,
                "is_under_powered": cs.is_under_powered,
            }
        )
    return cells


@click.command(
    "report",
    help="Produce a structured construct-validity report (R16-R20).",
)
@click.option(
    "--init-claims",
    "init_claims",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Write a stub claims.json the analyst can fill in, then exit.",
)
@click.option(
    "--evaluation",
    "evaluation_path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    help="Path to the evaluation JSON. Required when --init-claims is not set.",
)
@click.option(
    "--benchmark",
    "benchmark_path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    help="Path to the source benchmark JSON. Required when --init-claims is not set.",
)
@click.option(
    "--claims",
    "claims_path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    help="Path to the analyst's claims JSON. Required when --init-claims is not set.",
)
@click.option(
    "--structure",
    "structure_path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    help=(
        "Optional: structural-coherence report JSON, written by "
        "`infereval structure <eta.json> --benchmark <benchmark.json> "
        "-o <path>`."
    ),
)
@click.option(
    "--sweep",
    "sweep_path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    help="Optional: sensitivity-sweep summary JSON from `infereval sweep`.",
)
@click.option(
    "--model-fit",
    "model_fit_path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    help=(
        "Optional: factor-effects model fit JSON, written by "
        "`infereval model <eta.json> --benchmark <benchmark.json> "
        "-o <path>`."
    ),
)
@click.option(
    "--retest",
    "retest_path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    help=(
        "Optional: test-retest reliability JSON from `infereval retest`. "
        "The claims flag `test_retest_run` is required at scope >= "
        "domain_D_as_sampled (R22). When the claims file marks it, an "
        "unstable retest lowers the verdict at any scope."
    ),
)
@click.option(
    "--by-tag",
    "tags",
    type=str,
    multiple=True,
    help=(
        "Repeat to add a per-tag decomposition cell. Under-powered cells "
        "(substantive-n < 10) surface as section 4b negative findings "
        "(v0.8.0 / #84)."
    ),
)
@click.option(
    "--by-rsr-target",
    "rsr_targets",
    type=str,
    multiple=True,
    help=(
        'Repeat to add a per-RSR-target decomposition cell. Each value '
        'is JSON like \'{"X": ["sa"], "A": ["ra"]}\'. Same under-powered '
        "treatment as --by-tag."
    ),
)
@click.option(
    "-o", "--output",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Output path for the Markdown report. Defaults to stdout.",
)
@click.option(
    "--suppress-negatives",
    "suppress_negatives",
    is_flag=True,
    default=False,
    help="Suppress the Negative findings section. The fact of suppression "
    "is documented in the report header and the Summary verdict is "
    "downgraded one tier. The framework's normal posture is to surface "
    "negative findings by default.",
)
def report_cmd(
    init_claims: Path | None,
    evaluation_path: Path | None,
    benchmark_path: Path | None,
    claims_path: Path | None,
    structure_path: Path | None,
    sweep_path: Path | None,
    model_fit_path: Path | None,
    retest_path: Path | None,
    tags: tuple[str, ...],
    rsr_targets: tuple[str, ...],
    output: Path | None,
    suppress_negatives: bool = False,
) -> None:
    """Run the report builder; either emit a stub claims file or render the report."""
    if init_claims is not None:
        # Just write the stub and exit.
        stub = ConstructValidityClaims.stub()
        init_claims.parent.mkdir(parents=True, exist_ok=True)
        init_claims.write_text(stub.model_dump_json(indent=2) + "\n", encoding="utf-8")
        click.echo(f"OK: wrote stub claims file to {init_claims}")
        click.echo("Edit each FILL IN field, then run `infereval report` with the file via --claims.")
        return

    # Full report path.
    if not (evaluation_path and benchmark_path and claims_path):
        click.echo(
            "ERROR: --evaluation, --benchmark, and --claims are all required "
            "(unless --init-claims is supplied).",
            err=True,
        )
        sys.exit(2)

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

    try:
        claims_raw = json.loads(claims_path.read_text(encoding="utf-8"))
        claims = ConstructValidityClaims.model_validate(claims_raw)
    except Exception as exc:  # noqa: BLE001
        click.echo(f"ERROR: could not parse claims file: {exc}", err=True)
        sys.exit(2)

    structure_report = _load_structure_report(structure_path)
    model_fit = _load_optional_json(model_fit_path)
    # `structure -o` and `model -o` record the evaluation and the benchmark
    # they were run on. A file that names another one is not evidence about
    # this evaluation.
    _refuse_artifact_for_another_run(
        "--structure", structure_path, structure_report, evaluation.id, benchmark.id
    )
    _refuse_artifact_for_another_run(
        "--model-fit", model_fit_path, model_fit, evaluation.id, benchmark.id
    )

    decomposition_cells: list[dict[str, object]] | None = None
    if tags or rsr_targets:
        decomposition_cells = _build_decomposition_cells(
            evaluation, benchmark, tags, rsr_targets
        )

    markdown = render_markdown(
        evaluation=evaluation,
        benchmark=benchmark,
        claims=claims,
        structure_report=structure_report,
        sweep_summary=_load_optional_json(sweep_path),
        model_fit=model_fit,
        retest_result=_load_optional_json(retest_path),
        decomposition_cells=decomposition_cells,
        suppress_negatives=suppress_negatives,
    )

    if output is None:
        click.echo(markdown)
    else:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(markdown, encoding="utf-8")
        click.echo(f"OK: wrote {output}")
    log.info(
        "report.cli.done evaluation=%s benchmark=%s structure=%s sweep=%s "
        "model_fit=%s retest=%s",
        evaluation_path, benchmark_path, structure_path, sweep_path,
        model_fit_path, retest_path,
    )


def _refuse_artifact_for_another_run(
    option: str,
    path: Path | None,
    data: dict[str, object] | None,
    evaluation_id: str,
    benchmark_id: str,
) -> None:
    """Exit 2 when an artifact file names another evaluation or benchmark.

    Only ids the file records are compared; a file without them (one built
    by hand) is accepted as before.
    """
    if data is None:
        return
    for key, expected in (("evaluation_id", evaluation_id), ("benchmark_id", benchmark_id)):
        recorded = data.get(key)
        if isinstance(recorded, str) and recorded != expected:
            log.error(
                "report.cli.artifact_for_another_run option=%s path=%s key=%s "
                "recorded=%r expected=%r",
                option, path, key, recorded, expected,
            )
            click.echo(
                f"ERROR: {option} file {path} records {key}={recorded!r}, but this "
                f"report is for {key}={expected!r}. Pass the file written for this "
                "evaluation and benchmark.",
                err=True,
            )
            sys.exit(2)


def _load_optional_json(path: Path | None) -> dict[str, object] | None:
    if path is None:
        return None
    try:
        data: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log.error("report.cli.artifact_unreadable path=%s error=%s", path, exc)
        click.echo(f"ERROR: could not read {path}: {exc}", err=True)
        sys.exit(2)
    if not isinstance(data, dict):
        log.error("report.cli.artifact_not_object path=%s top_level=%s", path, type(data).__name__)
        click.echo(f"ERROR: {path} is not a JSON object.", err=True)
        sys.exit(2)
    return data


def _load_structure_report(path: Path | None) -> dict[str, object] | None:
    """Load the ``--structure`` file, refusing one whose ``checks`` cannot be read.

    Section 4, section 4b and the structural audit cap all read the
    ``checks`` list. A file without one, or one whose entries are not
    objects or carry an ``anomalies`` value that is not a list, gives
    them nothing to count, list or cap on, so it would read as a
    structural pass with no anomalies. The command exits 2 on such a
    file, and on one that is not JSON, and renders nothing.
    """
    if path is None:
        return None
    try:
        data: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log.error("report.cli.structure_unreadable structure=%s error=%s", path, exc)
        click.echo(
            f"ERROR: could not read --structure file {path}: {exc}",
            err=True,
        )
        sys.exit(2)
    if not (isinstance(data, dict) and isinstance(data.get("checks"), list)):
        log.error(
            "report.cli.structure_no_checks_list structure=%s top_level=%s",
            path,
            type(data).__name__,
        )
        click.echo(
            f"ERROR: --structure file {path} has no `checks` list. "
            "Write it with `infereval structure <eta.json> --benchmark "
            "<benchmark.json> -o <path>`.",
            err=True,
        )
        sys.exit(2)
    checks = data["checks"]
    for index, check in enumerate(checks):
        if isinstance(check, dict) and isinstance(check.get("anomalies", []), list):
            continue
        log.error(
            "report.cli.structure_unreadable_check structure=%s index=%d", path, index
        )
        click.echo(
            f"ERROR: --structure file {path}: entry {index} of `checks` is not a "
            "check with an `anomalies` list. Write the file with `infereval "
            "structure <eta.json> --benchmark <benchmark.json> -o <path>`.",
            err=True,
        )
        sys.exit(2)
    log.info(
        "report.cli.structure_loaded structure=%s checks=%d "
        "declared_total_anomalies=%r framework_version=%r",
        path,
        len(checks),
        data.get("total_anomalies"),
        data.get("framework_version"),
    )
    return data
