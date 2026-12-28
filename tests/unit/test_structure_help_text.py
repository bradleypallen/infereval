"""The ``infereval structure --help`` text, and the facts it states.

Two option descriptions were wrong. ``--benchmark`` said the role tags
are not propagated into the evaluation file; they are, and only
``rsr_target`` is absent from it. ``--thin-margin-threshold`` said the
default 0.4 catches 3-of-5 agreements; the comparison is strict, so a
3-1-1 split (margin exactly 0.4) passes. The boundary itself is pinned
in ``test_structure_thin_margin.py``.
"""

from __future__ import annotations

import json

from click.testing import CliRunner

from infereval.benchmark import Benchmark
from infereval.cli.main import cli
from infereval.evaluation import EndorsementConfig, Evaluation, evaluate
from infereval.providers.mock import ScriptedProvider
from infereval.structure import run_all_checks


def _bench() -> Benchmark:
    """One target: a base inference and a declared defeater."""
    return Benchmark.model_validate({
        "schema_version": "1.0",
        "id": "structure-help-test",
        "bearers": {
            "p": {"expression": "P"},
            "q": {"expression": "Q"},
            "r": {"expression": "R"},
        },
        "analysts": [{"id": "a"}, {"id": "b"}],
        "items": [
            {
                "id": "base",
                "premises": ["p"],
                "conclusions": ["q"],
                "analyst_verdicts": ["good", "good"],
                "tags": ["base-inference"],
                "rsr_target": {"X": ["p"], "A": ["q"]},
            },
            {
                "id": "defeated",
                "premises": ["p", "r"],
                "conclusions": ["q"],
                "analyst_verdicts": ["bad", "bad"],
                "tags": ["defeater"],
                "rsr_target": {"X": ["p"], "A": ["q"]},
            },
        ],
    })


def _eta(bench: Benchmark) -> Evaluation:
    """GOOD on both items: a role-consistency anomaly on the defeater."""
    return evaluate(
        bench,
        ScriptedProvider(responses=["GOOD", "GOOD"]),
        config=EndorsementConfig(n_samples=1, question_form="support"),
    )


def _help() -> str:
    result = CliRunner().invoke(cli, ["structure", "--help"])
    assert result.exit_code == 0
    return " ".join(result.output.split())


def test_benchmark_help_says_what_the_evaluation_file_lacks() -> None:
    flat = _help()
    assert "isn't propagated" not in flat
    assert "rsr_target, which the evaluation file does not carry" in flat
    assert "role tags are copied into the evaluation file" in flat
    assert "the checks read them from the benchmark" in flat


def test_threshold_help_states_the_strict_comparison() -> None:
    flat = _help()
    assert "Catches 3/5" not in flat
    assert "strictly below" in flat
    assert "3-to-2 split (margin 0.2) is flagged" in flat
    assert "3-1-1 split (margin exactly 0.4)" in flat
    assert "4-to-1 split (margin 0.6) pass" in flat


def test_evaluation_file_carries_role_tags_but_not_rsr_target() -> None:
    bench = _bench()
    dumped = json.loads(_eta(bench).model_dump_json())
    assert [item["tags"] for item in dumped["items"]] == [
        ["base-inference"],
        ["defeater"],
    ]
    assert "rsr_target" not in json.dumps(dumped)


def test_checks_read_role_tags_from_the_benchmark() -> None:
    """With the tags removed from the evaluation, the role-consistency
    check still finds the declared defeater: it reads the benchmark."""
    bench = _bench()
    eta = _eta(bench)
    dumped = json.loads(eta.model_dump_json())
    for item in dumped["items"]:
        item["tags"] = []
    untagged = Evaluation.model_validate(dumped)

    with_tags = run_all_checks(eta, bench)
    without_tags = run_all_checks(untagged, bench)
    assert with_tags.total_anomalies == without_tags.total_anomalies == 1
    (anomaly,) = without_tags.checks[1].anomalies
    assert anomaly.item_id == "defeated"
