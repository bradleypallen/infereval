"""v0.17.12: retest instability lowers the report verdict.

Before v0.17.12 a retest affected the verdict only when it was
substantively unstable (κ < 0.6) or had undefined κ, and only as a cap
at ``partially_defensible``. A
moderately-stable retest (0.6 <= κ < 0.8) had no effect, so on a
single-analyst benchmark, where the panel cap already holds the verdict
at ``partially_defensible``, a model whose verdicts changed between
captures got the same verdict as one whose verdicts did not.

The rule now: after the caps, a worst-case "moderately stable" retest
lowers the verdict one tier, and a "substantively unstable" one gives
``not_defensible``. Undefined κ keeps the cap and is not downgraded, a
stable retest leaves the verdict alone, and nothing changes unless
``test_retest_run`` is asserted.
"""

from __future__ import annotations

import json
from pathlib import Path

from infereval.benchmark import Benchmark
from infereval.report import (
    CompetingExplanationChecks,
    ConstructValidityClaims,
    compute_verdict,
)

STOP_SIGN_PATH = (
    Path(__file__).parent.parent.parent / "examples" / "stop_sign" / "benchmark.json"
)

MODERATE = (
    "test-retest reliability is moderately stable (κ = +0.703); "
    "14.8% of items flipped between runs."
)
STABLE = "test-retest reliability is stable (κ = +1.000); verdict-flip rate 0.0%."
UNSTABLE = (
    "test-retest reliability is substantively unstable (κ = +0.300); "
    "30.0% of items flipped between runs."
)


def _items_claims(*, retest_asserted: bool = True) -> ConstructValidityClaims:
    """items_in_benchmark claims with every required check marked run."""
    return ConstructValidityClaims(
        mastery_sense={"sense": "evaluative", "description": "x"},
        scope={"scope": "items_in_benchmark", "justification": "x"},
        constitution={"position": "evidence_of_mastery", "justification": "x"},
        carving={"acknowledges_carving_indexed": False, "notes": ""},
        competing_explanations=CompetingExplanationChecks(
            structural_check_run=True,
            sensitivity_sweep_run=True,
            test_retest_run=retest_asserted,
        ),
    )


def _single(verdict: str, kappa: float | None, flip_rate: float = 0.0) -> dict[str, object]:
    return {
        "stability_verdict": verdict,
        "test_retest_kappa": kappa,
        "flip_rate": flip_rate,
        "flipped_items": [],
    }


def _multi(*pairs: tuple[int, str, float | None, float]) -> dict[str, object]:
    return {
        "schema_version": "1.0",
        "framework_version": "0.17.12",
        "benchmark_id": "b",
        "benchmark_hash": "h",
        "baseline_run_id": "run-0",
        "pairs": [
            {
                "interval_s": interval,
                "run_id": f"run-{i + 1}",
                "retest": _single(verdict, kappa, flip),
            }
            for i, (interval, verdict, kappa, flip) in enumerate(pairs)
        ],
    }


def _single_analyst_bench() -> Benchmark:
    data = json.loads(STOP_SIGN_PATH.read_text())
    data["analysts"] = data["analysts"][:1]
    for it in data["items"]:
        it["analyst_verdicts"] = it["analyst_verdicts"][:1]
        if it.get("analyst_rationales"):
            it["analyst_rationales"] = it["analyst_rationales"][:1]
    return Benchmark.model_validate(data)


def _two_analyst_bench() -> Benchmark:
    data = json.loads(STOP_SIGN_PATH.read_text())
    data["analysts"] = data["analysts"][:1] + [
        {"id": "second", "display_name": "second analyst"}
    ]
    for it in data["items"]:
        it["analyst_verdicts"] = it["analyst_verdicts"][:1] * 2
        if it.get("analyst_rationales"):
            it["analyst_rationales"] = it["analyst_rationales"][:1] * 2
    return Benchmark.model_validate(data)


# ---- moderately stable: one tier down ------------------------------------


def test_moderate_lowers_defensible_to_partially() -> None:
    v = compute_verdict(
        _items_claims(),
        benchmark=_two_analyst_bench(),
        retest_result=_single(MODERATE, 0.703, 0.148),
    )
    assert v.label == "partially_defensible"
    assert any(
        "Verdict lowered from defensible to partially_defensible" in r
        for r in v.rationale
    )
    assert "moderately stable" in v.one_liner


def test_stable_two_analyst_stays_defensible() -> None:
    v = compute_verdict(
        _items_claims(),
        benchmark=_two_analyst_bench(),
        retest_result=_single(STABLE, 1.0),
    )
    assert v.label == "defensible"


def test_moderate_below_single_analyst_cap() -> None:
    """The offside case: m = 1 caps at partially_defensible; a
    moderately-stable retest takes it one tier further."""
    v = compute_verdict(
        _items_claims(),
        benchmark=_single_analyst_bench(),
        retest_result=_single(MODERATE, 0.703, 0.148),
    )
    assert v.label == "not_defensible"
    assert any("m=1" in r for r in v.rationale)
    assert any(
        "Verdict lowered from partially_defensible to not_defensible" in r
        for r in v.rationale
    )


def test_stable_single_analyst_stays_at_cap() -> None:
    """Same benchmark, stable retest: the panel cap alone applies, so
    the two models are now told apart."""
    v = compute_verdict(
        _items_claims(),
        benchmark=_single_analyst_bench(),
        retest_result=_single(STABLE, 1.0),
    )
    assert v.label == "partially_defensible"
    assert not any("Verdict lowered" in r for r in v.rationale)


def test_moderate_on_not_defensible_notes_no_further_downgrade() -> None:
    claims = ConstructValidityClaims(
        mastery_sense={"sense": "evaluative", "description": "x"},
        scope={"scope": "items_in_benchmark", "justification": "x"},
        constitution={"position": "evidence_of_mastery", "justification": "x"},
        carving={"acknowledges_carving_indexed": False, "notes": ""},
        competing_explanations=CompetingExplanationChecks(test_retest_run=True),
    )
    v = compute_verdict(claims, retest_result=_single(MODERATE, 0.703, 0.148))
    assert v.label == "not_defensible"
    assert any("no further downgrade" in r for r in v.rationale)


# ---- multi-interval: worst case ------------------------------------------


def test_multi_interval_worst_moderate_pair_lowers() -> None:
    artifact = _multi((0, STABLE, 1.0, 0.0), (3600, MODERATE, 0.703, 0.148))
    v = compute_verdict(
        _items_claims(), benchmark=_single_analyst_bench(), retest_result=artifact
    )
    assert v.label == "not_defensible"
    assert any("at interval 3600s" in r for r in v.rationale)


def test_multi_interval_all_stable_no_downgrade() -> None:
    artifact = _multi((0, STABLE, 1.0, 0.0), (3600, STABLE, 0.95, 0.04))
    v = compute_verdict(
        _items_claims(), benchmark=_single_analyst_bench(), retest_result=artifact
    )
    assert v.label == "partially_defensible"


# ---- substantively unstable: lowest tier ---------------------------------


def test_substantively_unstable_goes_to_not_defensible() -> None:
    v = compute_verdict(
        _items_claims(),
        benchmark=_two_analyst_bench(),
        retest_result=_single(UNSTABLE, 0.3, 0.3),
    )
    assert v.label == "not_defensible"
    assert any("to the lowest tier" in r for r in v.rationale)


# ---- no downgrade ---------------------------------------------------------


def test_undefined_kappa_keeps_cap_without_downgrade() -> None:
    v = compute_verdict(
        _items_claims(),
        benchmark=_two_analyst_bench(),
        retest_result=_single("test-retest reliability is undefined", None),
    )
    assert v.label == "partially_defensible"
    assert not any("Verdict lowered" in r for r in v.rationale)


def test_not_asserted_no_downgrade() -> None:
    v = compute_verdict(
        _items_claims(retest_asserted=False),
        benchmark=_two_analyst_bench(),
        retest_result=_single(MODERATE, 0.703, 0.148),
    )
    assert v.label == "defensible"


def test_no_retest_artifact_no_downgrade() -> None:
    v = compute_verdict(_items_claims(), benchmark=_two_analyst_bench())
    assert v.label == "defensible"


# ---- multi-interval: an undefined pair must not hide an unstable one ------

UNDEFINED = "test-retest reliability is undefined"
RANK = {"not_defensible": 0, "partially_defensible": 1, "defensible": 2}


def test_undefined_pair_does_not_hide_a_substantively_unstable_pair() -> None:
    """A capture that matches a baseline whose verdicts are all the same
    has undefined κ and ranks worst for the audit cap. The downgrade
    still reads the unstable pair."""
    artifact = _multi((0, UNDEFINED, None, 0.0), (3600, UNSTABLE, 0.3, 0.3))
    v = compute_verdict(
        _items_claims(), benchmark=_two_analyst_bench(), retest_result=artifact
    )
    assert v.label == "not_defensible"
    assert any(
        "substantively unstable at interval 3600s" in r for r in v.rationale
    )


def test_undefined_pair_does_not_hide_a_moderate_pair() -> None:
    artifact = _multi((3600, MODERATE, 0.703, 0.148), (86400, UNDEFINED, None, 0.0))
    v = compute_verdict(
        _items_claims(), benchmark=_single_analyst_bench(), retest_result=artifact
    )
    assert v.label == "not_defensible"
    assert any("moderately stable at interval 3600s" in r for r in v.rationale)


def test_only_undefined_pairs_keep_the_cap_without_downgrade() -> None:
    artifact = _multi((0, UNDEFINED, None, 0.0), (3600, UNDEFINED, None, 0.0))
    v = compute_verdict(
        _items_claims(), benchmark=_two_analyst_bench(), retest_result=artifact
    )
    assert v.label == "partially_defensible"
    assert not any("Verdict lowered" in r for r in v.rationale)


def test_downgrade_reads_the_worst_defined_pair() -> None:
    """Substantively unstable outranks moderately stable, whatever the order."""
    for pairs in (
        ((0, MODERATE, 0.703, 0.148), (3600, UNSTABLE, 0.3, 0.3)),
        ((0, UNSTABLE, 0.3, 0.3), (3600, MODERATE, 0.703, 0.148)),
    ):
        v = compute_verdict(
            _items_claims(),
            benchmark=_two_analyst_bench(),
            retest_result=_multi(*pairs),
        )
        assert v.label == "not_defensible"
        assert any("to the lowest tier" in r for r in v.rationale)


def test_adding_a_capture_never_raises_the_verdict() -> None:
    """For every one-pair artifact of the kinds ``infereval retest``
    writes and every kind of later pair, the verdict with the later
    pair is no higher than without it."""
    kinds = [
        (STABLE, 1.0, 0.0),
        (MODERATE, 0.703, 0.148),
        (UNSTABLE, 0.3, 0.3),
        (UNDEFINED, None, 0.0),
    ]
    for bench in (_single_analyst_bench(), _two_analyst_bench()):
        for first in kinds:
            base = compute_verdict(
                _items_claims(), benchmark=bench, retest_result=_multi((0, *first))
            ).label
            for extra in kinds:
                both = compute_verdict(
                    _items_claims(),
                    benchmark=bench,
                    retest_result=_multi((0, *first), (3600, *extra)),
                ).label
                assert RANK[both] <= RANK[base], (first[0], extra[0], base, both)


def test_ties_within_a_tier_go_to_the_largest_interval() -> None:
    """Two pairs of the same tier: the rationale names the later one,
    whatever the order of the list, though the earlier one has the
    lower κ and the higher flip rate."""
    early = (60, MODERATE, 0.650, 0.200)
    late = (3600, MODERATE, 0.703, 0.148)
    for pairs in ((early, late), (late, early)):
        v = compute_verdict(
            _items_claims(),
            benchmark=_two_analyst_bench(),
            retest_result=_multi(*pairs),
        )
        assert v.label == "partially_defensible"
        line = next(r for r in v.rationale if "Test-retest reliability is" in r)
        assert "moderately stable at interval 3600s" in line
        assert "κ = +0.703" in line


def test_rationale_says_which_pair_only_for_a_multi_interval_artifact() -> None:
    """The reliability section of the report ranks an undefined κ worst
    of all, so the downgrade line must not call its own pair the worst
    case without qualification."""
    multi = compute_verdict(
        _items_claims(),
        benchmark=_two_analyst_bench(),
        retest_result=_multi((0, UNDEFINED, None, 0.0), (3600, UNSTABLE, 0.3, 0.3)),
    )
    line = next(r for r in multi.rationale if "substantively unstable at" in r)
    assert "(worst pair with a defined κ; κ = +0.300" in line
    single = compute_verdict(
        _items_claims(),
        benchmark=_two_analyst_bench(),
        retest_result=_single(MODERATE, 0.703, 0.148),
    )
    line = next(r for r in single.rationale if "moderately stable" in r)
    assert "moderately stable (κ = +0.703" in line
    assert "worst" not in line


def test_a_kappa_that_is_not_a_number_behind_an_undefined_pair_does_not_raise() -> None:
    """A hand-edited artifact can carry κ as a string. Behind an
    undefined pair the downgrade now reads such a pair; it must lower
    the verdict on the stability string and not fail on the format.
    (Where the audit cap formats such a pair itself, it still raises.)"""
    artifact = _multi((0, UNDEFINED, None, 0.0), (60, UNSTABLE, 0.3, 0.3))
    artifact["pairs"][1]["retest"]["test_retest_kappa"] = "0.3"  # type: ignore[index]
    v = compute_verdict(
        _items_claims(), benchmark=_two_analyst_bench(), retest_result=artifact
    )
    assert v.label == "not_defensible"
    assert any("κ unreadable" in r for r in v.rationale)


def test_report_help_states_the_retest_rule() -> None:
    from click.testing import CliRunner

    from infereval.cli.main import cli

    result = CliRunner().invoke(cli, ["report", "--help"])
    assert result.exit_code == 0
    flat = " ".join(result.output.split())
    assert "an unstable retest lowers the verdict at any scope" in flat
    assert "claims flag `test_retest_run` is required at scope" in flat
