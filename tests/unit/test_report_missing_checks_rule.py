"""The missing-checks rule applies whether or not an audit cap fires.

A cap (single-analyst panel, structural anomalies, unusable retest) is a
ceiling on the verdict. Before v0.17.12 the ``not_defensible`` branch also
required every audit to pass, so a cap could *lift* a verdict: with no
required check run, one analyst gave ``partially_defensible`` where two
analysts gave ``not_defensible``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from infereval.benchmark import Benchmark
from infereval.report import (
    CompetingExplanationChecks,
    ConstructValidityClaims,
    compute_verdict,
)

STOP_SIGN_PATH = (
    Path(__file__).parent.parent.parent / "examples" / "stop_sign" / "benchmark.json"
)
RANK = {"not_defensible": 0, "partially_defensible": 1, "defensible": 2}


def _bench(m: int) -> Benchmark:
    data = json.loads(STOP_SIGN_PATH.read_text())
    data["analysts"] = [{"id": f"a{i}", "display_name": f"a{i}"} for i in range(m)]
    for it in data["items"]:
        it["analyst_verdicts"] = it["analyst_verdicts"][:1] * m
        if it.get("analyst_rationales"):
            it["analyst_rationales"] = it["analyst_rationales"][:1] * m
    return Benchmark.model_validate(data)


def _claims(**checks: bool) -> ConstructValidityClaims:
    return ConstructValidityClaims(
        mastery_sense={"sense": "evaluative", "description": "x"},
        scope={"scope": "items_in_benchmark", "justification": "x"},
        constitution={"position": "evidence_of_mastery", "justification": "x"},
        carving={"acknowledges_carving_indexed": False, "notes": ""},
        competing_explanations=CompetingExplanationChecks(**checks),
    )


def test_single_analyst_does_not_lift_missing_checks_verdict() -> None:
    v = compute_verdict(_claims(), benchmark=_bench(1))
    assert v.label == "not_defensible"
    assert any("m=1" in r for r in v.rationale)


def test_undefined_retest_does_not_lift_missing_checks_verdict() -> None:
    retest = {
        "stability_verdict": "test-retest reliability is undefined",
        "test_retest_kappa": None,
        "flip_rate": 0.0,
        "flipped_items": [],
    }
    v = compute_verdict(
        _claims(test_retest_run=True), benchmark=_bench(2), retest_result=retest
    )
    assert v.label == "not_defensible"


@pytest.mark.parametrize(
    "checks",
    [
        {},
        {"structural_check_run": True},
        {"structural_check_run": True, "sensitivity_sweep_run": True},
    ],
)
def test_fewer_analysts_never_gives_a_higher_verdict(checks: dict[str, bool]) -> None:
    one = compute_verdict(_claims(**checks), benchmark=_bench(1)).label
    two = compute_verdict(_claims(**checks), benchmark=_bench(2)).label
    assert RANK[one] <= RANK[two]


def test_half_of_required_checks_run_still_caps_at_partially() -> None:
    v = compute_verdict(_claims(structural_check_run=True), benchmark=_bench(1))
    assert v.label == "partially_defensible"


def test_rationale_says_the_cap_did_not_set_the_verdict() -> None:
    """When a cap fired but the missing-checks rule gives not_defensible,
    the rationale must not end on "capped at partially_defensible"."""
    v = compute_verdict(_claims(), benchmark=_bench(1))
    assert v.label == "not_defensible"
    assert any("capped at partially_defensible" in r for r in v.rationale)
    assert "so the verdict stays not_defensible" in v.rationale[-1]


def test_no_such_line_when_no_cap_fired() -> None:
    v = compute_verdict(_claims(), benchmark=_bench(2))
    assert v.label == "not_defensible"
    assert not any("set a ceiling" in r for r in v.rationale)
