"""Tests for the JSON form of the structural report.

``infereval structure -o <path>`` writes the file that ``infereval
report --structure <path>`` reads. Before this option existed no
command wrote that file. These tests cover the serializer, the CLI
option, the hand-off into ``report``, and the report-side rule that the
anomaly count comes from the ``checks`` list and not from the file's
own ``total_anomalies`` key.
"""

from __future__ import annotations

import dataclasses
import json
import logging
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
    render_markdown,
)
from infereval.structure import (
    DEFAULT_THIN_MARGIN_THRESHOLD,
    run_all_checks,
    structural_report_to_dict,
)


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
    return evaluate(bench, provider, config=EndorsementConfig(n_samples=1))


def _claims(**ce_overrides: bool) -> ConstructValidityClaims:
    return ConstructValidityClaims(
        mastery_sense={"sense": "evaluative", "description": "test claim"},
        scope={"scope": "items_in_benchmark", "justification": "test scope"},
        constitution={"position": "evidence_of_mastery", "justification": "test"},
        carving={"acknowledges_carving_indexed": False, "notes": ""},
        competing_explanations=CompetingExplanationChecks(**ce_overrides),
    )


def _write_inputs(tmp_path: Path, *, defeater_verdict: str) -> tuple[Path, Path]:
    bench = _bench()
    bench_path = tmp_path / "bench.json"
    bench.dump(bench_path)
    eta_path = tmp_path / "eta.json"
    _eta(bench, defeater_verdict=defeater_verdict).dump(eta_path)
    return eta_path, bench_path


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
        bench = _bench()
        data = structural_report_to_dict(
            run_all_checks(_eta(bench, defeater_verdict="GOOD"), bench)
        )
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


# ---- CLI: `infereval structure -o` ---------------------------------------


class TestStructureOutputOption:
    def test_writes_json_and_still_prints_text(self, tmp_path: Path) -> None:
        eta_path, bench_path = _write_inputs(tmp_path, defeater_verdict="GOOD")
        out_path = tmp_path / "nested" / "dir" / "structure.json"

        result = CliRunner().invoke(cli, [
            "structure", str(eta_path), "--benchmark", str(bench_path),
            "-o", str(out_path),
        ])
        assert result.exit_code == 0, result.output
        # The text report is unchanged by -o.
        assert "structural coherence report" in result.output
        assert "Structural anomalies: 1 flagged." in result.output
        assert f"OK: wrote {out_path}" in result.output

        text = out_path.read_text(encoding="utf-8")
        assert text.endswith("\n")
        data = json.loads(text)
        assert data["total_anomalies"] == 1
        assert data["benchmark_id"] == "struct-output-test"
        assert len(data["checks"]) == 4

    def test_long_option_name(self, tmp_path: Path) -> None:
        eta_path, bench_path = _write_inputs(tmp_path, defeater_verdict="BAD")
        out_path = tmp_path / "structure.json"
        result = CliRunner().invoke(cli, [
            "structure", str(eta_path), "--benchmark", str(bench_path),
            "--output", str(out_path),
        ])
        assert result.exit_code == 0, result.output
        assert json.loads(out_path.read_text(encoding="utf-8"))["total_anomalies"] == 0

    def test_without_option_writes_nothing(self, tmp_path: Path) -> None:
        eta_path, bench_path = _write_inputs(tmp_path, defeater_verdict="GOOD")
        before = sorted(p.name for p in tmp_path.iterdir())
        result = CliRunner().invoke(cli, [
            "structure", str(eta_path), "--benchmark", str(bench_path),
        ])
        assert result.exit_code == 0, result.output
        assert "OK: wrote" not in result.output
        assert sorted(p.name for p in tmp_path.iterdir()) == before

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
        assert any(m.startswith("structure.cli.wrote") for m in messages)

    def test_help_describes_what_the_checks_read(self) -> None:
        result = CliRunner().invoke(cli, ["structure", "--help"])
        assert result.exit_code == 0
        flat = " ".join(result.output.split())
        assert "--output" in flat
        # Role tags ARE copied into the evaluation file; only rsr_target
        # is absent from it.
        assert "isn't propagated" not in flat
        assert "rsr_target, which the evaluation file does not carry" in flat
        # The default threshold flags 3-to-2 but not 3-1-1.
        assert "3-to-2" in flat and "3-1-1" in flat


# ---- Hand-off: `structure -o` → `report --structure` ----------------------


class TestStructureFileFeedsReport:
    def _run_report(
        self, tmp_path: Path, *, defeater_verdict: str
    ) -> str:
        eta_path, bench_path = _write_inputs(tmp_path, defeater_verdict=defeater_verdict)
        structure_path = tmp_path / "structure.json"
        runner = CliRunner()
        result = runner.invoke(cli, [
            "structure", str(eta_path), "--benchmark", str(bench_path),
            "-o", str(structure_path),
        ])
        assert result.exit_code == 0, result.output

        claims_path = tmp_path / "claims.json"
        claims_path.write_text(
            _claims(structural_check_run=True, sensitivity_sweep_run=True)
            .model_dump_json(),
            encoding="utf-8",
        )
        report_path = tmp_path / "report.md"
        result = runner.invoke(cli, [
            "report",
            "--evaluation", str(eta_path),
            "--benchmark", str(bench_path),
            "--claims", str(claims_path),
            "--structure", str(structure_path),
            "-o", str(report_path),
        ])
        assert result.exit_code == 0, result.output
        return report_path.read_text(encoding="utf-8")

    def test_anomalies_reach_evidence_findings_and_verdict(
        self, tmp_path: Path
    ) -> None:
        md = self._run_report(tmp_path, defeater_verdict="GOOD")
        assert "1 anomalies flagged across the bundled checks" in md
        assert "### Structural anomalies (1 flagged)" in md
        assert "rsr_role_consistency / defeated" in md
        verdict_section = md.split("## 6. Summary verdict")[1]
        assert "partially defensible" in verdict_section
        assert "1 anomaly" in verdict_section

    def test_clean_file_leaves_the_verdict_alone(self, tmp_path: Path) -> None:
        md = self._run_report(tmp_path, defeater_verdict="BAD")
        assert "0 anomalies flagged across the bundled checks" in md
        assert "### Structural anomalies" not in md
        verdict_section = md.split("## 6. Summary verdict")[1]
        assert "Mastery claim defensible" in verdict_section


# ---- Report: the count comes from `checks` --------------------------------


def _one_anomaly_checks() -> list[dict[str, object]]:
    return [
        {
            "name": "rsr_role_consistency",
            "anomalies": [{"item_id": "a9", "explanation": "role mismatch"}],
        },
        {"name": "base_case_stability", "anomalies": []},
    ]


class TestReportCountsFromChecks:
    @staticmethod
    def _render(structure_report: dict[str, object]) -> str:
        bench = _bench()
        return render_markdown(
            evaluation=_eta(bench, defeater_verdict="BAD"),
            benchmark=bench,
            claims=_claims(structural_check_run=True, sensitivity_sweep_run=True),
            structure_report=structure_report,
        )

    def test_missing_key_is_computed(self) -> None:
        """A file made with bare ``dataclasses.asdict`` has no
        ``total_anomalies`` key. The Evidence line used to print 0 for
        it while §4b listed the anomaly."""
        md = self._render({"checks": _one_anomaly_checks()})
        assert "1 anomalies flagged across the bundled checks" in md
        assert "### Structural anomalies (1 flagged)" in md

    def test_wrong_key_is_overridden_and_logged(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING, logger="infereval.report"):
            md = self._render(
                {"total_anomalies": 0, "checks": _one_anomaly_checks()}
            )
        assert "1 anomalies flagged across the bundled checks" in md
        assert "0 anomalies flagged" not in md
        assert any(
            "total_anomalies_mismatch" in r.getMessage() for r in caplog.records
        )

    def test_matching_key_logs_nothing(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING, logger="infereval.report"):
            md = self._render(
                {"total_anomalies": 1, "checks": _one_anomaly_checks()}
            )
        assert "1 anomalies flagged across the bundled checks" in md
        assert not caplog.records

    def test_evidence_findings_and_verdict_agree(self) -> None:
        """One count, three readers: §4, §4b and the audit cap."""
        sr: dict[str, object] = {
            "total_anomalies": 7,  # wrong on purpose
            "checks": _one_anomaly_checks(),
        }
        md = self._render(sr)
        findings = collect_negative_findings(structure_report=sr)
        verdict = compute_verdict(
            _claims(structural_check_run=True, sensitivity_sweep_run=True),
            structure_report=sr,
        )
        assert len(findings) == 1
        assert "1 anomalies flagged across the bundled checks" in md
        assert any("contains 1 anomaly" in r for r in verdict.rationale)

    def test_no_checks_list_is_not_rendered_as_zero(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING, logger="infereval.report"):
            md = self._render({"total_anomalies": 3})
        assert "anomalies flagged across the bundled checks" not in md
        assert "no `checks` list" in md
        assert any("no_checks_list" in r.getMessage() for r in caplog.records)

    @pytest.mark.parametrize(
        "payload",
        [{"total_anomalies": 0}, {"checks": "none"}, ["not", "an", "object"]],
    )
    def test_cli_rejects_a_file_without_a_checks_list(
        self, tmp_path: Path, payload: object
    ) -> None:
        eta_path, bench_path = _write_inputs(tmp_path, defeater_verdict="BAD")
        structure_path = tmp_path / "structure.json"
        structure_path.write_text(json.dumps(payload), encoding="utf-8")
        claims_path = tmp_path / "claims.json"
        claims_path.write_text(_claims().model_dump_json(), encoding="utf-8")

        result = CliRunner().invoke(cli, [
            "report",
            "--evaluation", str(eta_path),
            "--benchmark", str(bench_path),
            "--claims", str(claims_path),
            "--structure", str(structure_path),
        ])
        assert result.exit_code == 2
        assert "no `checks` list" in result.output
        assert "infereval structure" in result.output

    def test_report_help_names_the_writing_command(self) -> None:
        result = CliRunner().invoke(cli, ["report", "--help"])
        assert result.exit_code == 0
        flat = " ".join(result.output.split())
        assert "written by `infereval structure" in flat
        assert "-o <path>`" in flat
