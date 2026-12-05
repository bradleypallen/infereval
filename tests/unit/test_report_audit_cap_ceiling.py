"""Regression tests: the verdict audit caps are ceilings.

``compute_verdict`` audits four things against the supplied artifacts:
structural anomalies, panel size (m < 2 at ``items_in_benchmark``
scope), test-retest stability, and the declared identity criterion.
Each failed audit caps the verdict at ``partially_defensible``.

A cap can lower a verdict; it must not lift one. Before the fix the
``not_defensible`` branch was guarded by ``and audit_passes``, so a
*failed* audit turned a verdict that the claims alone made
``not_defensible`` into ``partially_defensible`` — evidence that a
check did not pass raised the verdict. Reproduced at scope
``general_capacity`` with most required checks missing: a clean
structure file gave ``not_defensible`` and a file with anomalies gave
``partially_defensible``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from infereval.benchmark import Benchmark
from infereval.evaluation import EndorsementConfig, evaluate
from infereval.providers.mock import ScriptedProvider
from infereval.report import (
    CompetingExplanationChecks,
    ConstructValidityClaims,
    compute_verdict,
    render_markdown,
)

STOP_SIGN_PATH = (
    Path(__file__).parent.parent.parent / "examples" / "stop_sign" / "benchmark.json"
)

_RANK = {"not_defensible": 0, "partially_defensible": 1, "defensible": 2}

_CLEAN_STRUCTURE: dict[str, object] = {
    "checks": [{"name": "rsr_role_consistency", "anomalies": []}],
}
_ANOMALOUS_STRUCTURE: dict[str, object] = {
    "checks": [
        {
            "name": "rsr_role_consistency",
            "anomalies": [{"item_id": "i1", "explanation": "role mismatch"}],
        },
    ],
}
_STABLE_RETEST: dict[str, object] = {
    "test_retest_kappa": 0.95,
    "flip_rate": 0.02,
    "stability_verdict": "test-retest reliability is stable (κ = +0.950)",
}
_UNSTABLE_RETEST: dict[str, object] = {
    "test_retest_kappa": 0.30,
    "flip_rate": 0.35,
    "stability_verdict": (
        "test-retest reliability is substantively unstable (κ = +0.300)"
    ),
}
_UNDEFINED_RETEST: dict[str, object] = {
    "test_retest_kappa": None,
    "stability_verdict": "test-retest κ undefined",
}
_UNSTABLE_MULTI_RETEST: dict[str, object] = {
    "baseline_run_id": "run-0",
    "pairs": [
        {"interval_s": 0, "later_run_id": "run-1", "retest": _STABLE_RETEST},
        {"interval_s": 3600, "later_run_id": "run-2", "retest": _UNSTABLE_RETEST},
    ],
}

_CRITERION = {
    "same_provider_model_id": True,
    "cross_update_identity_asserted": True,
    "same_scaffolding": True,
    "unverifiable_caveats": "none beyond the provider's own versioning",
    "rationale": "Two runs minutes apart on one provider snapshot.",
}


def _claims(
    scope: str,
    *,
    carving: bool = True,
    criterion: bool = False,
    **ce: bool,
) -> ConstructValidityClaims:
    return ConstructValidityClaims(
        mastery_sense={"sense": "evaluative", "description": "test claim"},
        scope={"scope": scope, "justification": "test scope"},
        constitution={"position": "evidence_of_mastery", "justification": "test"},
        carving={
            "acknowledges_carving_indexed": carving,
            "notes": "carving documented" if carving else "",
        },
        competing_explanations=CompetingExplanationChecks(**ce),
        reliability={"identity_criterion": _CRITERION} if criterion else None,
    )


def _single_analyst_bench() -> Benchmark:
    bench = Benchmark.load(STOP_SIGN_PATH)
    assert len(bench.analysts) == 1
    return bench


def _two_analyst_bench() -> Benchmark:
    data = json.loads(STOP_SIGN_PATH.read_text(encoding="utf-8"))
    data["analysts"].append({"id": "second", "display_name": "s"})
    for it in data["items"]:
        it["analyst_verdicts"].append(it["analyst_verdicts"][0])
    return Benchmark.model_validate(data)


# ---- The reported reproduction -------------------------------------------


class TestStructuralAuditDoesNotLiftTheVerdict:
    def test_general_capacity_mostly_missing_checks(self) -> None:
        """The reproduction from the report: 8 of 9 required checks are
        missing, so the claims give ``not_defensible``. Anomalies in the
        structure file used to lift that to ``partially_defensible``."""
        claims = _claims("general_capacity", structural_check_run=True)

        clean = compute_verdict(claims, structure_report=_CLEAN_STRUCTURE)
        anomalous = compute_verdict(claims, structure_report=_ANOMALOUS_STRUCTURE)

        assert clean.label == "not_defensible"
        assert anomalous.label == "not_defensible"  # was partially_defensible

    def test_rationale_still_names_the_anomalies(self) -> None:
        """The audit finding is still reported; it just doesn't set the
        verdict. A closing line says so, since the cap's own rationale
        line ends "Verdict capped at partially_defensible"."""
        claims = _claims("general_capacity", structural_check_run=True)
        v = compute_verdict(claims, structure_report=_ANOMALOUS_STRUCTURE)
        assert any("contains 1 anomaly" in r for r in v.rationale)
        assert any(
            "do not lift a verdict" in r and "stays not_defensible" in r
            for r in v.rationale
        )

    def test_no_ceiling_note_when_the_audit_passes(self) -> None:
        claims = _claims("general_capacity", structural_check_run=True)
        v = compute_verdict(claims, structure_report=_CLEAN_STRUCTURE)
        assert v.label == "not_defensible"
        assert not any("do not lift a verdict" in r for r in v.rationale)

    def test_carving_unaddressed_is_not_lifted_either(self) -> None:
        """R19 unaddressed gives ``not_defensible`` even with every
        check marked; structural anomalies must not lift that."""
        claims = _claims(
            "domain_D_as_sampled",
            carving=False,
            criterion=True,
            structural_check_run=True,
            sensitivity_sweep_run=True,
            paraphrase_sweep_run=True,
            cross_panel_check_run=True,
            held_out_items_used=True,
            test_retest_run=True,
        )
        clean = compute_verdict(claims, structure_report=_CLEAN_STRUCTURE)
        anomalous = compute_verdict(claims, structure_report=_ANOMALOUS_STRUCTURE)
        assert clean.label == "not_defensible"
        assert anomalous.label == "not_defensible"

    def test_rendered_report_shows_not_defensible(self) -> None:
        """End to end through ``render_markdown``: the ❌ survives a
        structure file with anomalies."""
        bench = _two_analyst_bench()
        eta = evaluate(
            bench,
            ScriptedProvider(responses=["GOOD"] * len(bench.items)),
            config=EndorsementConfig(n_samples=1),
        )
        md = render_markdown(
            evaluation=eta,
            benchmark=bench,
            claims=_claims("general_capacity", structural_check_run=True),
            structure_report=_ANOMALOUS_STRUCTURE,
        )
        verdict_section = md.split("## 6. Summary verdict")[1]
        assert "❌" in verdict_section
        assert "NOT defensible" in verdict_section
        assert "⚠️" not in verdict_section.split("\n\n")[1]


# ---- The other three audits share the same guard --------------------------


class TestOtherAuditsDoNotLiftTheVerdict:
    def test_single_analyst_panel(self) -> None:
        """Items scope, neither required check marked: 2 of 2 missing,
        so ``not_defensible``. An m=1 benchmark used to lift it."""
        claims = _claims("items_in_benchmark", carving=False)
        two = compute_verdict(claims, benchmark=_two_analyst_bench())
        one = compute_verdict(claims, benchmark=_single_analyst_bench())
        assert two.label == "not_defensible"
        assert one.label == "not_defensible"  # was partially_defensible
        assert any("m=1" in r for r in one.rationale)

    @pytest.mark.parametrize(
        "failing_retest",
        [_UNSTABLE_RETEST, _UNDEFINED_RETEST, _UNSTABLE_MULTI_RETEST],
        ids=["unstable", "undefined-kappa", "multi-interval-unstable"],
    )
    def test_failing_retest(self, failing_retest: dict[str, object]) -> None:
        claims = _claims("general_capacity", criterion=True, test_retest_run=True)
        stable = compute_verdict(claims, retest_result=_STABLE_RETEST)
        failing = compute_verdict(claims, retest_result=failing_retest)
        assert stable.label == "not_defensible"
        assert failing.label == "not_defensible"  # was partially_defensible

    def test_undeclared_identity_criterion(self) -> None:
        declared = _claims("general_capacity", criterion=True, test_retest_run=True)
        undeclared = _claims("general_capacity", criterion=False, test_retest_run=True)
        assert compute_verdict(declared).label == "not_defensible"
        v = compute_verdict(undeclared)
        assert v.label == "not_defensible"  # was partially_defensible
        assert any("identity" in r and "criterion" in r for r in v.rationale)


# ---- The caps still cap ---------------------------------------------------


class TestAuditsStillLowerADefensibleVerdict:
    """The fix must not weaken the caps: each failed audit still takes a
    would-be ``defensible`` down to ``partially_defensible``."""

    _ALL_DOMAIN_CHECKS = {
        "structural_check_run": True,
        "sensitivity_sweep_run": True,
        "paraphrase_sweep_run": True,
        "cross_panel_check_run": True,
        "held_out_items_used": True,
        "test_retest_run": True,
    }

    def test_structural(self) -> None:
        claims = _claims("domain_D_as_sampled", criterion=True, **self._ALL_DOMAIN_CHECKS)
        assert compute_verdict(
            claims, structure_report=_CLEAN_STRUCTURE
        ).label == "defensible"
        assert compute_verdict(
            claims, structure_report=_ANOMALOUS_STRUCTURE
        ).label == "partially_defensible"

    def test_panel(self) -> None:
        claims = _claims(
            "items_in_benchmark",
            carving=False,
            structural_check_run=True,
            sensitivity_sweep_run=True,
        )
        assert compute_verdict(
            claims, benchmark=_two_analyst_bench()
        ).label == "defensible"
        assert compute_verdict(
            claims, benchmark=_single_analyst_bench()
        ).label == "partially_defensible"

    def test_retest(self) -> None:
        claims = _claims("domain_D_as_sampled", criterion=True, **self._ALL_DOMAIN_CHECKS)
        assert compute_verdict(
            claims, retest_result=_STABLE_RETEST
        ).label == "defensible"
        assert compute_verdict(
            claims, retest_result=_UNSTABLE_RETEST
        ).label == "partially_defensible"

    def test_identity_criterion(self) -> None:
        declared = _claims(
            "domain_D_as_sampled", criterion=True, **self._ALL_DOMAIN_CHECKS
        )
        undeclared = _claims(
            "domain_D_as_sampled", criterion=False, **self._ALL_DOMAIN_CHECKS
        )
        assert compute_verdict(declared).label == "defensible"
        assert compute_verdict(undeclared).label == "partially_defensible"

    def test_partial_stays_partial(self) -> None:
        """A verdict that is ``partially_defensible`` on the claims
        (some but not most checks missing) is unchanged by a failed
        audit."""
        claims = _claims(
            "domain_D_as_sampled",
            criterion=True,
            structural_check_run=True,
            sensitivity_sweep_run=True,
            paraphrase_sweep_run=True,
            test_retest_run=True,
        )  # 2 of 6 missing
        assert compute_verdict(
            claims, structure_report=_CLEAN_STRUCTURE
        ).label == "partially_defensible"
        assert compute_verdict(
            claims, structure_report=_ANOMALOUS_STRUCTURE
        ).label == "partially_defensible"


# ---- The invariant, exhaustively ------------------------------------------

_SCOPES = ("items_in_benchmark", "domain_D_as_sampled", "general_capacity")
_CHECK_SETS: tuple[dict[str, bool], ...] = (
    {},
    {"structural_check_run": True},
    {"structural_check_run": True, "test_retest_run": True},
    {"structural_check_run": True, "sensitivity_sweep_run": True},
    {
        "structural_check_run": True,
        "sensitivity_sweep_run": True,
        "paraphrase_sweep_run": True,
        "test_retest_run": True,
    },
    {
        "structural_check_run": True,
        "sensitivity_sweep_run": True,
        "paraphrase_sweep_run": True,
        "cross_panel_check_run": True,
        "held_out_items_used": True,
        "test_retest_run": True,
    },
    {
        "structural_check_run": True,
        "sensitivity_sweep_run": True,
        "paraphrase_sweep_run": True,
        "cross_panel_check_run": True,
        "held_out_items_used": True,
        "training_data_separation_verified": True,
        "cross_domain_comparison_run": True,
        "replication_attempted": True,
        "test_retest_run": True,
    },
)


@pytest.mark.parametrize("scope", _SCOPES)
@pytest.mark.parametrize("checks", _CHECK_SETS, ids=lambda c: f"{len(c)}-checks")
@pytest.mark.parametrize("carving", [True, False], ids=["carving", "no-carving"])
@pytest.mark.parametrize("criterion", [True, False], ids=["criterion", "no-criterion"])
def test_failing_artifacts_never_raise_the_verdict(
    scope: str, checks: dict[str, bool], carving: bool, criterion: bool
) -> None:
    """For every claims shape in the grid: swapping passing artifacts for
    failing ones never yields a better verdict."""
    claims = _claims(scope, carving=carving, criterion=criterion, **checks)
    passing = compute_verdict(
        claims,
        structure_report=_CLEAN_STRUCTURE,
        benchmark=_two_analyst_bench(),
        retest_result=_STABLE_RETEST,
    )
    failing = compute_verdict(
        claims,
        structure_report=_ANOMALOUS_STRUCTURE,
        benchmark=_single_analyst_bench(),
        retest_result=_UNSTABLE_RETEST,
    )
    assert _RANK[failing.label] <= _RANK[passing.label], (
        f"failing artifacts gave {failing.label!r}, "
        f"passing artifacts gave {passing.label!r}"
    )
