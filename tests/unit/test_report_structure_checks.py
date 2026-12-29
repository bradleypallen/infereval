"""``infereval report`` counts structural anomalies from ``checks``.

The ``--structure`` file carries a ``checks`` list and a
``total_anomalies`` number. Section 4b and the structural audit cap
always read the list; the Evidence line (section 4) used to print the
number, defaulting to 0 when it was absent. A file whose number
disagreed with its list, or that had no number, therefore showed one
count in section 4 and another in section 4b and the verdict. A file
with no list at all read as a structural pass with no anomalies.

These tests cover the count, the refusal of a file with no ``checks``
list, and that a file written by ``infereval structure -o`` in 0.17.12
is still accepted and read as before.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from click.testing import CliRunner

from infereval.benchmark import Benchmark
from infereval.cli.main import cli
from infereval.evaluation import EndorsementConfig, Evaluation, evaluate
from infereval.providers.mock import ScriptedProvider
from infereval.report import (
    CompetingExplanationChecks,
    ConstructValidityClaims,
    collect_negative_findings,
    compute_verdict,
    render_markdown,
)

from ..conftest import stable_sweep_summary

#: Written by ``infereval structure -o`` of release 0.17.12 (commit
#: d60420e) from :func:`_bench` and :func:`_eta` below. Not regenerated.
WRITTEN_BY_0_17_12 = (
    Path(__file__).resolve().parents[1]
    / "fixtures"
    / "structure_report"
    / "written_by_0.17.12.json"
)


def _bench() -> Benchmark:
    """Two targets and one unrelated item; two analysts."""
    return Benchmark.model_validate({
        "schema_version": "1.0",
        "id": "structure-compat",
        "bearers": {
            k: {"expression": k.upper()} for k in ["p", "q", "r", "s", "t", "u"]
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
            {
                "id": "base2a",
                "premises": ["u"],
                "conclusions": ["q"],
                "analyst_verdicts": ["good", "good"],
                "tags": ["base-inference"],
                "rsr_target": {"X": ["u"], "A": ["q"]},
            },
            {
                "id": "base2b",
                "premises": ["u", "s"],
                "conclusions": ["q"],
                "analyst_verdicts": ["good", "good"],
                "tags": ["base-inference"],
                "rsr_target": {"X": ["u"], "A": ["q"]},
            },
            {
                "id": "thin",
                "premises": ["t"],
                "conclusions": ["q"],
                "analyst_verdicts": ["good", "good"],
            },
        ],
    })


def _eta(bench: Benchmark, *, clean: bool = False) -> Evaluation:
    """Four anomalies in three checks, or none when ``clean``.

    Anomalous: GOOD on the declared defeater (role consistency), the two
    base items of the second target disagree (base-case stability, two
    anomalies), and the model agrees with the analysts on ``thin`` by 3
    samples to 2 (thin margin).
    """
    if clean:
        responses = ["GOOD"] * 5 + ["BAD"] * 5 + ["GOOD"] * 15
    else:
        responses = (
            ["GOOD"] * 5
            + ["GOOD"] * 5
            + ["GOOD"] * 5
            + ["BAD"] * 5
            + ["GOOD", "GOOD", "GOOD", "BAD", "BAD"]
        )
    # The scripted GOOD / BAD replies are answers to the support question.
    return evaluate(
        bench,
        ScriptedProvider(responses=responses),
        config=EndorsementConfig(n_samples=5, question_form="support"),
        run_id="structure-compat-run",
    )


def _claims(**ce_overrides: bool) -> ConstructValidityClaims:
    return ConstructValidityClaims(
        mastery_sense={"sense": "evaluative", "description": "test claim"},
        scope={"scope": "items_in_benchmark", "justification": "test scope"},
        constitution={"position": "evidence_of_mastery", "justification": "test"},
        carving={"acknowledges_carving_indexed": False, "notes": ""},
        competing_explanations=CompetingExplanationChecks(**ce_overrides),
    )


def _one_anomaly_checks() -> list[dict[str, object]]:
    return [
        {
            "name": "rsr_role_consistency",
            "anomalies": [{"item_id": "a9", "explanation": "role mismatch"}],
        },
        {"name": "base_case_stability", "anomalies": []},
    ]


def _render(structure_report: dict[str, object]) -> str:
    bench = _bench()
    return render_markdown(
        evaluation=_eta(bench, clean=True),
        benchmark=bench,
        claims=_claims(structural_check_run=True, sensitivity_sweep_run=True),
        structure_report=structure_report,
    )


def _write_report_inputs(tmp_path: Path, *, clean: bool = False) -> list[str]:
    """Dump a benchmark, an evaluation and a claims file; return the
    ``report`` arguments that name them."""
    bench = _bench()
    bench_path = tmp_path / "bench.json"
    bench.dump(bench_path)
    eta_path = tmp_path / "eta.json"
    _eta(bench, clean=clean).dump(eta_path)
    claims_path = tmp_path / "claims.json"
    claims_path.write_text(
        _claims(structural_check_run=True, sensitivity_sweep_run=True)
        .model_dump_json(),
        encoding="utf-8",
    )
    # The claims declare a sensitivity sweep; a declared check counts only
    # when its artifact is supplied.
    sweep_path = tmp_path / "sweep-summary.json"
    sweep_path.write_text(json.dumps(stable_sweep_summary()), encoding="utf-8")
    return [
        "report",
        "--evaluation", str(eta_path),
        "--benchmark", str(bench_path),
        "--claims", str(claims_path),
        "--sweep", str(sweep_path),
    ]


# ---- The count comes from `checks` ----------------------------------------


class TestReportCountsFromChecks:
    def test_missing_key_is_computed(self) -> None:
        """A file made with bare ``dataclasses.asdict`` has no
        ``total_anomalies`` key. The Evidence line used to print 0 for
        it while section 4b listed the anomaly."""
        md = _render({"checks": _one_anomaly_checks()})
        assert "1 anomalies flagged across the bundled checks" in md
        assert "### Structural anomalies (1 flagged)" in md

    def test_wrong_key_is_overridden_and_logged(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING, logger="infereval.report"):
            md = _render({"total_anomalies": 0, "checks": _one_anomaly_checks()})
        assert "1 anomalies flagged across the bundled checks" in md
        assert "0 anomalies flagged" not in md
        (record,) = [
            r for r in caplog.records if "total_anomalies_mismatch" in r.getMessage()
        ]
        assert "declared=0" in record.getMessage()
        assert "counted_from_checks=1" in record.getMessage()

    def test_matching_key_logs_nothing(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING, logger="infereval.report"):
            md = _render({"total_anomalies": 1, "checks": _one_anomaly_checks()})
        assert "1 anomalies flagged across the bundled checks" in md
        assert not caplog.records

    def test_evidence_findings_and_verdict_agree(self) -> None:
        """One list, three readers: section 4, section 4b and the cap."""
        sr: dict[str, object] = {
            "total_anomalies": 7,  # wrong on purpose
            "checks": _one_anomaly_checks(),
        }
        md = _render(sr)
        findings = collect_negative_findings(structure_report=sr)
        verdict = compute_verdict(
            _claims(structural_check_run=True, sensitivity_sweep_run=True),
            structure_report=sr,
        )
        assert len(findings) == 1
        assert "1 anomalies flagged across the bundled checks" in md
        assert "7 anomalies" not in md
        assert any("contains 1 anomaly" in r for r in verdict.rationale)

    def test_evidence_line_counts_as_the_audit_cap_counts(self) -> None:
        """The Evidence line and the cap count by one rule, entry by
        entry: an entry that is not a check, a check with no anomalies
        key and a check whose anomalies are not a list all count zero."""
        sr: dict[str, object] = {
            "checks": [
                {
                    "name": "rsr_role_consistency",
                    "anomalies": [
                        {"item_id": "a1", "explanation": "role mismatch"},
                        {"item_id": "a2", "explanation": "role mismatch"},
                    ],
                },
                "not a check",
                {"name": "base_case_stability"},
                {"name": "thin_margin_agreement", "anomalies": "none"},
            ],
        }
        md = _render(sr)
        verdict = compute_verdict(
            _claims(structural_check_run=True, sensitivity_sweep_run=True),
            structure_report=sr,
        )
        assert "2 anomalies flagged across the bundled checks" in md
        assert "### Structural anomalies (2 flagged)" in md
        assert any("contains 2 anomalies" in r for r in verdict.rationale)

    def test_missing_key_logs_no_mismatch(self, caplog: pytest.LogCaptureFixture) -> None:
        with caplog.at_level(logging.WARNING, logger="infereval.report"):
            _render({"checks": _one_anomaly_checks()})
        assert not [r for r in caplog.records if "total_anomalies_mismatch" in r.getMessage()]

    def test_anomaly_entries_that_are_not_objects_count_and_are_listed(self) -> None:
        """Section 4, section 4b and the cap agree on a list of bare ids."""
        sr: dict[str, object] = {
            "checks": [{"name": "base_case_stability", "anomalies": ["base2a", "base2b"]}]
        }
        md = _render(sr)
        findings = collect_negative_findings(structure_report=sr)
        verdict = compute_verdict(
            _claims(structural_check_run=True, sensitivity_sweep_run=True),
            structure_report=sr,
        )
        assert "2 anomalies flagged across the bundled checks" in md
        assert "### Structural anomalies (2 flagged)" in md
        assert [f.summary for f in findings] == [
            "base_case_stability / ?: unreadable anomaly entry 'base2a'",
            "base_case_stability / ?: unreadable anomaly entry 'base2b'",
        ]
        assert any("contains 2 anomalies" in r for r in verdict.rationale)

    @pytest.mark.parametrize("anomalies", [3, True, 2.5, {"i1": "e"}])
    def test_an_anomalies_value_that_is_not_a_list_counts_zero_everywhere(
        self, anomalies: object
    ) -> None:
        """From Python such a report does not raise; the command refuses
        the file (see the refusal tests below)."""
        sr: dict[str, object] = {"checks": [{"name": "c", "anomalies": anomalies}]}
        md = _render(sr)
        assert "0 anomalies flagged across the bundled checks" in md
        assert collect_negative_findings(structure_report=sr) == []

    def test_a_tuple_of_checks_is_read(self) -> None:
        """``dataclasses.asdict`` of a ``StructuralReport`` gives a tuple."""
        sr: dict[str, object] = {"checks": tuple(_one_anomaly_checks())}
        md = _render(sr)
        verdict = compute_verdict(
            _claims(structural_check_run=True, sensitivity_sweep_run=True),
            structure_report=sr,
        )
        assert "1 anomalies flagged across the bundled checks" in md
        assert len(collect_negative_findings(structure_report=sr)) == 1
        assert any("contains 1 anomaly" in r for r in verdict.rationale)

    def test_empty_checks_list_counts_zero(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING, logger="infereval.report"):
            md = _render({"checks": [], "total_anomalies": 0})
        assert "0 anomalies flagged across the bundled checks" in md
        assert not caplog.records

    @pytest.mark.parametrize(
        "structure_report",
        [{"total_anomalies": 3}, {"checks": "none"}, {"checks": None}, {}],
    )
    def test_no_checks_list_is_not_rendered_as_zero(
        self,
        structure_report: dict[str, object],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Callers of ``render_markdown`` are told the file could not be
        read for anomalies; it is not rendered as a count."""
        with caplog.at_level(logging.WARNING, logger="infereval.report"):
            md = _render(structure_report)
        assert "anomalies flagged across the bundled checks" not in md
        assert "Structural coherence checks** (R13): SUPPLIED, but the file" in md
        assert "no `checks` list" in md
        assert any("no_checks_list" in r.getMessage() for r in caplog.records)


# ---- CLI: a file with no `checks` list is refused -------------------------


class TestReportRefusesAStructureFileWithoutChecks:
    @pytest.mark.parametrize(
        "payload",
        [
            {"total_anomalies": 0},
            {"total_anomalies": 0, "checks": "none"},
            {"checks": None},
            {"checks": {"rsr_role_consistency": []}},
            {},
            ["not", "an", "object"],
            "checks",
            None,
        ],
    )
    def test_file_without_a_checks_list(
        self, tmp_path: Path, payload: object, caplog: pytest.LogCaptureFixture
    ) -> None:
        args = _write_report_inputs(tmp_path)
        structure_path = tmp_path / "structure.json"
        structure_path.write_text(json.dumps(payload), encoding="utf-8")
        report_path = tmp_path / "report.md"

        with caplog.at_level(logging.ERROR, logger="infereval.cli.report_cmd"):
            result = CliRunner().invoke(
                cli, [*args, "--structure", str(structure_path), "-o", str(report_path)]
            )
        assert result.exit_code == 2
        assert f"ERROR: --structure file {structure_path} has no `checks` list" in (
            result.output
        )
        assert "infereval structure <eta.json>" in result.output
        assert not report_path.exists()
        assert any(
            "structure_no_checks_list" in r.getMessage() for r in caplog.records
        )

    @pytest.mark.parametrize(
        "payload",
        [
            {"checks": ["containment_closure", "rsr_role_consistency"]},
            {"total_anomalies": 2, "checks": [{"name": "c", "anomalies": {"i1": "e"}}]},
            {"total_anomalies": 3, "checks": [{"name": "c", "anomalies": 3}]},
            {"checks": [{"name": "ok", "anomalies": []}, None]},
        ],
    )
    def test_file_whose_checks_cannot_be_read(self, tmp_path: Path, payload: object) -> None:
        """A list of names, or a count where the anomalies should be,
        would read as a pass with no anomalies."""
        args = _write_report_inputs(tmp_path)
        structure_path = tmp_path / "structure.json"
        structure_path.write_text(json.dumps(payload), encoding="utf-8")
        report_path = tmp_path / "report.md"
        result = CliRunner().invoke(
            cli, [*args, "--structure", str(structure_path), "-o", str(report_path)]
        )
        assert result.exit_code == 2
        assert "of `checks` is not a check with an `anomalies` list" in result.output
        assert result.exception is None or isinstance(result.exception, SystemExit)
        assert not report_path.exists()

    def test_a_check_with_no_anomalies_key_is_accepted(self, tmp_path: Path) -> None:
        args = _write_report_inputs(tmp_path, clean=True)
        structure_path = tmp_path / "structure.json"
        structure_path.write_text(
            json.dumps({"checks": [{"name": "containment_closure"}]}), encoding="utf-8"
        )
        result = CliRunner().invoke(cli, [*args, "--structure", str(structure_path)])
        assert result.exit_code == 0, result.output
        assert "0 anomalies flagged across the bundled checks" in result.output

    def test_nothing_is_rendered_to_stdout(self, tmp_path: Path) -> None:
        args = _write_report_inputs(tmp_path)
        structure_path = tmp_path / "structure.json"
        structure_path.write_text('{"total_anomalies": 0}', encoding="utf-8")
        result = CliRunner().invoke(cli, [*args, "--structure", str(structure_path)])
        assert result.exit_code == 2
        assert "# Construct-validity report" not in result.output

    @pytest.mark.parametrize("text", ["", "not json", '{"checks": [{"name": "x", '])
    def test_file_that_is_not_json(self, tmp_path: Path, text: str) -> None:
        """A truncated file (an interrupted write) has no ``checks``
        list either. It is an error line, not a traceback."""
        args = _write_report_inputs(tmp_path)
        structure_path = tmp_path / "structure.json"
        structure_path.write_text(text, encoding="utf-8")
        report_path = tmp_path / "report.md"
        result = CliRunner().invoke(
            cli, [*args, "--structure", str(structure_path), "-o", str(report_path)]
        )
        assert result.exit_code == 2
        assert f"ERROR: could not read --structure file {structure_path}" in (
            result.output
        )
        assert result.exception is None or isinstance(result.exception, SystemExit)
        assert not report_path.exists()

    def test_a_file_with_no_anomalies_is_still_a_clean_pass(
        self, tmp_path: Path
    ) -> None:
        """The refusal is about a missing list. A file written by
        ``structure -o`` that found nothing has the list, with no
        anomalies in it, and reads as zero."""
        args = _write_report_inputs(tmp_path, clean=True)
        structure_path = tmp_path / "structure.json"
        result = CliRunner().invoke(cli, [
            "structure", str(tmp_path / "eta.json"),
            "--benchmark", str(tmp_path / "bench.json"),
            "-o", str(structure_path),
        ])
        assert result.exit_code == 0, result.output
        result = CliRunner().invoke(cli, [*args, "--structure", str(structure_path)])
        assert result.exit_code == 0, result.output
        assert "0 anomalies flagged across the bundled checks" in result.output
        assert "### Structural anomalies" not in result.output
        assert "Mastery claim defensible" in result.output

    def test_report_without_a_structure_file_still_renders(
        self, tmp_path: Path
    ) -> None:
        """The refusal is for a file that cannot be read, not for a file
        that was not passed. The claims here declare the structural
        check, so without its file the verdict is capped and says why."""
        args = _write_report_inputs(tmp_path, clean=True)
        result = CliRunner().invoke(cli, args)
        assert result.exit_code == 0, result.output
        assert "Structural coherence checks** (R13): NOT SUPPLIED." in result.output
        verdict_section = result.output.split("## 6. Summary verdict")[1]
        assert "Mastery claim partially defensible" in verdict_section
        assert (
            "`structural_check_run` is marked True, but no structure report was "
            "supplied (`--structure`): the check is declared and not shown."
        ) in verdict_section
        assert "`sensitivity_sweep_run` is marked True" not in verdict_section


# ---- A file written by `structure -o` in 0.17.12 --------------------------


class TestFileWrittenByStructureOutputIn01712:
    def test_fixture_is_the_0_17_12_file_for_these_inputs(self) -> None:
        data = json.loads(WRITTEN_BY_0_17_12.read_text(encoding="utf-8"))
        bench = _bench()
        assert data["framework_version"] == "0.17.12"
        assert data["benchmark_id"] == bench.id
        assert data["evaluation_id"] == _eta(bench).id
        assert data["total_anomalies"] == 4
        assert [c["name"] for c in data["checks"]] == [
            "containment_closure",
            "rsr_role_consistency",
            "base_case_stability",
            "thin_margin_agreement",
        ]

    def test_is_accepted_and_reported(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        args = _write_report_inputs(tmp_path)
        report_path = tmp_path / "report.md"
        with caplog.at_level(logging.WARNING, logger="infereval"):
            result = CliRunner().invoke(cli, [
                *args, "--structure", str(WRITTEN_BY_0_17_12), "-o", str(report_path),
            ])
        assert result.exit_code == 0, result.output
        assert result.output == f"OK: wrote {report_path}\n"
        # The file's total equals the count from its list: nothing to warn about.
        assert not [r for r in caplog.records if r.name == "infereval.report"]

        md = report_path.read_text(encoding="utf-8")
        assert (
            "- **Structural coherence checks** (R13): 4 anomalies flagged "
            "across the bundled checks." in md
        )
        # Section 4b lists every anomaly of the file, in the file's order.
        data = json.loads(WRITTEN_BY_0_17_12.read_text(encoding="utf-8"))
        listed = [
            f"- {check['name']} / {a['item_id']}: {a['explanation']}"
            for check in data["checks"]
            for a in check["anomalies"]
        ]
        assert [line.split(":")[0] for line in listed] == [
            "- rsr_role_consistency / defeated",
            "- base_case_stability / base2a",
            "- base_case_stability / base2b",
            "- thin_margin_agreement / thin",
        ]
        block = md.split("### Structural anomalies (4 flagged)\n")[1]
        assert block.splitlines()[:4] == listed
        verdict_section = md.split("## 6. Summary verdict")[1]
        assert "partially defensible" in verdict_section
        assert "4 anomalies" in verdict_section


# ---- The other artifact files ---------------------------------------------


class TestOtherArtifactFilesThatCannotBeRead:
    """``--sweep``, ``--model-fit`` and ``--retest`` files that are not a
    JSON object are an error line and exit code 2, not a traceback."""

    @pytest.mark.parametrize("option", ["--sweep", "--model-fit", "--retest"])
    @pytest.mark.parametrize(
        "text, message",
        [
            ("not json", "ERROR: could not read "),
            ('["a", "list"]', " is not a JSON object."),
            ("null", " is not a JSON object."),
        ],
    )
    def test_error_line_and_exit_code_2(
        self, tmp_path: Path, option: str, text: str, message: str
    ) -> None:
        args = _write_report_inputs(tmp_path)
        artifact = tmp_path / "artifact.json"
        artifact.write_text(text, encoding="utf-8")
        report_path = tmp_path / "report.md"
        result = CliRunner().invoke(cli, [*args, option, str(artifact), "-o", str(report_path)])
        assert result.exit_code == 2
        assert message in result.output
        assert result.exception is None or isinstance(result.exception, SystemExit)
        assert not report_path.exists()


# ---- A file written for another evaluation or benchmark --------------------


class TestArtifactForAnotherRun:
    """``structure -o`` and ``model -o`` record the ids of what they were
    run on; ``report`` refuses a file that names something else."""

    @pytest.mark.parametrize("option", ["--structure", "--model-fit"])
    @pytest.mark.parametrize("key", ["evaluation_id", "benchmark_id"])
    def test_a_mismatched_id_is_refused(self, tmp_path: Path, option: str, key: str) -> None:
        args = _write_report_inputs(tmp_path, clean=True)
        artifact = tmp_path / "artifact.json"
        artifact.write_text(
            json.dumps({"checks": [], "factor_wald": {}, key: "another-run"}), encoding="utf-8"
        )
        report_path = tmp_path / "report.md"
        result = CliRunner().invoke(cli, [*args, option, str(artifact), "-o", str(report_path)])
        assert result.exit_code == 2
        assert f"ERROR: {option} file {artifact} records {key}='another-run'" in result.output
        assert not report_path.exists()

    @pytest.mark.parametrize("option", ["--structure", "--model-fit"])
    def test_matching_ids_and_absent_ids_are_accepted(self, tmp_path: Path, option: str) -> None:
        args = _write_report_inputs(tmp_path, clean=True)
        eta = Evaluation.load(tmp_path / "eta.json")
        for ids in ({"evaluation_id": eta.id, "benchmark_id": eta.benchmark_id}, {}):
            artifact = tmp_path / "artifact.json"
            artifact.write_text(
                json.dumps({"checks": [], "factor_wald": {}, **ids}), encoding="utf-8"
            )
            result = CliRunner().invoke(cli, [*args, option, str(artifact)])
            assert result.exit_code == 0, result.output
