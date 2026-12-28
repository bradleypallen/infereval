"""``infereval evaluate --dry-run`` prints the prompt of the question form the run would use.

Every test passes ``--question-form`` explicitly: none depends on the default.
The fidelity tests compare the dry run with the requests a recording provider
receives from the same command line without ``--dry-run``.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from infereval.cli.main import cli
from infereval.providers.base import SampleRequest, SampleResult
from infereval.templates import (
    DEFEASIBLE_COHERENCE_FRAME,
    THIN_COHERENCE_FRAME,
    UNDERDET_COHERENCE_FRAME,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
STOP_SIGN_PATH = REPO_ROOT / "examples" / "stop_sign" / "benchmark.json"
BOUND_PROMPT_ID = "bound-prompt-v1"


class _Recorder:
    """A provider that records each request and answers with a fixed token."""

    name = "mock"
    model_id = "recorder-v1"

    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.requests: list[SampleRequest] = []

    def sample(self, req: SampleRequest) -> SampleResult:
        self.requests.append(req)
        return SampleResult(
            text=self.reply,
            provider=self.name,
            model_id=self.model_id,
            request_id=req.request_id,
            wall_time_ms=0.0,
            usage={},
        )


def _dry_run(benchmark: Path, *args: str) -> str:
    result = CliRunner().invoke(cli, ["evaluate", str(benchmark), "--dry-run", *args])
    assert result.exit_code == 0, result.output
    return result.output


def _parse_dry_run(output: str) -> tuple[str, dict[str, str]]:
    """Split dry-run output into the system prompt and ``{item_id: user prompt}``."""
    head, _, rest = output.partition("## System prompt\n")
    assert rest, output
    system, *items = rest.split("\n## Item ")
    prompts: dict[str, str] = {}
    for block in items:
        item_id, _, text = block.partition("\n")
        prompts[item_id] = text.rstrip("\n")
    return system.rstrip("\n"), prompts


def _sent(benchmark: Path, tmp_path: Path, reply: str, *args: str) -> list[SampleRequest]:
    """The requests the same command sends without ``--dry-run``."""
    recorder = _Recorder(reply)
    with patch("infereval.cli.evaluate_cmd.get_provider", return_value=recorder):
        result = CliRunner().invoke(
            cli,
            [
                "evaluate", str(benchmark), "--provider", "openai", "--model", "m",
                "--output", str(tmp_path / "eta.json"), "--n-samples", "1",
                "--run-id", "fidelity", *args,
            ],
        )
    assert result.exit_code == 0, result.output
    return recorder.requests


def _bound_benchmark(tmp_path: Path) -> Path:
    """A benchmark that binds a template, a coherence frame and a verification prompt.

    The bearer expressions end in a full stop, which ``framework-default-v2``
    renders differently from the default template, so a dry run that ignored
    the bound template would print other prompts than the run sends.
    """
    data = {
        "id": "dry-run-bound",
        "bearers": {
            "p": {"expression": "The kettle is on."},
            "q": {"expression": "The lid is off."},
            "c": {"expression": "The water is hot."},
        },
        "analysts": [{"id": "a1"}],
        "items": [
            {"id": "i1", "premises": ["p"], "conclusions": ["c"], "analyst_verdicts": ["good"]},
            {"id": "i2", "premises": ["p", "q"], "conclusions": ["c"],
             "analyst_verdicts": ["bad"]},
        ],
        "template_id": "framework-default-v2",
        "coherence_frame_id": "defeasible-coherence-underdet-v1",
        "verification_prompt": {
            "id": BOUND_PROMPT_ID,
            "system": "You are the benchmark's own support prompt.",
            "template": "P: {premise_context}\nC: {conclusion_context}\nVerdict:",
        },
    }
    path = tmp_path / "bound.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


class TestCoherenceDryRun:
    def test_prints_the_coherence_prompt(self) -> None:
        output = _dry_run(STOP_SIGN_PATH, "--question-form", "coherence")
        system, prompts = _parse_dry_run(output)
        assert system == THIN_COHERENCE_FRAME.system
        assert sorted(prompts) == ["row-0", "row-1", "row-2", "row-3"]
        assert prompts["row-0"] == (
            "Consider a position that commits to the following: a is a stop sign; "
            "and denies: a is red.\n"
            "Is this position coherent? Answer COHERENT, INCOHERENT, or UNCLEAR."
        )
        # Nothing of the support prompt is shown.
        assert "GOOD" not in output
        assert "Verdict:" not in output
        assert "verification_prompt_id" not in output

    def test_header_names_form_template_and_frame(self) -> None:
        lines = _dry_run(STOP_SIGN_PATH, "--question-form", "coherence").splitlines()
        assert lines[:4] == [
            "# Dry run for benchmark 'stop-sign-example-1'",
            "# question_form=coherence",
            "# template_id=framework-default-v1",
            "# coherence_frame_id=thin-v1",
        ]

    def test_explicit_frame_is_rendered(self) -> None:
        output = _dry_run(
            STOP_SIGN_PATH, "--question-form", "coherence",
            "--coherence-frame", DEFEASIBLE_COHERENCE_FRAME.id,
        )
        system, _ = _parse_dry_run(output)
        assert system == DEFEASIBLE_COHERENCE_FRAME.system
        assert f"# coherence_frame_id={DEFEASIBLE_COHERENCE_FRAME.id}" in output

    def test_unknown_frame_fails_as_the_run_does(self) -> None:
        result = CliRunner().invoke(
            cli,
            [
                "evaluate", str(STOP_SIGN_PATH), "--dry-run",
                "--question-form", "coherence", "--coherence-frame", "no-such-frame",
            ],
        )
        assert result.exit_code == 2
        assert "ERROR: unknown coherence_frame_id 'no-such-frame'" in result.output
        assert "## System prompt" not in result.output

    def test_notes_a_bound_verification_prompt_that_is_not_sent(self, tmp_path: Path) -> None:
        output = _dry_run(_bound_benchmark(tmp_path), "--question-form", "coherence")
        assert (
            f"# NOTE: the benchmark binds verification prompt '{BOUND_PROMPT_ID}', "
            "which applies only to --question-form support; it is not sent."
        ) in output
        assert "the benchmark's own support prompt" not in output
        # The stop-sign benchmark binds none, so there is nothing to note.
        assert "NOTE" not in _dry_run(STOP_SIGN_PATH, "--question-form", "coherence")


class TestDryRunMatchesWhatIsSent:
    @pytest.mark.parametrize(
        "extra",
        [
            (),
            ("--coherence-frame", "defeasible-coherence-explicit-v1"),
        ],
        ids=["thin-default", "explicit-frame"],
    )
    def test_coherence_stop_sign(self, tmp_path: Path, extra: tuple[str, ...]) -> None:
        args = ("--question-form", "coherence", *extra)
        system, prompts = _parse_dry_run(_dry_run(STOP_SIGN_PATH, *args))
        requests = _sent(STOP_SIGN_PATH, tmp_path, "INCOHERENT", *args)
        assert len(requests) == 4
        assert {r.system for r in requests} == {system}
        assert [r.prompt for r in requests] == list(prompts.values())

    def test_coherence_benchmark_bound_template_and_frame(self, tmp_path: Path) -> None:
        bench = _bound_benchmark(tmp_path)
        args = ("--question-form", "coherence")
        output = _dry_run(bench, *args)
        assert "# template_id=framework-default-v2" in output
        assert "# coherence_frame_id=defeasible-coherence-underdet-v1" in output
        system, prompts = _parse_dry_run(output)
        assert system == UNDERDET_COHERENCE_FRAME.system
        requests = _sent(bench, tmp_path, "INCOHERENT", *args)
        assert len(requests) == len(prompts) == 2
        assert {r.system for r in requests} == {system}
        assert [r.prompt for r in requests] == list(prompts.values())
        # framework-default-v2 does not double the full stop; the default does.
        assert prompts["i1"].startswith(
            "Consider a position that commits to the following: The kettle is on.; "
            "and denies: The water is hot.\n"
        )

    def test_explicit_frame_overrides_the_benchmark_binding(self, tmp_path: Path) -> None:
        bench = _bound_benchmark(tmp_path)
        args = ("--question-form", "coherence", "--coherence-frame", "thin-v1")
        system, prompts = _parse_dry_run(_dry_run(bench, *args))
        assert system == THIN_COHERENCE_FRAME.system
        requests = _sent(bench, tmp_path, "INCOHERENT", *args)
        assert {r.system for r in requests} == {system}
        assert [r.prompt for r in requests] == list(prompts.values())

    def test_support_is_unchanged(self, tmp_path: Path) -> None:
        """Under ``--question-form support`` the dry run still prints the
        verification prompt, which is what a support run sends."""
        bench = _bound_benchmark(tmp_path)
        args = ("--question-form", "support")
        output = _dry_run(bench, *args)
        assert output.splitlines()[:2] == [
            "# Dry run for benchmark 'dry-run-bound'",
            f"# verification_prompt_id={BOUND_PROMPT_ID}",
        ]
        assert "question_form" not in output
        system, prompts = _parse_dry_run(output)
        assert system == "You are the benchmark's own support prompt."
        requests = _sent(bench, tmp_path, "GOOD", *args)
        assert {r.system for r in requests} == {system}
        assert [r.prompt for r in requests] == list(prompts.values())


def test_coherence_dry_run_uses_the_benchmark_context_builders(tmp_path: Path) -> None:
    path = _bound_benchmark(tmp_path)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["context_builders"] = {
        "premise": {"kind": "template", "joiner": " PLUS "},
        "conclusion": {"kind": "template", "joiner": " OTHERWISE "},
    }
    path.write_text(json.dumps(data), encoding="utf-8")
    args = ("--question-form", "coherence")
    _system, prompts = _parse_dry_run(_dry_run(path, *args))
    requests = _sent(path, tmp_path, "INCOHERENT", *args)
    assert " PLUS " in prompts["i2"]
    assert [r.prompt for r in requests] == list(prompts.values())
