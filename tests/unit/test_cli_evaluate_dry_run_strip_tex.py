"""Tests for --strip-tex/--no-strip-tex on ``infereval evaluate --dry-run``.

The broader evaluate CLI surface is covered in tests/unit/test_cli_evaluate.py
(TestDryRun). Every test names its question form instead of relying on the
default: the assertions read that form's prompt.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from click.testing import CliRunner

from infereval.cli.main import cli
from infereval.providers.base import SampleRequest, SampleResult

REPO_ROOT = Path(__file__).resolve().parents[2]
STOP_SIGN_PATH = REPO_ROOT / "examples" / "stop_sign" / "benchmark.json"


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


def _dry_run(*flags: str) -> str:
    result = CliRunner().invoke(
        cli,
        ["evaluate", str(STOP_SIGN_PATH), "--dry-run", "--question-form", "support", *flags],
    )
    assert result.exit_code == 0, result.output
    return result.output


class TestDryRunStripTex:
    def test_no_strip_tex_keeps_delimiters(self) -> None:
        # The stop-sign bearers are written as "$a$ is a stop sign" etc.
        output = _dry_run("--no-strip-tex")
        assert "Premises: $a$ is a stop sign" in output
        assert "Conclusion: $a$ is red" in output

    def test_strips_by_default(self) -> None:
        for flags in ((), ("--strip-tex",)):
            output = _dry_run(*flags)
            assert "$" not in output
            assert "Premises: a is a stop sign" in output

    def test_no_strip_tex_prints_the_prompts_a_run_sends(self, tmp_path: Path) -> None:
        provider = _CapturingProvider()
        with patch("infereval.cli.evaluate_cmd.get_provider", return_value=provider):
            result = CliRunner().invoke(
                cli,
                [
                    "evaluate", str(STOP_SIGN_PATH),
                    "--provider", "openai",
                    "--model", "gpt-4o-mini",
                    "--output", str(tmp_path / "eta.json"),
                    "--question-form", "support",
                    "--n-samples", "1",
                    "--no-strip-tex",
                ],
            )
        assert result.exit_code == 0, result.output
        assert len(provider.requests) == 4
        output = _dry_run("--no-strip-tex")
        for req in provider.requests:
            assert req.prompt in output


class TestCoherenceDryRunStripTex:
    def _dry_run(self, *flags: str) -> str:
        result = CliRunner().invoke(
            cli,
            [
                "evaluate", str(STOP_SIGN_PATH), "--dry-run",
                "--question-form", "coherence", *flags,
            ],
        )
        assert result.exit_code == 0, result.output
        return str(result.output)

    def test_no_strip_tex_keeps_delimiters(self) -> None:
        output = self._dry_run("--no-strip-tex")
        assert "commits to the following: $a$ is a stop sign; and denies: $a$ is red." in output

    def test_strips_by_default(self) -> None:
        for flags in ((), ("--strip-tex",)):
            output = self._dry_run(*flags)
            assert "$" not in output
            assert "commits to the following: a is a stop sign; and denies: a is red." in output
