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
from typing import Any

import pytest

from infereval import report as _report
from infereval.benchmark import Benchmark
from infereval.report import (
    CompetingExplanationChecks,
    ConstructValidityClaims,
    ReportVerdict,
)

from ..conftest import clean_structure_report, stable_sweep_summary


def compute_verdict(claims: ConstructValidityClaims, **artifacts: Any) -> ReportVerdict:
    """``infereval.report.compute_verdict`` with a clean structure report
    and a stable sweep summary supplied unless the test passes its own.

    Every claims helper in this module marks ``structural_check_run`` and
    ``sensitivity_sweep_run``, and a check that is declared without its
    artifact caps the verdict. These tests are about the retest, so the
    other two checks are shown.
    """
    artifacts.setdefault("structure_report", clean_structure_report())
    artifacts.setdefault("sweep_summary", stable_sweep_summary())
    return _report.compute_verdict(claims, **artifacts)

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


def test_a_declared_retest_with_no_artifact_is_capped_and_not_downgraded() -> None:
    """With no retest result there is nothing to grade, so there is no
    downgrade. The retest is declared and not shown, which caps the
    verdict."""
    v = compute_verdict(_items_claims(), benchmark=_two_analyst_bench())
    assert v.label == "partially_defensible"
    (line,) = [r for r in v.rationale if "is declared and not shown" in r]
    assert line.startswith("`test_retest_run` is marked True, but no retest result was supplied")
    assert not [r for r in v.rationale if "Verdict lowered" in r]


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
    early = (60, MODERATE, 0.650, 0.190)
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
    (The audit cap formats such a pair itself when no undefined pair
    stands in front of it; see the tests at the end of this file.)"""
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


# ---- v0.17.13: artifacts not written by `infereval retest` ----------------
#
# `infereval retest` writes one of four stability strings, and writes
# "undefined" exactly when κ is null. A hand-edited artifact, or one
# from another tool, can break both. The audit cap must then neither
# be lifted nor raise.

UNKNOWN = "some future wording"


def _pair(interval: int, retest: dict[str, object]) -> dict[str, object]:
    return {"interval_s": interval, "run_id": f"run-at-{interval}", "retest": retest}


def _multi_of(*pairs: dict[str, object]) -> dict[str, object]:
    return {"baseline_run_id": "run-0", "benchmark_id": "b", "pairs": list(pairs)}


def _cap_lines(rationale: list[str]) -> list[str]:
    return [r for r in rationale if "Verdict capped at partially_defensible" in r]


@pytest.mark.parametrize("foreign", [UNKNOWN, "", None, 7])
def test_an_unrecognised_stability_string_cannot_lift_the_undefined_cap(
    foreign: object,
) -> None:
    """Defect: the unrecognised string ranked with "undefined", the
    later interval won the tie, and the cap then looked only at that
    pair's κ, which is a number. The verdict went from
    partially_defensible to defensible when the pair was added."""
    undefined_pair = _pair(0, _single(UNDEFINED, None))
    base = compute_verdict(
        _items_claims(),
        benchmark=_two_analyst_bench(),
        retest_result=_multi_of(undefined_pair),
    )
    assert base.label == "partially_defensible"
    foreign_retest = _single(UNKNOWN, 0.95)
    foreign_retest["stability_verdict"] = foreign
    v = compute_verdict(
        _items_claims(),
        benchmark=_two_analyst_bench(),
        retest_result=_multi_of(undefined_pair, _pair(3600, foreign_retest)),
    )
    assert v.label == "partially_defensible"
    assert len(_cap_lines(v.rationale)) == 1


def test_a_missing_stability_string_cannot_lift_the_undefined_cap() -> None:
    artifact = _multi_of(
        _pair(0, _single(UNDEFINED, None)),
        _pair(60, {"test_retest_kappa": 0.3, "flip_rate": 0.05}),
    )
    v = compute_verdict(
        _items_claims(), benchmark=_two_analyst_bench(), retest_result=artifact
    )
    assert v.label == "partially_defensible"


def test_an_unrecognised_stability_string_is_capped_and_named() -> None:
    """An unrecognised string ranks worst, like an undefined κ: the
    pair caps the verdict. The rationale says the value was not
    recognised, quotes it, names the interval, and does not call a κ
    of 0.3 undefined. The pair is not graded from its κ, so nothing is
    lowered further."""
    artifact = _multi_of(
        _pair(0, _single(STABLE, 1.0)),
        _pair(60, _single(UNKNOWN, 0.3, 0.05)),
    )
    v = compute_verdict(
        _items_claims(), benchmark=_two_analyst_bench(), retest_result=artifact
    )
    assert v.label == "partially_defensible"
    (line,) = _cap_lines(v.rationale)
    assert "at interval 60s" in line
    assert "was not recognised" in line
    assert repr(UNKNOWN) in line
    assert "undefined κ at interval" not in line
    assert not any("Verdict lowered" in r for r in v.rationale)


def test_an_unrecognised_stability_string_is_capped_in_a_single_interval_artifact() -> None:
    """The same record must not read differently outside a ``pairs`` list."""
    v = compute_verdict(
        _items_claims(),
        benchmark=_two_analyst_bench(),
        retest_result=_single(UNKNOWN, 0.3, 0.05),
    )
    assert v.label == "partially_defensible"
    (line,) = _cap_lines(v.rationale)
    assert "was not recognised" in line
    assert repr(UNKNOWN) in line
    assert "has undefined κ" not in line


def test_an_unrecognised_pair_does_not_hide_an_unstable_pair() -> None:
    artifact = _multi_of(
        _pair(0, _single(UNSTABLE, 0.3, 0.3)),
        _pair(3600, _single(UNKNOWN, 0.95)),
    )
    v = compute_verdict(
        _items_claims(), benchmark=_two_analyst_bench(), retest_result=artifact
    )
    assert v.label == "not_defensible"
    assert any("substantively unstable at interval 0s" in r for r in v.rationale)


def test_a_pair_with_no_kappa_caps_whatever_its_stability_string_says() -> None:
    """A hand-edited pair can keep a "stable" string beside a null κ.
    Alone it was capped; a later stable pair of the same rank displaced
    it and lifted the cap."""
    no_kappa = _pair(0, _single(STABLE, None))
    alone = compute_verdict(
        _items_claims(),
        benchmark=_two_analyst_bench(),
        retest_result=_multi_of(no_kappa),
    )
    assert alone.label == "partially_defensible"
    v = compute_verdict(
        _items_claims(),
        benchmark=_two_analyst_bench(),
        retest_result=_multi_of(no_kappa, _pair(3600, _single(STABLE, 1.0))),
    )
    assert v.label == "partially_defensible"
    (line,) = _cap_lines(v.rationale)
    assert "undefined κ at interval 0s" in line


FOREIGN_KINDS: list[dict[str, object]] = [
    _single(STABLE, 1.0),
    _single(MODERATE, 0.703, 0.148),
    _single(UNSTABLE, 0.3, 0.3),
    _single(UNDEFINED, None),
    _single(UNKNOWN, 0.95),
    _single(UNKNOWN, 0.3, 0.3),
    _single("", 0.9),
    {"test_retest_kappa": 0.9, "flip_rate": 0.0},
    _single(UNDEFINED, 0.9),
    _single(STABLE, None),
    _single(MODERATE, None, 0.148),
    _single(UNSTABLE, "0.3", 0.3),  # type: ignore[arg-type]
    _single(STABLE, "1.0"),  # type: ignore[arg-type]
    _single(UNKNOWN, [0.3]),  # type: ignore[arg-type]
]


def test_adding_any_capture_never_raises_the_verdict() -> None:
    """As ``test_adding_a_capture_never_raises_the_verdict``, over
    records ``infereval retest`` cannot write as well: unrecognised,
    empty and missing stability strings, strings that contradict κ,
    and κ values that are not numbers. No combination may raise an
    exception either."""
    for bench in (_single_analyst_bench(), _two_analyst_bench()):
        for first in FOREIGN_KINDS:
            base = compute_verdict(
                _items_claims(),
                benchmark=bench,
                retest_result=_multi_of(_pair(60, first)),
            ).label
            for extra in FOREIGN_KINDS:
                for interval in (0, 60, 3600):
                    both = compute_verdict(
                        _items_claims(),
                        benchmark=bench,
                        retest_result=_multi_of(_pair(60, first), _pair(interval, extra)),
                    ).label
                    assert RANK[both] <= RANK[base], (first, extra, interval, base, both)


@pytest.mark.parametrize("kappa", ["0.3", [0.3], {"value": 0.3}])
def test_the_cap_does_not_raise_on_a_kappa_that_is_not_a_number(kappa: object) -> None:
    """Defect: the cap's own rationale line formatted κ with ``+.3f``
    and raised ValueError or TypeError. The stability string still
    decides: the cap fires, and the downgrade gives not_defensible."""
    for artifact in (
        _single(UNSTABLE, kappa, 0.3),  # type: ignore[arg-type]
        _multi_of(_pair(60, _single(UNSTABLE, kappa, 0.3))),  # type: ignore[arg-type]
    ):
        v = compute_verdict(
            _items_claims(), benchmark=_two_analyst_bench(), retest_result=artifact
        )
        assert v.label == "not_defensible"
        (line,) = _cap_lines(v.rationale)
        assert "(κ unreadable, flip rate = 30.0%)" in line


def test_report_command_renders_a_retest_file_whose_kappa_is_a_string(
    tmp_path: Path,
) -> None:
    """``infereval report --retest`` passes the parsed JSON straight to
    ``compute_verdict``, so the defect was a traceback at the CLI."""
    from click.testing import CliRunner

    from infereval.cli.main import cli
    from infereval.evaluation import EndorsementConfig, evaluate
    from infereval.providers.mock import ScriptedProvider

    bench = _two_analyst_bench()
    eta = evaluate(
        bench,
        ScriptedProvider(responses=["GOOD"] * len(bench.items)),
        config=EndorsementConfig(n_samples=1, question_form="support"),
    )
    bench.dump(tmp_path / "bench.json")
    eta.dump(tmp_path / "eta.json")
    (tmp_path / "claims.json").write_text(
        _items_claims().model_dump_json(), encoding="utf-8"
    )
    (tmp_path / "retest.json").write_text(
        json.dumps(_multi_of(_pair(60, _single(UNSTABLE, "0.3", 0.3)))),  # type: ignore[arg-type]
        encoding="utf-8",
    )
    result = CliRunner().invoke(cli, [
        "report",
        "--evaluation", str(tmp_path / "eta.json"),
        "--benchmark", str(tmp_path / "bench.json"),
        "--claims", str(tmp_path / "claims.json"),
        "--retest", str(tmp_path / "retest.json"),
        "-o", str(tmp_path / "report.md"),
    ])
    assert result.exit_code == 0, result.output
    report = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "κ unreadable" in report
    assert "Mastery claim NOT defensible" in report


def test_cap_lines_for_the_kinds_retest_writes_are_unchanged() -> None:
    """The four cap lines for records of the kinds ``infereval retest``
    writes (a recognised stability string, and no κ exactly when the
    string says undefined), pinned word for word: the handling of
    foreign records above must not alter them."""
    prefix = "`test_retest_run` is marked True, but the supplied "
    cases: list[tuple[dict[str, object], str]] = [
        (
            _single(UNDEFINED, None),
            prefix + "retest result has undefined κ (degenerate agreement "
            "structure on the comparison column) — the check ran but did not "
            "produce a usable reliability estimate. Verdict capped at "
            "partially_defensible.",
        ),
        (
            _single(UNSTABLE, 0.3, 0.3),
            prefix + "retest result is substantively unstable (κ = +0.300, "
            "flip rate = 30.0%) — the check ran but did not pass. The headline "
            "κ_C cannot be interpreted as signal under this reliability. "
            "Verdict capped at partially_defensible.",
        ),
        (
            _multi((0, STABLE, 1.0, 0.0), (3600, UNDEFINED, None, 0.0)),
            prefix + "multi-interval retest result has undefined κ at interval "
            "3600s (degenerate agreement structure on the comparison column) — "
            "the check ran across 2 intervals but at least one did not produce "
            "a usable reliability estimate. Verdict capped at "
            "partially_defensible.",
        ),
        (
            _multi((0, STABLE, 1.0, 0.0), (3600, UNSTABLE, 0.3, 0.3)),
            prefix + "multi-interval retest result has a substantively-unstable "
            "pair at interval 3600s (κ = +0.300, flip rate = 30.0%); the "
            "headline κ_C cannot be interpreted as signal under this "
            "reliability across the time scales captured. Verdict capped at "
            "partially_defensible.",
        ),
    ]
    for artifact, expected in cases:
        v = compute_verdict(
            _items_claims(), benchmark=_two_analyst_bench(), retest_result=artifact
        )
        assert _cap_lines(v.rationale) == [expected]


# ---- v0.17.13: records with nothing to grade ------------------------------


@pytest.mark.parametrize(
    "record",
    [
        {"stability_verdict": "", "test_retest_kappa": 0.9, "flip_rate": 0.0},
        {"test_retest_kappa": 0.9, "flip_rate": 0.0},
        {
            "stability_verdict": "test-retest reliability is undefined (κ undefined).",
            "test_retest_kappa": 0.9,
            "flip_rate": 0.0,
        },
    ],
    ids=["empty string", "no string", "undefined string beside a kappa"],
)
def test_a_single_interval_record_that_cannot_be_graded_is_capped(
    record: dict[str, object],
) -> None:
    verdict = compute_verdict(
        _items_claims(), benchmark=_two_analyst_bench(), retest_result=record
    )
    assert verdict.label == "partially_defensible"


@pytest.mark.parametrize("kappa", ["n/a", [0.9], True, float("nan"), float("inf")])
def test_a_stable_string_beside_a_kappa_that_is_not_a_number_is_capped(
    kappa: object,
) -> None:
    """Section 2 prints such a κ as undefined; the verdict must not read
    the same record as a stable retest."""
    single: dict[str, object] = {
        "stability_verdict": STABLE,
        "test_retest_kappa": kappa,
        "flip_rate": 0.0,
        "flipped_items": [],
    }
    multi = _multi((60, STABLE, 1.0, 0.0), (3600, STABLE, 1.0, 0.0))
    pairs = multi["pairs"]
    assert isinstance(pairs, list)
    pairs[0]["retest"]["test_retest_kappa"] = kappa
    for artifact in (single, multi):
        verdict = compute_verdict(
            _items_claims(), benchmark=_two_analyst_bench(), retest_result=artifact
        )
        assert verdict.label == "partially_defensible"
        assert any("undefined κ" in line for line in verdict.rationale)


@pytest.mark.parametrize("bad", ["a string", None, 7, ["x"]])
def test_a_pair_whose_retest_record_is_not_an_object_is_capped(bad: object) -> None:
    """Such a pair cannot be graded, so a stable pair beside it must not
    carry the verdict to defensible."""
    alone: dict[str, object] = {
        "schema_version": "1.0",
        "pairs": [{"interval_s": 60, "run_id": "run-1", "retest": bad}],
    }
    beside_stable = _multi((60, STABLE, 1.0, 0.0))
    pairs = beside_stable["pairs"]
    assert isinstance(pairs, list)
    pairs.append({"interval_s": 3600, "run_id": "run-2", "retest": bad})
    for artifact in (alone, beside_stable):
        verdict = compute_verdict(
            _items_claims(), benchmark=_two_analyst_bench(), retest_result=artifact
        )
        assert verdict.label == "partially_defensible"


# ---- v0.17.14: the flip rate grades a pair as well as κ --------------------
#
# κ is computed only over items that got good or bad in both captures,
# so a verdict that flips to or from abstain never enters it. A pair is
# therefore also graded on its flip rate: moderately stable from 10% of
# items flipped, substantively unstable from 20%. The worse of the two
# grades is the pair's level.

BUNDLED_RETESTS = STOP_SIGN_PATH.parents[2] / "experiments" / "results"


def _lowered_line(rationale: list[str]) -> str:
    (line,) = [r for r in rationale if r.startswith("Test-retest reliability is")]
    return line


@pytest.mark.parametrize(
    "flip_rate, label",
    [
        (0.0, "defensible"),
        (0.0999, "defensible"),
        (0.10, "partially_defensible"),
        (3 / 30, "partially_defensible"),
        (0.1999, "partially_defensible"),
        (0.20, "not_defensible"),
        (0.25, "not_defensible"),
    ],
)
def test_flip_rate_lowers_a_pair_that_kappa_grades_stable(flip_rate: float, label: str) -> None:
    v = compute_verdict(
        _items_claims(),
        benchmark=_two_analyst_bench(),
        retest_result=_single(STABLE, 1.0, flip_rate),
    )
    assert v.label == label


def test_the_rationale_names_the_flip_rate_and_its_threshold() -> None:
    moderate = compute_verdict(
        _items_claims(),
        benchmark=_two_analyst_bench(),
        retest_result=_single(STABLE, 1.0, 4 / 30),
    )
    assert _lowered_line(moderate.rationale).startswith(
        "Test-retest reliability is moderately stable (κ = +1.000, 13.3% of items "
        "flipped, at or above the 10% flip-rate threshold): "
    )
    assert "Verdict lowered from defensible to partially_defensible (one tier)." in (
        _lowered_line(moderate.rationale)
    )
    unstable = compute_verdict(
        _items_claims(),
        benchmark=_two_analyst_bench(),
        retest_result=_single(STABLE, 1.0, 0.25),
    )
    assert _lowered_line(unstable.rationale).startswith(
        "Test-retest reliability is substantively unstable (κ = +1.000, 25.0% of items "
        "flipped, at or above the 20% flip-rate threshold): "
    )


def test_a_pair_graded_on_kappa_reads_as_before() -> None:
    """Where κ sets the level, or sets the same level as the flip rate,
    the rationale line is the one written before the flip-rate grade."""
    v = compute_verdict(
        _items_claims(),
        benchmark=_two_analyst_bench(),
        retest_result=_single(MODERATE, 0.703, 0.148),
    )
    assert _lowered_line(v.rationale).startswith(
        "Test-retest reliability is moderately stable (κ = +0.703, 14.8% of items flipped): "
    )


def test_flip_rate_can_set_a_worse_level_than_kappa() -> None:
    v = compute_verdict(
        _items_claims(),
        benchmark=_two_analyst_bench(),
        retest_result=_single(MODERATE, 0.650, 0.30),
    )
    assert v.label == "not_defensible"
    assert "30.0% of items flipped, at or above the 20% flip-rate threshold" in (
        _lowered_line(v.rationale)
    )


def test_undefined_kappa_with_flips_is_capped_and_lowered() -> None:
    """Before, such a pair was only capped: κ could not be computed, so
    there was nothing to grade, although half the verdicts had changed."""
    quiet = compute_verdict(
        _items_claims(),
        benchmark=_two_analyst_bench(),
        retest_result=_single(UNDEFINED, None, 0.05),
    )
    assert quiet.label == "partially_defensible"
    assert not [r for r in quiet.rationale if r.startswith("Test-retest reliability is")]
    v = compute_verdict(
        _items_claims(),
        benchmark=_two_analyst_bench(),
        retest_result=_single(UNDEFINED, None, 0.5),
    )
    assert v.label == "not_defensible"
    assert len(_cap_lines(v.rationale)) == 1
    assert _lowered_line(v.rationale).startswith(
        "Test-retest reliability is substantively unstable (κ undefined, 50.0% of items "
        "flipped, at or above the 20% flip-rate threshold): "
    )


def test_multi_interval_names_the_pair_the_flip_rate_lowers() -> None:
    artifact = _multi((21, UNDEFINED, None, 0.5), (3714, STABLE, 1.0, 0.0))
    v = compute_verdict(_items_claims(), benchmark=_two_analyst_bench(), retest_result=artifact)
    assert v.label == "not_defensible"
    assert _lowered_line(v.rationale).startswith(
        "Test-retest reliability is substantively unstable at interval 21s "
        "(worst pair; κ undefined, 50.0% of items flipped"
    )


def test_flip_rate_is_not_read_unless_the_retest_is_asserted() -> None:
    v = compute_verdict(
        _items_claims(retest_asserted=False),
        benchmark=_two_analyst_bench(),
        retest_result=_single(STABLE, 1.0, 0.5),
    )
    assert v.label == "defensible"


def test_a_record_with_no_readable_flip_rate_is_graded_on_kappa_only() -> None:
    record = _single(STABLE, 1.0)
    for flip_rate in (None, "25%", True):
        record["flip_rate"] = flip_rate
        v = compute_verdict(_items_claims(), benchmark=_two_analyst_bench(), retest_result=record)
        assert v.label == "defensible"


def test_a_bundled_capture_that_changed_half_its_verdicts_is_not_defensible() -> None:
    """The file that showed the gap: 2 of 4 verdicts changed 21 seconds
    apart and 1 of 4 a day and a half later, κ is undefined on both
    pairs, and the verdict was only capped. Both pairs are now
    substantively unstable by flip rate; the rationale names the later
    one, as ties go to the largest interval."""
    path = BUNDLED_RETESTS / "stop_sign" / "retest" / "qwen3-max-intrinsic-multi-retest.json"
    artifact = json.loads(path.read_text())
    assert [(p["interval_s"], p["retest"]["flip_rate"]) for p in artifact["pairs"]] == [
        (21, 0.5), (3714, 0.0), (126737, 0.25),
    ]
    v = compute_verdict(_items_claims(), benchmark=_two_analyst_bench(), retest_result=artifact)
    assert v.label == "not_defensible"
    assert _lowered_line(v.rationale).startswith(
        "Test-retest reliability is substantively unstable at interval 126737s "
        "(worst pair; κ undefined, 25.0% of items flipped"
    )


def test_the_report_sections_show_the_flip_rate_grade() -> None:
    """Sections 2, 4 and 4b must not call a pair stable that the verdict
    lowers for its flip rate."""
    from infereval.evaluation import EndorsementConfig, evaluate
    from infereval.providers.mock import ScriptedProvider
    from infereval.report import collect_negative_findings, render_markdown

    bench = _two_analyst_bench()
    eta = evaluate(
        bench,
        ScriptedProvider(responses=["GOOD"] * len(bench.items)),
        config=EndorsementConfig(n_samples=1, question_form="support"),
    )
    artifact = _multi((60, STABLE, 1.0, 0.0), (3600, STABLE, 1.0, 0.25))
    md = render_markdown(
        evaluation=eta,
        benchmark=bench,
        claims=_items_claims(),
        structure_report=clean_structure_report(),
        sweep_summary=stable_sweep_summary(),
        retest_result=artifact,
    )
    assert "| substantively unstable (by flip rate) |" in md
    assert (
        "**Overall verdict**: substantively unstable (by flip rate) "
        "(worst-case across 2 intervals; driven by interval 3600s)."
    ) in md
    assert (
        "[graded substantively unstable by flip rate: 25.0% of items flipped, "
        "at or above the 20% flip-rate threshold]"
    ) in md
    findings = collect_negative_findings(retest_result=artifact)
    assert any("at interval 3600s" in f.summary for f in findings)
    assert not any("at interval 60s" in f.summary for f in findings)
    assert "Mastery claim NOT defensible" in md.split("## 6. Summary verdict")[1]
