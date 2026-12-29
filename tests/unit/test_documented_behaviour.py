"""Behaviour that the docs and the ``infereval structure`` help text state.

``docs/interpreting_metrics.md``, ``docs/architecture.md``, ``CLAUDE.md``
and the ``structure`` help text described behaviour the code does not
have: a five-tier verdict, a verdict downgrade for an unstable sweep, a
claims-file key that suppresses negative findings, a flip-rate threshold
in the retest stability verdict, a thin-margin cutoff that "catches 3/5"
agreements, and an analyst consensus that abstains "when most abstain".
The text was corrected together with these tests. They hold the corrected
statements to the code, so a change that makes one of them false fails
here.

No test relies on the default question form: every evaluation below is
built with ``question_form="support"``.
"""

from __future__ import annotations

import inspect
import typing

import pytest
from click.testing import CliRunner
from pydantic import ValidationError

from infereval import __version__
from infereval.benchmark import Benchmark
from infereval.cli.main import cli
from infereval.evaluation import EndorsementConfig, Evaluation, evaluate
from infereval.metrics import consensus_verdict
from infereval.providers.mock import ScriptedProvider
from infereval.report import (
    CompetingExplanationChecks,
    ConstructValidityClaims,
    ReportVerdict,
    collect_negative_findings,
    compute_verdict,
    render_markdown,
)
from infereval.retest import RetestResult
from infereval.structure import run_all_checks
from infereval.types import Verdict

from ..conftest import clean_structure_report, stable_sweep_summary

# ---- Fixtures -------------------------------------------------------------


def _bench() -> Benchmark:
    """Two analysts and one item on which both say ``good``."""
    return Benchmark.model_validate({
        "schema_version": "1.0",
        "id": "documented-behaviour",
        "bearers": {"p": {"expression": "P"}, "q": {"expression": "Q"}},
        "analysts": [{"id": "a"}, {"id": "b"}],
        "items": [
            {
                "id": "only",
                "premises": ["p"],
                "conclusions": ["q"],
                "analyst_verdicts": ["good", "good"],
            },
        ],
    })


def _eta(bench: Benchmark, responses: list[str]) -> Evaluation:
    """One item, ``len(responses)`` scripted samples, support question form."""
    return evaluate(
        bench,
        ScriptedProvider(responses=responses),
        config=EndorsementConfig(n_samples=len(responses), question_form="support"),
    )


def _claims() -> ConstructValidityClaims:
    """Every check the narrowest scope requires is marked as run."""
    return ConstructValidityClaims(
        mastery_sense={"sense": "evaluative", "description": "test claim"},
        scope={"scope": "items_in_benchmark", "justification": "test scope"},
        constitution={"position": "evidence_of_mastery", "justification": "test"},
        carving={"acknowledges_carving_indexed": False, "notes": ""},
        competing_explanations=CompetingExplanationChecks(
            structural_check_run=True, sensitivity_sweep_run=True
        ),
    )


def _summary_verdict(markdown: str) -> str:
    """The text of the report's section 6, up to the footer rule."""
    section = markdown.split("## 6. Summary verdict", 1)[1]
    return section.split("\n---\n", 1)[0].strip()


# ---- `infereval structure --help` -----------------------------------------


class TestStructureHelp:
    @staticmethod
    def _help() -> str:
        result = CliRunner().invoke(cli, ["structure", "--help"])
        assert result.exit_code == 0, result.output
        return " ".join(result.output.split())

    def test_says_which_metadata_the_evaluation_file_lacks(self) -> None:
        # Role tags are copied into the evaluation file; rsr_target is not.
        flat = self._help()
        assert "rsr_target, which the evaluation file does not carry" in flat
        assert "isn't propagated" not in flat

    def test_states_the_thin_margin_rule(self) -> None:
        flat = self._help()
        assert "strictly below" in flat
        assert "3-to-2" in flat and "3-1-1" in flat
        assert "Catches 3/5" not in flat


class TestWhatTheEvaluationFileCarries:
    def test_tags_are_copied_and_rsr_target_is_not(self) -> None:
        bench = Benchmark.model_validate({
            "schema_version": "1.0",
            "id": "documented-behaviour-tags",
            "bearers": {"p": {"expression": "P"}, "q": {"expression": "Q"}},
            "analysts": [{"id": "a"}],
            "items": [
                {
                    "id": "base",
                    "premises": ["p"],
                    "conclusions": ["q"],
                    "analyst_verdicts": ["good"],
                    "tags": ["base-inference"],
                    "rsr_target": {"X": ["p"], "A": ["q"]},
                },
            ],
        })
        (item,) = _eta(bench, ["GOOD"]).items
        assert item.tags == ["base-inference"]
        assert "rsr_target" not in type(item).model_fields


# ---- Thin-margin cutoff at the default threshold --------------------------


@pytest.mark.parametrize(
    ("split", "responses", "flagged"),
    [
        ("3-to-2", ["GOOD", "GOOD", "GOOD", "BAD", "BAD"], True),
        ("3-1-1", ["GOOD", "GOOD", "GOOD", "BAD", "ABSTAIN"], False),
        ("4-to-1", ["GOOD", "GOOD", "GOOD", "GOOD", "BAD"], False),
    ],
)
def test_default_thin_margin_threshold(
    split: str, responses: list[str], flagged: bool
) -> None:
    bench = _bench()
    eta = _eta(bench, responses)
    assert eta.items[0].model_verdict == Verdict.GOOD, split
    report = run_all_checks(eta, bench)
    (thin,) = [c for c in report.checks if c.name == "thin_margin_agreement"]
    assert thin.items_checked == 1, split
    assert bool(thin.anomalies) is flagged, split


# ---- The report verdict ---------------------------------------------------


class TestReportVerdict:
    def test_has_three_labels(self) -> None:
        label = typing.get_type_hints(ReportVerdict)["label"]
        assert typing.get_args(label) == (
            "defensible",
            "partially_defensible",
            "not_defensible",
        )

    def test_the_model_fit_is_not_an_input_and_the_sweep_only_by_its_presence(self) -> None:
        params = list(inspect.signature(compute_verdict).parameters)
        assert {
            "claims", "structure_report", "benchmark", "retest_result", "sweep_summary",
        } <= set(params)
        assert not [p for p in params if "model" in p]
        # What the sweep found does not move the verdict; whether a
        # declared sweep was supplied does.
        shown = {"structure_report": clean_structure_report()}
        stable = compute_verdict(_claims(), sweep_summary=stable_sweep_summary(), **shown)
        unstable = compute_verdict(
            _claims(), sweep_summary={"stability_verdict": "varies substantively"}, **shown
        )
        absent = compute_verdict(_claims(), **shown)
        assert stable.label == unstable.label == "defensible"
        assert stable.rationale == unstable.rationale
        assert absent.label == "partially_defensible"

    def test_unstable_sweep_and_null_model_fit_leave_the_verdict_alone(self) -> None:
        bench = _bench()
        eta = _eta(bench, ["GOOD"] * 5)
        sweep = {
            "parameter": "n_samples",
            "kappa_c_range": 0.4,
            "stability_verdict": (
                "κ_C range = 0.400; agreement varies substantively across "
                "the sweep range — consider tighter parameter choices or a "
                "wider analyst panel."
            ),
        }
        model_fit = {"factor_wald": {"side_premise": 0.9}}
        # Both are negative findings ...
        sources = {
            f.source
            for f in collect_negative_findings(sweep_summary=sweep, model_fit=model_fit)
        }
        assert sources == {"sweep", "model_fit"}
        # ... and the verdict section is the same as with a stable sweep
        # and no model fit.
        plain = render_markdown(
            evaluation=eta,
            benchmark=bench,
            claims=_claims(),
            structure_report=clean_structure_report(),
            sweep_summary=stable_sweep_summary(),
        )
        with_both = render_markdown(
            evaluation=eta,
            benchmark=bench,
            claims=_claims(),
            structure_report=clean_structure_report(),
            sweep_summary=sweep,
            model_fit=model_fit,
        )
        assert "Mastery claim defensible" in _summary_verdict(plain)
        assert _summary_verdict(with_both) == _summary_verdict(plain)
        assert "Sweep instability" in with_both
        assert "Factor-effects null findings" in with_both

    def test_claims_file_has_no_key_for_suppression(self) -> None:
        assert "negative_findings_suppressed" not in ConstructValidityClaims.model_fields
        raw = _claims().model_dump(mode="json")
        raw["negative_findings_suppressed"] = True
        with pytest.raises(ValidationError, match="negative_findings_suppressed"):
            ConstructValidityClaims.model_validate(raw)


# ---- Retest stability verdict ---------------------------------------------


def _retest(kappa: float, n_disagreements: int) -> RetestResult:
    return RetestResult(
        schema_version="1.0",
        framework_version=__version__,
        benchmark_id="documented-behaviour",
        benchmark_hash=None,
        run_a_id="a",
        run_b_id="b",
        n_items=100,
        n_agreements=100 - n_disagreements,
        n_disagreements=n_disagreements,
        test_retest_kappa=kappa,
    )


def test_retest_stability_verdict_takes_the_worse_of_kappa_and_flip_rate() -> None:
    # Same κ, graded stable on its own; the flip rate sets the level
    # from 10% (moderately stable) and from 20% (substantively unstable).
    assert _retest(0.85, 1).stability_verdict.startswith("test-retest reliability is stable")
    assert _retest(0.85, 9).stability_verdict.startswith("test-retest reliability is stable")
    assert "moderately stable" in _retest(0.85, 10).stability_verdict
    assert "moderately stable" in _retest(0.85, 19).stability_verdict
    assert "substantively unstable" in _retest(0.85, 20).stability_verdict
    assert "at or above the 20% flip-rate threshold" in _retest(0.85, 20).stability_verdict
    # No flips at all does not rescue a κ below the cutoffs.
    assert "moderately stable" in _retest(0.79, 0).stability_verdict
    assert "substantively unstable" in _retest(0.59, 0).stability_verdict


# ---- Analyst consensus ----------------------------------------------------


def test_consensus_counts_an_abstaining_analyst_toward_neither_side() -> None:
    good, bad, abstain = Verdict.GOOD, Verdict.BAD, Verdict.ABSTAIN
    # One `good` against two abstentions is `good`, although most abstain.
    assert consensus_verdict([good, abstain, abstain]) == good
    assert consensus_verdict([bad, abstain, abstain]) == bad
    assert consensus_verdict([good, bad, abstain]) == abstain
