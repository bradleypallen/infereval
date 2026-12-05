"""Tests for ``infereval.modeling`` — Phase 2.2 factor-effects modeling."""

from __future__ import annotations

import pytest

from infereval.benchmark import Benchmark
from infereval.evaluation import EndorsementConfig, ProviderParams, evaluate
from infereval.modeling import ModelingError, fit_factor_model
from infereval.providers.mock import ScriptedProvider


def _factorial_bench_with_noise() -> tuple[Benchmark, list[str]]:
    """Build a 2-factor benchmark with predictable but non-separated outcomes.

    24 items, 2×2 design (role × para), 6 items per cell. The "role"
    factor is the primary driver: supporters agree with the analyst
    ~5/6 of the time, defeaters agree ~1/6 of the time. The "para"
    factor is uncorrelated with the outcome (null effect we should
    detect as non-significant). Each item gets n_samples=2 so we have
    48 observations total.

    Returns the benchmark and the ScriptedProvider response sequence
    that produces the intended noise pattern.
    """
    items = []
    responses: list[str] = []
    n_samples = 2
    cells = [("supporter", "v1"), ("supporter", "v2"), ("defeater", "v1"), ("defeater", "v2")]
    for cell_idx, (role, para) in enumerate(cells):
        for i in range(6):
            item_idx = cell_idx * 6 + i
            items.append({
                "id": f"i{item_idx:02d}",
                "premises": ["p"],
                "conclusions": ["q"],
                "analyst_verdicts": ["good"],
                "factor_levels": {"role": role, "para": para},
            })
            # Noise pattern (independent of para):
            #   supporter cells: 5/6 items get all-GOOD, 1/6 gets all-BAD
            #   defeater cells:  5/6 items get all-BAD,  1/6 gets all-GOOD
            if role == "supporter":
                base = "GOOD" if i < 5 else "BAD"
            else:
                base = "BAD" if i < 5 else "GOOD"
            responses.extend([base] * n_samples)

    bench = Benchmark.model_validate({
        "schema_version": "1.0",
        "id": "modeling-test",
        "bearers": {"p": {"expression": "P"}, "q": {"expression": "Q"}},
        "analysts": [{"id": "a"}],
        "factors": {
            "role": ["supporter", "defeater"],
            "para": ["v1", "v2"],
        },
        "items": items,
    })
    return bench, responses


class TestFactorEffectsFit:
    """End-to-end ``fit_factor_model`` against a predictable factorial design."""

    def test_role_factor_detected_para_null(self) -> None:
        bench, responses = _factorial_bench_with_noise()
        eta = evaluate(
            bench,
            ScriptedProvider(responses=responses),
            config=EndorsementConfig(n_samples=2),
            params=ProviderParams(max_tokens=8),
        )
        fit = fit_factor_model(eta, bench)
        # 24 items × 2 samples = 48 observations.
        assert fit.n_observations == 48
        assert fit.n_items == 24
        # role is the driver → significant Wald.
        assert fit.factor_wald["role"] < 0.05
        # para is null → non-significant.
        assert fit.factor_wald["para"] > 0.05
        # defeater coefficient should be large-negative (lower odds of
        # agreement than the supporter baseline).
        role_effect = next(e for e in fit.effects if e.factor == "role")
        assert role_effect.coef < 0

    def test_returns_modelfit_with_methodology_notes(self) -> None:
        bench, responses = _factorial_bench_with_noise()
        eta = evaluate(
            bench,
            ScriptedProvider(responses=responses),
            config=EndorsementConfig(n_samples=2),
        )
        fit = fit_factor_model(eta, bench)
        # Notes surface the GLMM caveat.
        notes_blob = " ".join(fit.notes).lower()
        assert "cluster" in notes_blob or "glmm" in notes_blob

    def test_pseudo_r2_in_unit_interval(self) -> None:
        bench, responses = _factorial_bench_with_noise()
        eta = evaluate(
            bench,
            ScriptedProvider(responses=responses),
            config=EndorsementConfig(n_samples=2),
        )
        fit = fit_factor_model(eta, bench)
        assert fit.pseudo_r2 is not None
        assert 0.0 <= fit.pseudo_r2 <= 1.0

    def test_per_factor_wald_keys_match_declared_factors(self) -> None:
        bench, responses = _factorial_bench_with_noise()
        eta = evaluate(
            bench,
            ScriptedProvider(responses=responses),
            config=EndorsementConfig(n_samples=2),
        )
        fit = fit_factor_model(eta, bench)
        assert set(fit.factor_wald.keys()) == set(bench.factors.keys())


class TestModelingErrors:
    """``ModelingError`` surfaces specific failure modes with actionable text."""

    def test_no_factors_declared_raises(self) -> None:
        bench = Benchmark.model_validate({
            "schema_version": "1.0",
            "id": "no-factors",
            "bearers": {"p": {"expression": "P"}, "q": {"expression": "Q"}},
            "analysts": [{"id": "a"}],
            "items": [
                {"id": "i1", "premises": ["p"], "conclusions": ["q"],
                 "analyst_verdicts": ["good"]},
            ],
        })
        eta = evaluate(
            bench, ScriptedProvider(responses=["GOOD"]),
            config=EndorsementConfig(n_samples=1),
        )
        with pytest.raises(ModelingError, match="declares no factors"):
            fit_factor_model(eta, bench)

    def test_all_abstain_raises(self) -> None:
        bench, _ = _factorial_bench_with_noise()
        # ScriptedProvider returns gibberish so every sample parses as ABSTAIN.
        responses = ["???"] * 48
        eta = evaluate(
            bench, ScriptedProvider(responses=responses),
            config=EndorsementConfig(n_samples=2),
        )
        with pytest.raises(ModelingError, match="abstain"):
            fit_factor_model(eta, bench)


class TestModelingCLI:
    """Integration of the ``infereval model`` command."""

    def test_cli_prints_factor_wald_table(self, tmp_path) -> None:

        from click.testing import CliRunner

        from infereval.cli.main import cli

        bench, responses = _factorial_bench_with_noise()
        eta = evaluate(
            bench, ScriptedProvider(responses=responses),
            config=EndorsementConfig(n_samples=2),
        )
        bench_path = tmp_path / "bench.json"
        bench.dump(bench_path)
        eta_path = tmp_path / "eta.json"
        eta.dump(eta_path)

        runner = CliRunner()
        result = runner.invoke(
            cli, ["model", str(eta_path), "--benchmark", str(bench_path)]
        )
        assert result.exit_code == 0, result.output
        assert "factor-effects model of agreement" in result.output
        assert "Per-factor joint Wald tests:" in result.output
        assert "role" in result.output and "para" in result.output
        assert "Methodology:" in result.output

    def test_cli_rejects_mismatched_benchmark_id(self, tmp_path) -> None:
        import json

        from click.testing import CliRunner

        from infereval.cli.main import cli

        bench_path = tmp_path / "bench.json"
        bench_path.write_text(
            json.dumps({
                "schema_version": "1.0",
                "id": "bench-A",
                "bearers": {"p": {"expression": "P"}, "q": {"expression": "Q"}},
                "analysts": [{"id": "a"}],
                "factors": {"f": ["a", "b"]},
                "items": [{"id": "i1", "premises": ["p"], "conclusions": ["q"],
                           "analyst_verdicts": ["good"], "factor_levels": {"f": "a"}}],
            }),
            encoding="utf-8",
        )
        eta_path = tmp_path / "eta.json"
        eta_path.write_text(
            json.dumps({
                "id": "test",
                "benchmark_id": "bench-B",  # mismatch
                "model": {"provider": "mock", "model_id": "scripted-mock-v1"},
                "items": [],
            }),
            encoding="utf-8",
        )
        runner = CliRunner()
        result = runner.invoke(
            cli, ["model", str(eta_path), "--benchmark", str(bench_path)]
        )
        assert result.exit_code != 0
        assert "benchmark_id" in result.output


# ---- JSON output: `infereval model -o` → `infereval report --model-fit` ----


class TestModelFitOutput:
    """``infereval model -o <path>`` writes the file that ``infereval
    report --model-fit <path>`` reads. Before this option existed no
    command wrote that file."""

    @staticmethod
    def _fit():
        bench, responses = _factorial_bench_with_noise()
        eta = evaluate(
            bench, ScriptedProvider(responses=responses),
            config=EndorsementConfig(n_samples=2),
        )
        return bench, eta, fit_factor_model(eta, bench)

    def test_dict_carries_factor_wald_and_effects(self) -> None:
        import dataclasses

        from infereval import __version__
        from infereval.modeling import model_fit_to_dict

        _bench, _eta, fit = self._fit()
        data = model_fit_to_dict(fit)

        assert data["framework_version"] == __version__
        assert data["factor_wald"] == fit.factor_wald
        assert set(data["factor_wald"]) == {"role", "para"}  # type: ignore[arg-type]
        assert data["n_observations"] == fit.n_observations
        assert data["notes"] == list(fit.notes)
        # Every dataclass field is written out.
        for field in dataclasses.fields(fit):
            assert field.name in data
        effects = data["effects"]
        assert isinstance(effects, list) and len(effects) == len(fit.effects)
        assert set(effects[0]) == {f.name for f in dataclasses.fields(fit.effects[0])}

    def test_non_finite_numbers_become_null(self) -> None:
        """JSON has no NaN or infinity. A Wald p-value that could not be
        computed is ``nan`` on the dataclass and ``null`` in the file."""
        import dataclasses
        import json

        from infereval.modeling import model_fit_to_dict

        _bench, _eta, fit = self._fit()
        effect = dataclasses.replace(
            fit.effects[0],
            z_value=float("nan"),
            conf_int_low=float("-inf"),
            conf_int_high=float("inf"),
        )
        broken = dataclasses.replace(
            fit,
            factor_wald={"role": float("nan"), "para": 0.5},
            effects=(effect, *fit.effects[1:]),
            pseudo_r2=None,
        )
        data = model_fit_to_dict(broken)
        assert data["factor_wald"] == {"role": None, "para": 0.5}
        assert data["pseudo_r2"] is None
        first = data["effects"][0]  # type: ignore[index]
        assert first["z_value"] is None
        assert first["conf_int_low"] is None and first["conf_int_high"] is None
        # Strict JSON: no NaN / Infinity tokens.
        text = json.dumps(data, allow_nan=False)
        assert json.loads(text) == data

    def test_cli_writes_json_and_still_prints_text(self, tmp_path) -> None:
        import json

        from click.testing import CliRunner

        from infereval.cli.main import cli

        bench, eta, fit = self._fit()
        bench_path = tmp_path / "bench.json"
        bench.dump(bench_path)
        eta_path = tmp_path / "eta.json"
        eta.dump(eta_path)
        out_path = tmp_path / "nested" / "model-fit.json"

        result = CliRunner().invoke(cli, [
            "model", str(eta_path), "--benchmark", str(bench_path),
            "-o", str(out_path),
        ])
        assert result.exit_code == 0, result.output
        assert "Per-factor joint Wald tests:" in result.output
        assert f"OK: wrote {out_path}" in result.output

        text = out_path.read_text(encoding="utf-8")
        assert text.endswith("\n")
        data = json.loads(text)
        assert data["evaluation_id"] == eta.id
        assert data["benchmark_id"] == bench.id
        assert data["reference"] == "consensus"
        assert data["factor_wald"] == pytest.approx(fit.factor_wald)

    def test_cli_without_option_writes_nothing(self, tmp_path) -> None:
        from click.testing import CliRunner

        from infereval.cli.main import cli

        bench, eta, _fit = self._fit()
        bench_path = tmp_path / "bench.json"
        bench.dump(bench_path)
        eta_path = tmp_path / "eta.json"
        eta.dump(eta_path)
        before = sorted(p.name for p in tmp_path.iterdir())
        result = CliRunner().invoke(
            cli, ["model", str(eta_path), "--benchmark", str(bench_path)]
        )
        assert result.exit_code == 0, result.output
        assert "OK: wrote" not in result.output
        assert sorted(p.name for p in tmp_path.iterdir()) == before

    def test_written_file_feeds_report(self, tmp_path) -> None:
        """End to end: the role factor differentiates (significant), the
        para factor does not (a negative finding)."""
        from click.testing import CliRunner

        from infereval.cli.main import cli
        from infereval.report import ConstructValidityClaims

        bench, eta, fit = self._fit()
        assert fit.factor_wald["role"] < 0.05 < fit.factor_wald["para"]
        bench_path = tmp_path / "bench.json"
        bench.dump(bench_path)
        eta_path = tmp_path / "eta.json"
        eta.dump(eta_path)
        fit_path = tmp_path / "model-fit.json"
        claims_path = tmp_path / "claims.json"
        claims_path.write_text(
            ConstructValidityClaims.stub().model_dump_json(), encoding="utf-8"
        )
        report_path = tmp_path / "report.md"

        runner = CliRunner()
        result = runner.invoke(cli, [
            "model", str(eta_path), "--benchmark", str(bench_path),
            "-o", str(fit_path),
        ])
        assert result.exit_code == 0, result.output
        result = runner.invoke(cli, [
            "report",
            "--evaluation", str(eta_path),
            "--benchmark", str(bench_path),
            "--claims", str(claims_path),
            "--model-fit", str(fit_path),
            "-o", str(report_path),
        ])
        assert result.exit_code == 0, result.output
        md = report_path.read_text(encoding="utf-8")
        assert "1/2 factors significant at α=0.05" in md
        assert "Factor-effects model fit** (R7, R12): NOT SUPPLIED" not in md
        negatives = md.split("## 4b. Negative findings")[1].split("\n## ")[0]
        assert "para" in negatives

    def test_help_names_the_output_option(self) -> None:
        from click.testing import CliRunner

        from infereval.cli.main import cli

        runner = CliRunner()
        model_help = " ".join(runner.invoke(cli, ["model", "--help"]).output.split())
        assert "--output" in model_help
        report_help = " ".join(runner.invoke(cli, ["report", "--help"]).output.split())
        assert "written by `infereval model" in report_help
