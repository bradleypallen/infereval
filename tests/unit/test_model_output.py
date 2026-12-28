"""Tests for the JSON form of the factor-effects model fit.

``infereval model -o <path>`` writes the file that ``infereval report
--model-fit <path>`` reads. Before this option existed no command wrote
that file. These tests cover the serializer, the CLI option (which must
leave the text report as it was and must not write over an input), and
the round trip from ``model -o`` into ``report --model-fit``.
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
from infereval.modeling import ModelFit, fit_factor_model, model_fit_to_dict
from infereval.providers.mock import ScriptedProvider
from infereval.report import ConstructValidityClaims


def _bench_and_eta() -> tuple[Benchmark, Evaluation]:
    """A 2×2 design (role × para), six items per cell, two samples each.

    ``role`` drives agreement with the analyst (supporters agree on five
    items of six, defeaters on one of six); ``para`` does not. The fit
    therefore gives one significant factor and one null factor.
    """
    items: list[dict[str, object]] = []
    responses: list[str] = []
    cells = [
        ("supporter", "v1"), ("supporter", "v2"),
        ("defeater", "v1"), ("defeater", "v2"),
    ]
    for cell_idx, (role, para) in enumerate(cells):
        for i in range(6):
            items.append({
                "id": f"i{cell_idx * 6 + i:02d}",
                "premises": ["p"],
                "conclusions": ["q"],
                "analyst_verdicts": ["good"],
                "factor_levels": {"role": role, "para": para},
            })
            agrees = i < 5 if role == "supporter" else i >= 5
            responses.extend(["GOOD" if agrees else "BAD"] * 2)
    bench = Benchmark.model_validate({
        "schema_version": "1.0",
        "id": "model-output-test",
        "bearers": {"p": {"expression": "P"}, "q": {"expression": "Q"}},
        "analysts": [{"id": "a"}],
        "factors": {"role": ["supporter", "defeater"], "para": ["v1", "v2"]},
        "items": items,
    })
    # The scripted GOOD / BAD replies are answers to the support question.
    eta = evaluate(
        bench,
        ScriptedProvider(responses=responses),
        config=EndorsementConfig(n_samples=2, question_form="support"),
    )
    return bench, eta


@pytest.fixture(scope="module")
def fitted() -> tuple[Benchmark, Evaluation, ModelFit]:
    bench, eta = _bench_and_eta()
    return bench, eta, fit_factor_model(eta, bench)


def _dump(tmp_path: Path, bench: Benchmark, eta: Evaluation) -> tuple[Path, Path]:
    bench_path = tmp_path / "bench.json"
    bench.dump(bench_path)
    eta_path = tmp_path / "eta.json"
    eta.dump(eta_path)
    return eta_path, bench_path


def _strict_loads(text: str) -> dict[str, object]:
    """``json.loads`` that refuses the ``NaN`` / ``Infinity`` tokens."""

    def _refuse(token: str) -> object:
        raise ValueError(f"not strict JSON: {token}")

    data: dict[str, object] = json.loads(text, parse_constant=_refuse)
    return data


# ---- Serializer -----------------------------------------------------------


class TestModelFitToDict:
    def test_carries_factor_wald_and_effects(
        self, fitted: tuple[Benchmark, Evaluation, ModelFit]
    ) -> None:
        _bench, _eta, fit = fitted
        data = model_fit_to_dict(fit)

        assert data["framework_version"] == __version__
        assert data["factor_wald"] == fit.factor_wald
        assert set(fit.factor_wald) == {"role", "para"}
        assert data["n_observations"] == fit.n_observations == 48
        assert data["n_items"] == fit.n_items == 24
        assert data["notes"] == list(fit.notes)
        # Every dataclass field is written out.
        for field in dataclasses.fields(fit):
            assert field.name in data
        effects = data["effects"]
        assert isinstance(effects, list) and len(effects) == len(fit.effects) == 2
        for got, want in zip(effects, fit.effects, strict=True):
            assert got == dataclasses.asdict(want)

    def test_round_trips_through_strict_json(
        self, fitted: tuple[Benchmark, Evaluation, ModelFit]
    ) -> None:
        data = model_fit_to_dict(fitted[2])
        assert _strict_loads(json.dumps(data, allow_nan=False)) == data

    def test_non_finite_numbers_become_null(
        self, fitted: tuple[Benchmark, Evaluation, ModelFit]
    ) -> None:
        """JSON has no NaN or infinity. A Wald p-value that could not be
        computed is ``nan`` on the dataclass and ``null`` in the file."""
        fit = fitted[2]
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
            deviance=float("inf"),
            pseudo_r2=None,
        )
        data = model_fit_to_dict(broken)
        assert data["factor_wald"] == {"role": None, "para": 0.5}
        assert data["deviance"] is None
        assert data["pseudo_r2"] is None
        effects = data["effects"]
        assert isinstance(effects, list)
        first = effects[0]
        assert first["z_value"] is None
        assert first["conf_int_low"] is None and first["conf_int_high"] is None
        assert first["coef"] == fit.effects[0].coef
        assert _strict_loads(json.dumps(data, allow_nan=False)) == data


# ---- CLI: `infereval model -o` --------------------------------------------


class TestModelOutputOption:
    def test_writes_the_serializer_output(
        self, tmp_path: Path, fitted: tuple[Benchmark, Evaluation, ModelFit]
    ) -> None:
        bench, eta, _fit = fitted
        eta_path, bench_path = _dump(tmp_path, bench, eta)
        out_path = tmp_path / "nested" / "dir" / "model-fit.json"

        result = CliRunner().invoke(cli, [
            "model", str(eta_path), "--benchmark", str(bench_path),
            "-o", str(out_path),
        ])
        assert result.exit_code == 0, result.output

        text = out_path.read_text(encoding="utf-8")
        assert text.endswith("\n")
        data = _strict_loads(text)
        refit = fit_factor_model(Evaluation.load(eta_path), Benchmark.load(bench_path))
        assert data == {
            "evaluation_id": eta.id,
            "benchmark_id": "model-output-test",
            "reference": "consensus",
            **model_fit_to_dict(refit),
        }
        wald = data["factor_wald"]
        assert isinstance(wald, dict) and set(wald) == {"role", "para"}

    def test_text_report_is_the_same_with_and_without_the_option(
        self, tmp_path: Path, fitted: tuple[Benchmark, Evaluation, ModelFit]
    ) -> None:
        bench, eta, _fit = fitted
        eta_path, bench_path = _dump(tmp_path, bench, eta)
        base_args = ["model", str(eta_path), "--benchmark", str(bench_path)]
        without = CliRunner().invoke(cli, base_args)
        with_option = CliRunner().invoke(
            cli, [*base_args, "-o", str(tmp_path / "model-fit.json")]
        )
        assert without.exit_code == with_option.exit_code == 0
        assert "Per-factor joint Wald tests:" in without.output
        # `output` holds stdout and stderr together, so nothing is added
        # to either stream.
        assert with_option.output == without.output

    def test_long_option_name_and_reference(
        self, tmp_path: Path, fitted: tuple[Benchmark, Evaluation, ModelFit]
    ) -> None:
        bench, eta, _fit = fitted
        eta_path, bench_path = _dump(tmp_path, bench, eta)
        out_path = tmp_path / "model-fit.json"
        result = CliRunner().invoke(cli, [
            "model", str(eta_path), "--benchmark", str(bench_path),
            "--reference", "analyst:a", "--output", str(out_path),
        ])
        assert result.exit_code == 0, result.output
        data = _strict_loads(out_path.read_text(encoding="utf-8"))
        assert data["reference"] == "analyst:a"
        notes = data["notes"]
        assert isinstance(notes, list)
        assert "Reference for 'agreement': 'analyst:a'." in notes

    def test_without_option_writes_nothing(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        fitted: tuple[Benchmark, Evaluation, ModelFit],
    ) -> None:
        bench, eta, _fit = fitted
        eta_path, bench_path = _dump(tmp_path, bench, eta)
        # Run from inside the directory, so a file written to the current
        # directory by default would be seen too.
        monkeypatch.chdir(tmp_path)
        before = sorted(p.name for p in tmp_path.iterdir())
        result = CliRunner().invoke(cli, [
            "model", str(eta_path), "--benchmark", str(bench_path),
        ])
        assert result.exit_code == 0, result.output
        assert sorted(p.name for p in tmp_path.iterdir()) == before

    def test_replaces_an_existing_file(
        self, tmp_path: Path, fitted: tuple[Benchmark, Evaluation, ModelFit]
    ) -> None:
        bench, eta, _fit = fitted
        eta_path, bench_path = _dump(tmp_path, bench, eta)
        out_path = tmp_path / "model-fit.json"
        out_path.write_text('{"stale": true}\n', encoding="utf-8")
        result = CliRunner().invoke(cli, [
            "model", str(eta_path), "--benchmark", str(bench_path),
            "-o", str(out_path),
        ])
        assert result.exit_code == 0, result.output
        data = _strict_loads(out_path.read_text(encoding="utf-8"))
        assert "stale" not in data
        assert "factor_wald" in data

    def test_a_p_value_that_could_not_be_computed_is_written_as_null(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        fitted: tuple[Benchmark, Evaluation, ModelFit],
    ) -> None:
        import infereval.cli.model_cmd as model_cmd

        bench, eta, fit = fitted
        eta_path, bench_path = _dump(tmp_path, bench, eta)
        broken = dataclasses.replace(
            fit, factor_wald={"role": float("nan"), "para": 0.5}
        )
        monkeypatch.setattr(model_cmd, "fit_factor_model", lambda *a, **k: broken)
        out_path = tmp_path / "model-fit.json"
        result = CliRunner().invoke(cli, [
            "model", str(eta_path), "--benchmark", str(bench_path),
            "-o", str(out_path),
        ])
        assert result.exit_code == 0, result.output
        assert "n/a" in result.output
        data = _strict_loads(out_path.read_text(encoding="utf-8"))
        assert data["factor_wald"] == {"role": None, "para": 0.5}

    def test_a_failed_fit_writes_nothing(self, tmp_path: Path) -> None:
        bench, _eta = _bench_and_eta()
        all_abstain = evaluate(
            bench,
            ScriptedProvider(responses=["???"] * 48),
            config=EndorsementConfig(n_samples=2, question_form="support"),
        )
        eta_path, bench_path = _dump(tmp_path, bench, all_abstain)
        out_path = tmp_path / "model-fit.json"
        result = CliRunner().invoke(cli, [
            "model", str(eta_path), "--benchmark", str(bench_path),
            "-o", str(out_path),
        ])
        assert result.exit_code == 2
        assert "ERROR" in result.output
        assert not out_path.exists()

    @pytest.mark.parametrize("which", ["evaluation", "benchmark"])
    def test_refuses_to_overwrite_an_input(
        self,
        tmp_path: Path,
        which: str,
        fitted: tuple[Benchmark, Evaluation, ModelFit],
    ) -> None:
        bench, eta, _fit = fitted
        eta_path, bench_path = _dump(tmp_path, bench, eta)
        target = eta_path if which == "evaluation" else bench_path
        before = target.read_bytes()
        result = CliRunner().invoke(cli, [
            "model", str(eta_path), "--benchmark", str(bench_path),
            "-o", str(target),
        ])
        assert result.exit_code == 2
        assert f"is the {which} input" in result.output
        assert "factor-effects model of agreement" not in result.output
        assert target.read_bytes() == before

    @pytest.mark.parametrize("which", ["evaluation", "benchmark"])
    @pytest.mark.parametrize("link_kind", ["hard_link", "symlink"])
    def test_refuses_to_overwrite_an_input_through_a_link(
        self,
        tmp_path: Path,
        which: str,
        link_kind: str,
        fitted: tuple[Benchmark, Evaluation, ModelFit],
    ) -> None:
        bench, eta, _fit = fitted
        eta_path, bench_path = _dump(tmp_path, bench, eta)
        target = eta_path if which == "evaluation" else bench_path
        link = tmp_path / "another-name.json"
        if link_kind == "hard_link":
            os.link(target, link)
        else:
            link.symlink_to(target)
        before = target.read_bytes()
        result = CliRunner().invoke(cli, [
            "model", str(eta_path), "--benchmark", str(bench_path),
            "-o", str(link),
        ])
        assert result.exit_code == 2
        assert f"is the {which} input" in result.output
        assert target.read_bytes() == before

    @pytest.mark.parametrize("which", ["evaluation", "benchmark"])
    @pytest.mark.parametrize("name_kind", ["same_name", "hard_link", "symlink"])
    def test_missing_directory_before_dotdot_does_not_reach_an_input(
        self,
        tmp_path: Path,
        which: str,
        name_kind: str,
        fitted: tuple[Benchmark, Evaluation, ModelFit],
    ) -> None:
        """`missing/../<input>` cannot be stat'ed until the command has
        created `missing`, and then it is the input."""
        bench, eta, _fit = fitted
        eta_path, bench_path = _dump(tmp_path, bench, eta)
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
            "model", str(eta_path), "--benchmark", str(bench_path),
            "-o", str(tmp_path / "missing" / ".." / name),
        ])
        assert result.exit_code == 2
        assert f"is the {which} input" in result.output
        assert target.read_bytes() == before
        assert not (tmp_path / "missing").exists()

    @pytest.mark.parametrize("which", ["evaluation", "benchmark"])
    def test_refuses_a_differently_cased_spelling_of_an_input(
        self,
        tmp_path: Path,
        which: str,
        fitted: tuple[Benchmark, Evaluation, ModelFit],
    ) -> None:
        bench, eta, _fit = fitted
        eta_path, bench_path = _dump(tmp_path, bench, eta)
        target = eta_path if which == "evaluation" else bench_path
        variant = target.with_name(target.name.upper())
        if variant.name == target.name or not variant.exists():
            pytest.skip("the filesystem is case-sensitive: a different file")
        before = target.read_bytes()
        result = CliRunner().invoke(cli, [
            "model", str(eta_path), "--benchmark", str(bench_path),
            "-o", str(variant),
        ])
        assert result.exit_code == 2
        assert f"is the {which} input" in result.output
        assert target.read_bytes() == before

    @pytest.mark.parametrize("which", ["evaluation", "benchmark"])
    def test_asks_again_once_the_output_directory_exists(
        self,
        tmp_path: Path,
        which: str,
        monkeypatch: pytest.MonkeyPatch,
        fitted: tuple[Benchmark, Evaluation, ModelFit],
    ) -> None:
        """When the real path of the output cannot be examined, the first
        check sees nothing. The command asks again after creating the
        output directory, with the spelling the write will use."""
        import infereval.cli.model_cmd as model_cmd

        bench, eta, _fit = fitted
        eta_path, bench_path = _dump(tmp_path, bench, eta)
        target = eta_path if which == "evaluation" else bench_path
        os.link(target, tmp_path / "another-name.json")
        monkeypatch.setattr(
            model_cmd,
            "_real",
            lambda path: Path("/nonexistent-for-this-test") / Path(path).name,
        )
        before = target.read_bytes()
        result = CliRunner().invoke(cli, [
            "model", str(eta_path), "--benchmark", str(bench_path),
            "-o", str(tmp_path / "missing" / ".." / "another-name.json"),
        ])
        assert result.exit_code == 2
        assert f"is the {which} input" in result.output
        assert "factor-effects model of agreement" not in result.output
        assert target.read_bytes() == before

    def test_a_removed_working_directory_is_an_error_not_a_traceback(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        fitted: tuple[Benchmark, Evaluation, ModelFit],
    ) -> None:
        bench, eta, _fit = fitted
        eta_path, bench_path = _dump(tmp_path, bench, eta)
        gone = tmp_path / "gone"
        gone.mkdir()
        monkeypatch.chdir(gone)
        gone.rmdir()
        result = CliRunner().invoke(cli, [
            "model", str(eta_path), "--benchmark", str(bench_path),
            "-o", "model-fit.json",
        ])
        assert result.exit_code == 2
        assert "could not write model fit" in result.output

    def test_a_path_that_cannot_be_examined_is_an_error_not_a_traceback(
        self, tmp_path: Path, fitted: tuple[Benchmark, Evaluation, ModelFit]
    ) -> None:
        bench, eta, _fit = fitted
        eta_path, bench_path = _dump(tmp_path, bench, eta)
        result = CliRunner().invoke(cli, [
            "model", str(eta_path), "--benchmark", str(bench_path),
            "-o", str(tmp_path / ("x" * 300 + ".json")),
        ])
        assert result.exit_code == 2
        assert "could not write model fit" in result.output

    def test_a_symlink_loop_is_an_error_not_a_traceback(
        self, tmp_path: Path, fitted: tuple[Benchmark, Evaluation, ModelFit]
    ) -> None:
        bench, eta, _fit = fitted
        eta_path, bench_path = _dump(tmp_path, bench, eta)
        loop_a, loop_b = tmp_path / "loop-a", tmp_path / "loop-b"
        loop_a.symlink_to(loop_b)
        loop_b.symlink_to(loop_a)
        result = CliRunner().invoke(cli, [
            "model", str(eta_path), "--benchmark", str(bench_path),
            "-o", str(loop_a),
        ])
        assert result.exit_code == 2
        assert "could not write model fit" in result.output

    def test_unwritable_path_is_an_error_not_a_traceback(
        self, tmp_path: Path, fitted: tuple[Benchmark, Evaluation, ModelFit]
    ) -> None:
        bench, eta, _fit = fitted
        eta_path, bench_path = _dump(tmp_path, bench, eta)
        blocker = tmp_path / "blocker"
        blocker.write_text("a file where a directory is needed", encoding="utf-8")
        result = CliRunner().invoke(cli, [
            "model", str(eta_path), "--benchmark", str(bench_path),
            "-o", str(blocker / "model-fit.json"),
        ])
        assert result.exit_code == 2
        assert "ERROR: could not write model fit" in result.output
        # No text report follows a failed write.
        assert "factor-effects model of agreement" not in result.output

    def test_logs_the_fit_and_the_write(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
        fitted: tuple[Benchmark, Evaluation, ModelFit],
    ) -> None:
        bench, eta, _fit = fitted
        eta_path, bench_path = _dump(tmp_path, bench, eta)
        out_path = tmp_path / "model-fit.json"
        with caplog.at_level(logging.INFO, logger="infereval.cli.model_cmd"):
            result = CliRunner().invoke(cli, [
                "model", str(eta_path), "--benchmark", str(bench_path),
                "-o", str(out_path),
            ])
        assert result.exit_code == 0, result.output
        messages = [r.getMessage() for r in caplog.records]
        (start,) = [m for m in messages if m.startswith("model.cli.start")]
        assert "reference=consensus" in start and str(out_path) in start
        (fit_line,) = [m for m in messages if m.startswith("model.cli.fit")]
        assert f"evaluation_id={eta.id}" in fit_line
        assert "n_obs=48" in fit_line and "'role'" in fit_line
        (wrote,) = [m for m in messages if m.startswith("model.cli.wrote")]
        assert str(out_path.resolve()) in wrote
        assert f"bytes={len(out_path.read_bytes())}" in wrote
        assert "sha256=" in wrote

    def test_help_lists_the_option(self) -> None:
        result = CliRunner().invoke(cli, ["model", "--help"])
        assert result.exit_code == 0
        flat = " ".join(result.output.split())
        assert "-o, --output" in flat
        assert "infereval report --model-fit" in flat

    def test_report_help_names_the_writing_command(self) -> None:
        result = CliRunner().invoke(cli, ["report", "--help"])
        assert result.exit_code == 0
        flat = " ".join(result.output.split())
        assert "written by `infereval model <eta.json>" in flat


# ---- Round trip: `model -o` -> `report --model-fit` -----------------------


class TestModelFitFileFeedsReport:
    @staticmethod
    def _report(tmp_path: Path, eta_path: Path, bench_path: Path, fit_path: Path) -> str:
        claims_path = tmp_path / "claims.json"
        claims_path.write_text(
            ConstructValidityClaims.stub().model_dump_json(), encoding="utf-8"
        )
        report_path = tmp_path / "report.md"
        result = CliRunner().invoke(cli, [
            "report",
            "--evaluation", str(eta_path),
            "--benchmark", str(bench_path),
            "--claims", str(claims_path),
            "--model-fit", str(fit_path),
            "-o", str(report_path),
        ])
        assert result.exit_code == 0, result.output
        return report_path.read_text(encoding="utf-8")

    def test_written_file_feeds_report(
        self, tmp_path: Path, fitted: tuple[Benchmark, Evaluation, ModelFit]
    ) -> None:
        """The role factor differentiates (significant); the para factor
        does not (a negative finding)."""
        bench, eta, fit = fitted
        assert fit.factor_wald["role"] < 0.05 < fit.factor_wald["para"]
        eta_path, bench_path = _dump(tmp_path, bench, eta)
        fit_path = tmp_path / "model-fit.json"
        result = CliRunner().invoke(cli, [
            "model", str(eta_path), "--benchmark", str(bench_path),
            "-o", str(fit_path),
        ])
        assert result.exit_code == 0, result.output

        md = self._report(tmp_path, eta_path, bench_path, fit_path)
        assert "1/2 factors significant at α=0.05" in md
        assert "Factor-effects model fit** (R7, R12): NOT SUPPLIED" not in md
        negatives = md.split("## 4b. Negative findings")[1].split("\n## ")[0]
        assert f"`para`: Wald p = {fit.factor_wald['para']:.3f}" in negatives
        assert "`role`" not in negatives

    def test_a_null_p_value_is_neither_significant_nor_a_finding(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        fitted: tuple[Benchmark, Evaluation, ModelFit],
    ) -> None:
        import infereval.cli.model_cmd as model_cmd

        bench, eta, fit = fitted
        eta_path, bench_path = _dump(tmp_path, bench, eta)
        broken = dataclasses.replace(
            fit, factor_wald={"role": float("nan"), "para": 0.5}
        )
        monkeypatch.setattr(model_cmd, "fit_factor_model", lambda *a, **k: broken)
        fit_path = tmp_path / "model-fit.json"
        result = CliRunner().invoke(cli, [
            "model", str(eta_path), "--benchmark", str(bench_path),
            "-o", str(fit_path),
        ])
        assert result.exit_code == 0, result.output

        md = self._report(tmp_path, eta_path, bench_path, fit_path)
        assert "0/2 factors significant at α=0.05" in md
        negatives = md.split("## 4b. Negative findings")[1].split("\n## ")[0]
        assert "`para`: Wald p = 0.500" in negatives
        assert "`role`" not in negatives


@pytest.mark.parametrize(
    "field", ["coef", "std_err", "z_value", "p_value", "conf_int_low", "conf_int_high"]
)
def test_every_number_of_an_effect_that_is_not_finite_becomes_null(field: str) -> None:
    bench, eta = _bench_and_eta()
    fit = fit_factor_model(eta, bench)
    effect = dataclasses.replace(fit.effects[0], **{field: float("nan")})
    data = model_fit_to_dict(dataclasses.replace(fit, effects=(effect, *fit.effects[1:])))
    effects = data["effects"]
    assert isinstance(effects, list)
    assert effects[0][field] is None
    json.dumps(data, allow_nan=False)


@pytest.mark.parametrize("field", ["deviance", "null_deviance", "pseudo_r2"])
def test_every_top_level_number_that_is_not_finite_becomes_null(field: str) -> None:
    bench, eta = _bench_and_eta()
    fit = fit_factor_model(eta, bench)
    data = model_fit_to_dict(dataclasses.replace(fit, **{field: float("inf")}))
    assert data[field] is None
    json.dumps(data, allow_nan=False)


def test_no_factor_with_two_levels_is_an_error_and_writes_nothing(tmp_path: Path) -> None:
    """Before, the fit file was written and the text report then ended in
    a traceback; `report --model-fit` read the file as "0/0 factors"."""
    bench = Benchmark.model_validate({
        "schema_version": "1.0",
        "id": "one-level",
        "bearers": {"p": {"expression": "P"}, "q": {"expression": "Q"}},
        "analysts": [{"id": "a"}],
        "factors": {"only": ["x"]},
        "items": [
            {
                "id": f"i{n}", "premises": ["p"], "conclusions": ["q"],
                "analyst_verdicts": ["good"], "factor_levels": {"only": "x"},
            }
            for n in range(4)
        ],
    })
    eta = evaluate(
        bench,
        ScriptedProvider(responses=["GOOD", "BAD", "GOOD", "BAD"]),
        config=EndorsementConfig(n_samples=1, question_form="support"),
    )
    eta_path, bench_path = _dump(tmp_path, bench, eta)
    out = tmp_path / "fit.json"
    result = CliRunner().invoke(
        cli, ["model", str(eta_path), "--benchmark", str(bench_path), "-o", str(out)]
    )
    assert result.exit_code == 2
    assert "ERROR: no declared factor has two or more levels" in result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert not out.exists()


def test_a_new_file_reached_through_a_symlinked_directory_is_written(tmp_path: Path) -> None:
    """``link/../eta.json`` names a new file beside the directory the link
    points to, not the input beside the link. A lexical reading of the
    path would refuse it."""
    bench, eta = _bench_and_eta()
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    eta_path, bench_path = _dump(inputs, bench, eta)
    (tmp_path / "far" / "deep").mkdir(parents=True)
    (inputs / "link").symlink_to(tmp_path / "far" / "deep")
    before = eta_path.read_bytes()
    result = CliRunner().invoke(cli, [
        "model", str(eta_path), "--benchmark", str(bench_path),
        "-o", str(inputs / "link" / ".." / "eta.json"),
    ])
    assert result.exit_code == 0, result.output
    assert eta_path.read_bytes() == before
    assert (tmp_path / "far" / "eta.json").is_file()
