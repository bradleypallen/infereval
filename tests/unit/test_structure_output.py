"""Tests for the JSON form of the structural report.

``infereval structure -o <path>`` writes the file that ``infereval
report --structure <path>`` reads. Before this option existed no
command wrote that file. These tests cover the serializer, the CLI
option (which must leave the text report as it was), and the round trip
from ``structure -o`` into ``report --structure``.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
from pathlib import Path

import pytest
from click.testing import CliRunner

from infereval import __version__
from infereval.benchmark import Benchmark
from infereval.cli.main import cli
from infereval.evaluation import EndorsementConfig, Evaluation, evaluate
from infereval.providers.mock import ScriptedProvider
from infereval.report import (
    CompetingExplanationChecks,
    ConstructValidityClaims,
    collect_negative_findings,
    compute_verdict,
)
from infereval.structure import (
    DEFAULT_THIN_MARGIN_THRESHOLD,
    StructuralReport,
    run_all_checks,
    structural_report_to_dict,
)

from ..conftest import stable_sweep_summary


def _bench() -> Benchmark:
    """Two analysts, one target: a base inference and a declared defeater."""
    return Benchmark.model_validate({
        "schema_version": "1.0",
        "id": "struct-output-test",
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


def _eta(bench: Benchmark, *, defeater_verdict: str) -> Evaluation:
    """Model says GOOD on the base; ``defeater_verdict`` on the defeater.

    ``GOOD`` on the declared defeater is a role-consistency anomaly;
    ``BAD`` is the role-consistent verdict.
    """
    provider = ScriptedProvider(responses=["GOOD", defeater_verdict])
    return evaluate(bench, provider, config=EndorsementConfig(n_samples=1, question_form="support"))


def _multi_bench(n_base: int = 2) -> Benchmark:
    """``n_base`` base inferences on one target, plus one unrelated item."""
    extra = [f"s{i}" for i in range(1, n_base)]
    items: list[dict[str, object]] = [
        {
            "id": f"base{i + 1}",
            "premises": ["p"] if i == 0 else ["p", f"s{i}"],
            "conclusions": ["q"],
            "analyst_verdicts": ["good", "good"],
            "tags": ["base-inference"],
            "rsr_target": {"X": ["p"], "A": ["q"]},
        }
        for i in range(n_base)
    ]
    items.append({
        "id": "thin",
        "premises": ["t"],
        "conclusions": ["q"],
        "analyst_verdicts": ["good", "good"],
    })
    return Benchmark.model_validate({
        "schema_version": "1.0",
        "id": "struct-output-multi",
        "bearers": {k: {"expression": k.upper()} for k in ["p", "q", "t", *extra]},
        "analysts": [{"id": "a"}, {"id": "b"}],
        "items": items,
    })


def _multi_eta(bench: Benchmark) -> Evaluation:
    """Three anomalies in two checks.

    The two base items get different verdicts (two base-case anomalies),
    and the model agrees with the analysts on ``thin`` by 3 samples to 2
    (one thin-margin anomaly).
    """
    responses = ["GOOD"] * 5 + ["BAD"] * 5 + ["GOOD", "GOOD", "GOOD", "BAD", "BAD"]
    return evaluate(
        bench,
        ScriptedProvider(responses=responses),
        config=EndorsementConfig(n_samples=5, question_form="support"),
    )


def _claims(**ce_overrides: bool) -> ConstructValidityClaims:
    return ConstructValidityClaims(
        mastery_sense={"sense": "evaluative", "description": "test claim"},
        scope={"scope": "items_in_benchmark", "justification": "test scope"},
        constitution={"position": "evidence_of_mastery", "justification": "test"},
        carving={"acknowledges_carving_indexed": False, "notes": ""},
        competing_explanations=CompetingExplanationChecks(**ce_overrides),
    )


def _dump(tmp_path: Path, bench: Benchmark, eta: Evaluation) -> tuple[Path, Path]:
    bench_path = tmp_path / "bench.json"
    bench.dump(bench_path)
    eta_path = tmp_path / "eta.json"
    eta.dump(eta_path)
    return eta_path, bench_path


def _write_inputs(tmp_path: Path, *, defeater_verdict: str) -> tuple[Path, Path]:
    bench = _bench()
    return _dump(tmp_path, bench, _eta(bench, defeater_verdict=defeater_verdict))


def _anomaly_ids(report: StructuralReport) -> dict[str, list[str]]:
    return {c.name: [a.item_id for a in c.anomalies] for c in report.checks}


# ---- Serializer -----------------------------------------------------------


class TestStructuralReportToDict:
    def test_carries_the_fields_report_reads(self) -> None:
        bench = _bench()
        report = run_all_checks(_eta(bench, defeater_verdict="GOOD"), bench)
        data = structural_report_to_dict(report)

        # `total_anomalies` is a property, so `dataclasses.asdict` drops
        # it; the serializer must write it out.
        assert "total_anomalies" not in dataclasses.asdict(report)
        assert data["total_anomalies"] == report.total_anomalies == 1
        assert data["all_satisfied"] is False

        checks = data["checks"]
        assert isinstance(checks, list)
        assert [c["name"] for c in checks] == [
            "containment_closure",
            "rsr_role_consistency",
            "base_case_stability",
            "thin_margin_agreement",
        ]
        role = checks[1]
        assert role["items_checked"] == 1
        assert role["items_satisfying"] == 0
        assert role["rate"] == 0.0
        (anomaly,) = role["anomalies"]
        assert anomaly["item_id"] == "defeated"
        assert set(anomaly) == {"item_id", "expected", "actual", "explanation"}
        assert "defeater" in anomaly["explanation"]

    def test_every_anomaly_of_every_check_is_written(self) -> None:
        """More than one anomaly in a check, and anomalies in two checks."""
        bench = _multi_bench()
        report = run_all_checks(_multi_eta(bench), bench)
        assert _anomaly_ids(report) == {
            "containment_closure": [],
            "rsr_role_consistency": [],
            "base_case_stability": ["base1", "base2"],
            "thin_margin_agreement": ["thin"],
        }

        data = structural_report_to_dict(report)
        assert data["total_anomalies"] == 3
        checks = data["checks"]
        assert isinstance(checks, list)
        written = {c["name"]: [a["item_id"] for a in c["anomalies"]] for c in checks}
        assert written == _anomaly_ids(report)
        for check, live in zip(checks, report.checks, strict=True):
            assert check["anomalies"] == [dataclasses.asdict(a) for a in live.anomalies]

    def test_superset_of_asdict(self) -> None:
        """Everything ``dataclasses.asdict`` gives is in the dict, unchanged."""
        bench = _bench()
        report = run_all_checks(_eta(bench, defeater_verdict="GOOD"), bench)
        data = structural_report_to_dict(report)
        plain = json.loads(json.dumps(dataclasses.asdict(report)))
        for key in ("evaluation_id", "benchmark_id", "thin_margin_threshold"):
            assert data[key] == plain[key]
        checks = data["checks"]
        assert isinstance(checks, list)
        for got, want in zip(checks, plain["checks"], strict=True):
            for key, value in want.items():
                assert got[key] == value

    def test_records_provenance(self) -> None:
        bench = _bench()
        eta = _eta(bench, defeater_verdict="BAD")
        data = structural_report_to_dict(
            run_all_checks(eta, bench, thin_margin_threshold=0.25)
        )
        assert data["framework_version"] == __version__
        assert data["evaluation_id"] == eta.id
        assert data["benchmark_id"] == bench.id
        assert data["thin_margin_threshold"] == 0.25

    def test_clean_report(self) -> None:
        bench = _bench()
        report = run_all_checks(_eta(bench, defeater_verdict="BAD"), bench)
        data = structural_report_to_dict(report)
        assert data["total_anomalies"] == 0
        assert data["all_satisfied"] is True
        assert report.thin_margin_threshold == DEFAULT_THIN_MARGIN_THRESHOLD

    def test_round_trips_through_json(self) -> None:
        bench = _multi_bench()
        data = structural_report_to_dict(run_all_checks(_multi_eta(bench), bench))
        assert json.loads(json.dumps(data)) == data

    def test_vacuous_check_rate_is_null(self) -> None:
        """A check with nothing in scope has ``rate`` None, not 0 or 1."""
        bench = _bench()
        data = structural_report_to_dict(
            run_all_checks(_eta(bench, defeater_verdict="BAD"), bench)
        )
        checks = data["checks"]
        assert isinstance(checks, list)
        containment = checks[0]
        assert containment["items_checked"] == 0
        assert containment["rate"] is None

    def test_base_case_text_does_not_depend_on_set_order(self) -> None:
        """The ``actual`` text of a base-case anomaly names the other
        verdicts in sorted order, with no set or enum repr: the file must
        be the same from run to run."""
        bench = _multi_bench(n_base=3)
        eta = evaluate(
            bench,
            ScriptedProvider(responses=["GOOD", "BAD", "ABSTAIN", "GOOD"]),
            config=EndorsementConfig(n_samples=1, question_form="support"),
        )
        data = structural_report_to_dict(run_all_checks(eta, bench))
        checks = data["checks"]
        assert isinstance(checks, list)
        assert [a["actual"] for a in checks[2]["anomalies"]] == [
            "good (other base items on this target: abstain, bad)",
            "bad (other base items on this target: abstain, good)",
            "abstain (other base items on this target: bad, good)",
        ]
        assert "<Verdict" not in json.dumps(data)


# ---- CLI: `infereval structure -o` ---------------------------------------


class TestStructureOutputOption:
    def test_writes_the_serializer_output(self, tmp_path: Path) -> None:
        eta_path, bench_path = _write_inputs(tmp_path, defeater_verdict="GOOD")
        out_path = tmp_path / "nested" / "dir" / "structure.json"

        result = CliRunner().invoke(cli, [
            "structure", str(eta_path), "--benchmark", str(bench_path),
            "-o", str(out_path),
        ])
        assert result.exit_code == 0, result.output

        text = out_path.read_text(encoding="utf-8")
        assert text.endswith("\n")
        data = json.loads(text)
        expected = structural_report_to_dict(
            run_all_checks(Evaluation.load(eta_path), Benchmark.load(bench_path))
        )
        assert data == expected
        assert data["total_anomalies"] == 1
        assert data["benchmark_id"] == "struct-output-test"
        assert len(data["checks"]) == 4

    @pytest.mark.parametrize("defeater_verdict", ["GOOD", "BAD"])
    def test_text_report_is_the_same_with_and_without_the_option(
        self, tmp_path: Path, defeater_verdict: str
    ) -> None:
        eta_path, bench_path = _write_inputs(
            tmp_path, defeater_verdict=defeater_verdict
        )
        base_args = ["structure", str(eta_path), "--benchmark", str(bench_path)]
        without = CliRunner().invoke(cli, base_args)
        with_option = CliRunner().invoke(
            cli, [*base_args, "-o", str(tmp_path / "structure.json")]
        )
        assert without.exit_code == with_option.exit_code == 0
        assert "structural coherence report" in without.output
        # `output` holds stdout and stderr together, so nothing is added
        # to either stream.
        assert with_option.output == without.output

    def test_text_report_is_the_same_when_checks_flag_anomalies(
        self, tmp_path: Path
    ) -> None:
        bench = _multi_bench()
        eta_path, bench_path = _dump(tmp_path, bench, _multi_eta(bench))
        base_args = ["structure", str(eta_path), "--benchmark", str(bench_path)]
        without = CliRunner().invoke(cli, base_args)
        with_option = CliRunner().invoke(
            cli, [*base_args, "-o", str(tmp_path / "structure.json")]
        )
        assert without.exit_code == with_option.exit_code == 0
        assert "Structural anomalies: 3 flagged." in without.output
        assert with_option.output == without.output

    def test_long_option_name(self, tmp_path: Path) -> None:
        eta_path, bench_path = _write_inputs(tmp_path, defeater_verdict="BAD")
        out_path = tmp_path / "structure.json"
        result = CliRunner().invoke(cli, [
            "structure", str(eta_path), "--benchmark", str(bench_path),
            "--output", str(out_path),
        ])
        assert result.exit_code == 0, result.output
        assert json.loads(out_path.read_text(encoding="utf-8"))["total_anomalies"] == 0

    def test_without_option_writes_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        eta_path, bench_path = _write_inputs(tmp_path, defeater_verdict="GOOD")
        # Run from inside the directory, so a file written to the current
        # directory by default would be seen too.
        monkeypatch.chdir(tmp_path)
        before = sorted(p.name for p in tmp_path.iterdir())
        result = CliRunner().invoke(cli, [
            "structure", str(eta_path), "--benchmark", str(bench_path),
        ])
        assert result.exit_code == 0, result.output
        assert sorted(p.name for p in tmp_path.iterdir()) == before

    def test_replaces_an_existing_file(self, tmp_path: Path) -> None:
        eta_path, bench_path = _write_inputs(tmp_path, defeater_verdict="GOOD")
        out_path = tmp_path / "structure.json"
        out_path.write_text('{"stale": true}\n', encoding="utf-8")
        result = CliRunner().invoke(cli, [
            "structure", str(eta_path), "--benchmark", str(bench_path),
            "-o", str(out_path),
        ])
        assert result.exit_code == 0, result.output
        data = json.loads(out_path.read_text(encoding="utf-8"))
        assert "stale" not in data
        assert data["total_anomalies"] == 1

    def test_threshold_is_recorded_in_the_file(self, tmp_path: Path) -> None:
        eta_path, bench_path = _write_inputs(tmp_path, defeater_verdict="BAD")
        out_path = tmp_path / "structure.json"
        result = CliRunner().invoke(cli, [
            "structure", str(eta_path), "--benchmark", str(bench_path),
            "--thin-margin-threshold", "0.6", "-o", str(out_path),
        ])
        assert result.exit_code == 0, result.output
        data = json.loads(out_path.read_text(encoding="utf-8"))
        assert data["thin_margin_threshold"] == 0.6

    @pytest.mark.parametrize("which", ["evaluation", "benchmark"])
    def test_refuses_to_overwrite_an_input(self, tmp_path: Path, which: str) -> None:
        eta_path, bench_path = _write_inputs(tmp_path, defeater_verdict="GOOD")
        target = eta_path if which == "evaluation" else bench_path
        before = target.read_bytes()
        result = CliRunner().invoke(cli, [
            "structure", str(eta_path), "--benchmark", str(bench_path),
            "-o", str(target),
        ])
        assert result.exit_code == 2
        assert f"is the {which} input" in result.output
        assert "structural coherence report" not in result.output
        assert target.read_bytes() == before

    @pytest.mark.parametrize("which", ["evaluation", "benchmark"])
    @pytest.mark.parametrize("link_kind", ["hard_link", "symlink"])
    def test_refuses_to_overwrite_an_input_through_a_link(
        self, tmp_path: Path, which: str, link_kind: str
    ) -> None:
        """Another name for the same file. Through a hard link the
        resolved paths differ and the file is the same; a
        differently-cased spelling on a case-insensitive filesystem is
        the same case."""
        eta_path, bench_path = _write_inputs(tmp_path, defeater_verdict="GOOD")
        target = eta_path if which == "evaluation" else bench_path
        link = tmp_path / "another-name.json"
        if link_kind == "hard_link":
            os.link(target, link)
        else:
            link.symlink_to(target)
        before = target.read_bytes()
        result = CliRunner().invoke(cli, [
            "structure", str(eta_path), "--benchmark", str(bench_path),
            "-o", str(link),
        ])
        assert result.exit_code == 2
        assert f"is the {which} input" in result.output
        assert target.read_bytes() == before

    @pytest.mark.parametrize("which", ["evaluation", "benchmark"])
    @pytest.mark.parametrize("name_kind", ["same_name", "hard_link", "symlink"])
    def test_missing_directory_before_dotdot_does_not_reach_an_input(
        self, tmp_path: Path, which: str, name_kind: str
    ) -> None:
        """`missing/../<input>` cannot be stat'ed until the command has
        created `missing`, and then it is the input."""
        eta_path, bench_path = _write_inputs(tmp_path, defeater_verdict="GOOD")
        target = eta_path if which == "evaluation" else bench_path
        name = target.name
        if name_kind == "hard_link":
            name = "another-name.json"
            os.link(target, tmp_path / name)
        elif name_kind == "symlink":
            name = "another-name.json"
            (tmp_path / name).symlink_to(target)
        before = target.read_bytes()
        result = CliRunner().invoke(cli, [
            "structure", str(eta_path), "--benchmark", str(bench_path),
            "-o", str(tmp_path / "missing" / ".." / name),
        ])
        assert result.exit_code == 2
        assert f"is the {which} input" in result.output
        assert target.read_bytes() == before
        assert not (tmp_path / "missing").exists()

    @pytest.mark.parametrize("which", ["evaluation", "benchmark"])
    def test_refuses_a_differently_cased_spelling_of_an_input(
        self, tmp_path: Path, which: str
    ) -> None:
        eta_path, bench_path = _write_inputs(tmp_path, defeater_verdict="GOOD")
        target = eta_path if which == "evaluation" else bench_path
        variant = target.with_name(target.name.upper())
        if variant.name == target.name or not variant.exists():
            pytest.skip("the filesystem is case-sensitive: a different file")
        before = target.read_bytes()
        result = CliRunner().invoke(cli, [
            "structure", str(eta_path), "--benchmark", str(bench_path),
            "-o", str(variant),
        ])
        assert result.exit_code == 2
        assert f"is the {which} input" in result.output
        assert target.read_bytes() == before

    @pytest.mark.parametrize("which", ["evaluation", "benchmark"])
    def test_asks_again_once_the_output_directory_exists(
        self, tmp_path: Path, which: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """When the real path of the output cannot be examined (a working
        directory deeper than the path limit, for one), the first check
        sees nothing. The command asks again after creating the output
        directory, with the spelling the write will use."""
        import infereval.cli.structure_cmd as structure_cmd

        eta_path, bench_path = _write_inputs(tmp_path, defeater_verdict="GOOD")
        target = eta_path if which == "evaluation" else bench_path
        os.link(target, tmp_path / "another-name.json")
        monkeypatch.setattr(
            structure_cmd,
            "_real",
            lambda path: Path("/nonexistent-for-this-test") / Path(path).name,
        )
        before = target.read_bytes()
        result = CliRunner().invoke(cli, [
            "structure", str(eta_path), "--benchmark", str(bench_path),
            "-o", str(tmp_path / "missing" / ".." / "another-name.json"),
        ])
        assert result.exit_code == 2
        assert f"is the {which} input" in result.output
        assert target.read_bytes() == before

    def test_a_removed_working_directory_is_an_error_not_a_traceback(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A relative output path in a working directory that no longer
        exists: the real path cannot be computed at all."""
        eta_path, bench_path = _write_inputs(tmp_path, defeater_verdict="GOOD")
        gone = tmp_path / "gone"
        gone.mkdir()
        monkeypatch.chdir(gone)
        gone.rmdir()
        result = CliRunner().invoke(cli, [
            "structure", str(eta_path), "--benchmark", str(bench_path),
            "-o", "structure.json",
        ])
        assert result.exit_code == 2
        assert "could not write structure report" in result.output

    def test_a_path_that_cannot_be_examined_is_an_error_not_a_traceback(
        self, tmp_path: Path
    ) -> None:
        """A file name too long for the filesystem cannot be stat'ed.
        The overwrite guard must not raise on it."""
        eta_path, bench_path = _write_inputs(tmp_path, defeater_verdict="GOOD")
        result = CliRunner().invoke(cli, [
            "structure", str(eta_path), "--benchmark", str(bench_path),
            "-o", str(tmp_path / ("x" * 300 + ".json")),
        ])
        assert result.exit_code == 2
        assert "could not write structure report" in result.output

    def test_a_symlink_loop_is_an_error_not_a_traceback(
        self, tmp_path: Path
    ) -> None:
        eta_path, bench_path = _write_inputs(tmp_path, defeater_verdict="GOOD")
        loop_a, loop_b = tmp_path / "loop-a", tmp_path / "loop-b"
        loop_a.symlink_to(loop_b)
        loop_b.symlink_to(loop_a)
        result = CliRunner().invoke(cli, [
            "structure", str(eta_path), "--benchmark", str(bench_path),
            "-o", str(loop_a),
        ])
        assert result.exit_code == 2
        assert "could not write structure report" in result.output

    def test_unwritable_path_is_an_error_not_a_traceback(
        self, tmp_path: Path
    ) -> None:
        eta_path, bench_path = _write_inputs(tmp_path, defeater_verdict="GOOD")
        blocker = tmp_path / "blocker"
        blocker.write_text("a file where a directory is needed", encoding="utf-8")
        result = CliRunner().invoke(cli, [
            "structure", str(eta_path), "--benchmark", str(bench_path),
            "-o", str(blocker / "structure.json"),
        ])
        assert result.exit_code == 2
        assert "ERROR: could not write structure report" in result.output
        # No text report follows a failed write.
        assert "structural coherence report" not in result.output

    def test_logs_each_check_and_the_write(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        eta_path, bench_path = _write_inputs(tmp_path, defeater_verdict="GOOD")
        out_path = tmp_path / "structure.json"
        with caplog.at_level(logging.INFO, logger="infereval.cli.structure_cmd"):
            result = CliRunner().invoke(cli, [
                "structure", str(eta_path), "--benchmark", str(bench_path),
                "-o", str(out_path),
            ])
        assert result.exit_code == 0, result.output
        messages = [r.getMessage() for r in caplog.records]
        per_check = [m for m in messages if m.startswith("structure.cli.check")]
        assert len(per_check) == 4
        assert any(
            "name=rsr_role_consistency" in m and "'defeated'" in m for m in per_check
        )
        (wrote,) = [m for m in messages if m.startswith("structure.cli.wrote")]
        assert str(out_path.resolve()) in wrote
        assert f"bytes={len(out_path.read_bytes())}" in wrote
        assert "sha256=" in wrote

    def test_help_lists_the_option(self) -> None:
        result = CliRunner().invoke(cli, ["structure", "--help"])
        assert result.exit_code == 0
        flat = " ".join(result.output.split())
        assert "-o, --output" in flat
        assert "infereval report --structure" in flat

    def test_report_help_names_the_writing_command(self) -> None:
        result = CliRunner().invoke(cli, ["report", "--help"])
        assert result.exit_code == 0
        flat = " ".join(result.output.split())
        assert "written by `infereval structure" in flat
        assert "-o <path>`" in flat


# ---- Round trip: `structure -o` -> `report --structure` -------------------


class TestStructureFileFeedsReport:
    @staticmethod
    def _structure_file(tmp_path: Path, bench: Benchmark, eta: Evaluation) -> Path:
        eta_path, bench_path = _dump(tmp_path, bench, eta)
        structure_path = tmp_path / "structure.json"
        result = CliRunner().invoke(cli, [
            "structure", str(eta_path), "--benchmark", str(bench_path),
            "-o", str(structure_path),
        ])
        assert result.exit_code == 0, result.output
        return structure_path

    def _run_report(self, tmp_path: Path, bench: Benchmark, eta: Evaluation) -> str:
        structure_path = self._structure_file(tmp_path, bench, eta)
        claims_path = tmp_path / "claims.json"
        claims_path.write_text(
            _claims(structural_check_run=True, sensitivity_sweep_run=True)
            .model_dump_json(),
            encoding="utf-8",
        )
        # The claims declare a sensitivity sweep too; a declared check
        # counts only when its artifact is supplied.
        sweep_path = tmp_path / "sweep-summary.json"
        sweep_path.write_text(json.dumps(stable_sweep_summary()), encoding="utf-8")
        report_path = tmp_path / "report.md"
        result = CliRunner().invoke(cli, [
            "report",
            "--evaluation", str(tmp_path / "eta.json"),
            "--benchmark", str(tmp_path / "bench.json"),
            "--claims", str(claims_path),
            "--structure", str(structure_path),
            "--sweep", str(sweep_path),
            "-o", str(report_path),
        ])
        assert result.exit_code == 0, result.output
        return report_path.read_text(encoding="utf-8")

    def test_anomalies_reach_evidence_findings_and_verdict(
        self, tmp_path: Path
    ) -> None:
        bench = _bench()
        md = self._run_report(tmp_path, bench, _eta(bench, defeater_verdict="GOOD"))
        assert "1 anomalies flagged across the bundled checks" in md
        assert "### Structural anomalies (1 flagged)" in md
        assert "rsr_role_consistency / defeated" in md
        verdict_section = md.split("## 6. Summary verdict")[1]
        assert "partially defensible" in verdict_section
        assert "1 anomaly" in verdict_section

    def test_anomalies_from_several_checks_all_reach_the_report(
        self, tmp_path: Path
    ) -> None:
        bench = _multi_bench()
        md = self._run_report(tmp_path, bench, _multi_eta(bench))
        assert "3 anomalies flagged across the bundled checks" in md
        assert "### Structural anomalies (3 flagged)" in md
        for line in (
            "base_case_stability / base1",
            "base_case_stability / base2",
            "thin_margin_agreement / thin",
        ):
            assert line in md
        verdict_section = md.split("## 6. Summary verdict")[1]
        assert "3 anomalies" in verdict_section

    def test_clean_file_leaves_the_verdict_alone(self, tmp_path: Path) -> None:
        bench = _bench()
        md = self._run_report(tmp_path, bench, _eta(bench, defeater_verdict="BAD"))
        assert "0 anomalies flagged across the bundled checks" in md
        assert "Structural coherence checks** (R13): NOT SUPPLIED" not in md
        assert "### Structural anomalies" not in md
        verdict_section = md.split("## 6. Summary verdict")[1]
        assert "Mastery claim defensible" in verdict_section

    def test_file_gives_the_report_what_the_live_report_object_holds(
        self, tmp_path: Path
    ) -> None:
        """What ``report`` reads back from the file matches the
        ``StructuralReport`` the checks produced: one finding per anomaly,
        in order, and the same anomaly count in the verdict's audit cap."""
        bench = _multi_bench()
        structure_path = self._structure_file(tmp_path, bench, _multi_eta(bench))
        loaded = json.loads(structure_path.read_text(encoding="utf-8"))
        live = run_all_checks(
            Evaluation.load(tmp_path / "eta.json"),
            Benchmark.load(tmp_path / "bench.json"),
        )

        findings = collect_negative_findings(structure_report=loaded)
        assert len(findings) == live.total_anomalies == 3
        assert {f.source for f in findings} == {"structure"}
        assert [f.summary for f in findings] == [
            f"{check.name} / {a.item_id}: {a.explanation}"
            for check in live.checks
            for a in check.anomalies
        ]

        verdict = compute_verdict(
            _claims(structural_check_run=True, sensitivity_sweep_run=True),
            structure_report=loaded,
        )
        assert verdict.label == "partially_defensible"
        assert any("contains 3 anomalies" in r for r in verdict.rationale)


def test_a_new_file_reached_through_a_symlinked_directory_is_written(tmp_path: Path) -> None:
    """``link/../eta.json`` names a new file beside the directory the link
    points to, not the input beside the link. A lexical reading of the
    path would refuse it."""
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    eta_path, bench_path = _write_inputs(inputs, defeater_verdict="GOOD")
    (tmp_path / "far" / "deep").mkdir(parents=True)
    (inputs / "link").symlink_to(tmp_path / "far" / "deep")
    before = eta_path.read_bytes()
    result = CliRunner().invoke(cli, [
        "structure", str(eta_path), "--benchmark", str(bench_path),
        "-o", str(inputs / "link" / ".." / eta_path.name),
    ])
    assert result.exit_code == 0, result.output
    assert eta_path.read_bytes() == before
    assert (tmp_path / "far" / eta_path.name).is_file()
