"""Tests for --strip-tex/--no-strip-tex threading on ``infereval sweep``.

The broader sweep surface is covered in tests/unit/test_sweep.py; this
module holds the strip-TeX threading tests, through both
:func:`infereval.sweep.run_sweep` and the command. The command's provider
is mocked by patching :func:`infereval.cli.sweep_cmd.get_provider`.

Every test names the ``support`` question form instead of relying on the
default: the assertions read the prompts of the support question.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from infereval.benchmark import Benchmark
from infereval.cli.main import cli
from infereval.evaluation import EndorsementConfig, evaluate
from infereval.providers.base import SampleRequest, SampleResult
from infereval.sweep import run_sweep

REPO_ROOT = Path(__file__).resolve().parents[2]
STOP_SIGN_PATH = REPO_ROOT / "examples" / "stop_sign" / "benchmark.json"

_SUPPORT = EndorsementConfig(question_form="support")


def _bench() -> Benchmark:
    return Benchmark.load(STOP_SIGN_PATH)


class _CapturingProvider:
    """Records every SampleRequest it receives and always answers GOOD."""

    name: str = "capture"
    model_id: str = "capture-v1"

    def __init__(self) -> None:
        self.requests: list[SampleRequest] = []

    def sample(self, req: SampleRequest) -> SampleResult:
        self.requests.append(req)
        return SampleResult(
            text="GOOD",
            provider=self.name,
            model_id=self.model_id,
            request_id=req.request_id,
        )

    def prompts(self) -> list[tuple[str | None, str]]:
        """The (system, user) text of every request, in the order received."""
        return [(r.system, r.prompt) for r in self.requests]


def _run_started_events(log_path: Path) -> list[dict[str, object]]:
    """Return the ``run.started`` events of a per-value JSONL run log."""
    events = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    return [e for e in events if e.get("event") == "run.started"]


# ---- run_sweep ------------------------------------------------------------


class TestRunSweepStripTex:
    def test_default_strips_delimiters(self, tmp_path: Path) -> None:
        # The stop-sign bearers are written as "$a$ is a stop sign" etc.
        provider = _CapturingProvider()
        run_sweep(
            _bench(),
            provider,
            parameter="n_samples",
            values=[1, 2],
            out_dir=tmp_path,
            config=_SUPPORT,
        )
        # 4 items x (1 + 2) samples; every stop-sign item mentions $a$.
        assert len(provider.requests) == 12
        assert all("$a$" not in r.prompt for r in provider.requests)
        assert all("a is a stop sign" in r.prompt for r in provider.requests)
        for v in (1, 2):
            (started,) = _run_started_events(tmp_path / f"sweep-n_samples={v}-run.jsonl")
            assert started["strip_tex"] is True

    def test_default_sends_the_prompts_evaluate_sends(self, tmp_path: Path) -> None:
        # A sweep run without strip_tex sends, value by value, exactly what
        # evaluate() sends when it is left at its own default.
        swept = _CapturingProvider()
        run_sweep(
            _bench(),
            swept,
            parameter="n_samples",
            values=[1, 2],
            out_dir=tmp_path,
            config=_SUPPORT,
        )
        direct = _CapturingProvider()
        for n in (1, 2):
            evaluate(_bench(), direct, config=_SUPPORT.model_copy(update={"n_samples": n}))
        assert swept.prompts() == direct.prompts()

    @pytest.mark.parametrize(
        ("parameter", "values", "n_requests"),
        [
            ("n_samples", [1, 2], 12),  # 4 items x (1 + 2) samples
            ("tie_break", ["abstain", "good"], 16),  # 4 items x 2 samples x 2 values
            ("temperature", [0.0, 1.0], 16),
            # The stop-sign benchmark has one variant; a second is refused.
            ("paraphrase_variant", [0], 8),
        ],
    )
    def test_false_keeps_delimiters_for_every_value(
        self, tmp_path: Path, parameter: str, values: list[object], n_requests: int
    ) -> None:
        provider = _CapturingProvider()
        run_sweep(
            _bench(),
            provider,
            parameter=parameter,
            values=values,
            out_dir=tmp_path,
            config=_SUPPORT.model_copy(update={"n_samples": 2}),
            strip_tex=False,
        )
        # Every stop-sign item mentions $a$, so every prompt keeps it.
        assert len(provider.requests) == n_requests
        assert all("$a$ is a stop sign" in r.prompt for r in provider.requests)
        # Each per-value run log records the setting for later analysis.
        for v in values:
            (started,) = _run_started_events(tmp_path / f"sweep-{parameter}={v}-run.jsonl")
            assert started["strip_tex"] is False


# ---- CLI integration -----------------------------------------------------


def _invoke_sweep(provider: _CapturingProvider, out_dir: Path, *flags: str) -> str:
    """Run ``infereval sweep`` over n_samples 1,2 with ``provider``; return its output."""
    with patch("infereval.cli.sweep_cmd.get_provider", return_value=provider):
        result = CliRunner().invoke(
            cli,
            [
                "sweep", str(STOP_SIGN_PATH),
                "--provider", "openai",
                "--model", "gpt-4o-mini",
                "--question-form", "support",
                "--vary", "n_samples",
                "--values", "1,2",
                "--out-dir", str(out_dir),
                *flags,
            ],
        )
    assert result.exit_code == 0, result.output
    return result.output


class TestSweepCLIStripTex:
    def test_no_strip_tex_reaches_the_prompts(self, tmp_path: Path) -> None:
        """--no-strip-tex is passed through to every per-value evaluation."""
        provider = _CapturingProvider()
        _invoke_sweep(provider, tmp_path, "--no-strip-tex")
        assert len(provider.requests) == 12
        assert all("$a$ is a stop sign" in r.prompt for r in provider.requests)
        for v in (1, 2):
            (started,) = _run_started_events(tmp_path / f"sweep-n_samples={v}-run.jsonl")
            assert started["strip_tex"] is False

    def test_strips_tex_by_default(self, tmp_path: Path) -> None:
        provider = _CapturingProvider()
        _invoke_sweep(provider, tmp_path)
        assert len(provider.requests) == 12
        assert all("$a$" not in r.prompt for r in provider.requests)
        assert all("a is a stop sign" in r.prompt for r in provider.requests)
        for v in (1, 2):
            (started,) = _run_started_events(tmp_path / f"sweep-n_samples={v}-run.jsonl")
            assert started["strip_tex"] is True

    @pytest.mark.parametrize(
        ("flags", "recorded"),
        [
            ((), "strip_tex=True"),
            (("--strip-tex",), "strip_tex=True"),
            (("--no-strip-tex",), "strip_tex=False"),
        ],
    )
    def test_start_log_line_records_the_setting(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
        flags: tuple[str, ...],
        recorded: str,
    ) -> None:
        with caplog.at_level(logging.INFO, logger="infereval.cli.sweep_cmd"):
            _invoke_sweep(_CapturingProvider(), tmp_path, *flags)
        messages = [r.getMessage() for r in caplog.records]
        (start,) = [m for m in messages if m.startswith("sweep.cli.start")]
        assert recorded in start.split()

    def test_option_has_help_text(self) -> None:
        result = CliRunner().invoke(cli, ["sweep", "--help"])
        assert result.exit_code == 0, result.output
        flat = " ".join(result.output.split())
        assert (
            "--strip-tex / --no-strip-tex Strip $...$ TeX-math delimiters from "
            "bearer expressions at prompt time, held fixed across the sweep."
        ) in flat
