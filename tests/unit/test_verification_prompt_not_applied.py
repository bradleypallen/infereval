"""A verification prompt is the support form's prompt; a coherence run says it was not applied.

Before this, a coherence run of a benchmark that binds a verification prompt
sent the coherence prompt, logged nothing, and still wrote the bound prompt's
id into the evaluation. Every test passes the question form explicitly.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from infereval.benchmark import Benchmark
from infereval.cli.main import cli
from infereval.evaluation import EndorsementConfig, Evaluation, evaluate
from infereval.prompts import VerificationPrompt
from infereval.providers.base import SampleRequest, SampleResult
from infereval.retest import RetestConfigMismatchError, compute_retest
from infereval.templates import THIN_COHERENCE_FRAME

EVENT = "verification_prompt.not_applied"
BOUND_ID = "bound-prompt-v1"
BOUND_SYSTEM = "You are the benchmark's own support prompt."


class _Recorder:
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


def _bench_dict(*, bound: bool) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": "prompt-binding",
        "bearers": {b: {"expression": b} for b in ("p", "q", "c")},
        "analysts": [{"id": "a1"}],
        "items": [
            {"id": "i1", "premises": ["p"], "conclusions": ["c"], "analyst_verdicts": ["good"]},
            {"id": "i2", "premises": ["p", "q"], "conclusions": ["c"],
             "analyst_verdicts": ["bad"]},
        ],
    }
    if bound:
        data["verification_prompt"] = {
            "id": BOUND_ID,
            "system": BOUND_SYSTEM,
            "template": "P: {premise_context}\nC: {conclusion_context}\nVerdict:",
        }
    return data


def _bench(*, bound: bool = True) -> Benchmark:
    return Benchmark.model_validate(_bench_dict(bound=bound))


def _events(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _warnings(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    """The WARNING records about an unapplied prompt. (Tests capture at INFO:
    raising the evaluation logger to WARNING would also keep its INFO events,
    ``run.started`` among them, out of the run log.)"""
    return [
        r for r in caplog.records
        if r.levelno == logging.WARNING and r.getMessage().startswith(EVENT)
    ]


class TestCoherenceRunOfABoundBenchmark:
    def test_one_warning_names_the_prompt(self, caplog: pytest.LogCaptureFixture) -> None:
        with caplog.at_level(logging.INFO, logger="infereval.evaluation"):
            evaluate(
                _bench(),
                _Recorder("INCOHERENT"),
                config=EndorsementConfig(n_samples=3, question_form="coherence"),
            )
        warnings = _warnings(caplog)
        assert len(warnings) == 1  # once per run, not per item or per sample
        message = warnings[0].getMessage()
        assert "benchmark=prompt-binding" in message
        assert f"verification_prompt={BOUND_ID}" in message
        assert "binding=benchmark" in message
        assert "was not sent" in message
        assert "template framework-default-v1 and coherence frame thin-v1" in message

    def test_run_log_records_one_event(self, tmp_path: Path) -> None:
        log = tmp_path / "run.jsonl"
        evaluate(
            _bench(),
            _Recorder("INCOHERENT"),
            config=EndorsementConfig(n_samples=2, question_form="coherence"),
            log_path=log,
            run_id="bound-coherence",
        )
        events = _events(log)
        named = [e for e in events if e["event"] == EVENT]
        assert len(named) == 1
        event = named[0]
        assert event["unapplied_verification_prompt_id"] == BOUND_ID
        assert event["binding"] == "benchmark"
        assert event["question_form"] == "coherence"
        assert event["template_id"] == "framework-default-v1"
        assert event["coherence_frame_id"] == "thin-v1"
        assert event["recorded_verification_prompt_id"] == "default-v1"
        assert event["run_id"] == "bound-coherence"
        # The warning is in the run log too, once.
        assert [e["level"] for e in events if e["event"].startswith(EVENT)] == [
            "INFO", "WARNING",
        ]
        # It follows run.started and precedes the first item.
        order = [e["event"] for e in events]
        assert order.index("run.started") < order.index(EVENT) < order.index("item.started")

    def test_evaluation_does_not_record_the_bound_prompt(self, tmp_path: Path) -> None:
        log = tmp_path / "run.jsonl"
        eta = evaluate(
            _bench(),
            _Recorder("INCOHERENT"),
            config=EndorsementConfig(n_samples=1, question_form="coherence"),
            log_path=log,
        )
        assert eta.endorsement_config.question_form == "coherence"
        assert eta.endorsement_config.verification_prompt_id == "default-v1"
        assert BOUND_ID not in eta.dumps()
        started = next(e for e in _events(log) if e["event"] == "run.started")
        assert started["verification_prompt_id"] == "default-v1"
        assert started["endorsement_config"]["verification_prompt_id"] == "default-v1"

    def test_a_caller_set_prompt_id_is_not_carried_into_the_evaluation(self) -> None:
        """As on a support run, the input config's value is not what is
        recorded: a config copied from an earlier evaluation of this
        benchmark does not bring the bound prompt's id back."""
        eta = evaluate(
            _bench(),
            _Recorder("INCOHERENT"),
            config=EndorsementConfig(
                n_samples=1, question_form="coherence", verification_prompt_id=BOUND_ID
            ),
        )
        assert eta.endorsement_config.verification_prompt_id == "default-v1"

    def test_the_coherence_prompt_is_what_is_sent(self) -> None:
        recorder = _Recorder("INCOHERENT")
        evaluate(
            _bench(),
            recorder,
            config=EndorsementConfig(n_samples=1, question_form="coherence"),
        )
        assert {r.system for r in recorder.requests} == {THIN_COHERENCE_FRAME.system}
        assert all(r.prompt.startswith("Consider a position") for r in recorder.requests)

    def test_explicit_prompt_argument_is_reported_too(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        vp = VerificationPrompt(
            id="argument-prompt-v1",
            system="sys",
            user_template="{premise_context} {conclusion_context}",
        )
        log = tmp_path / "run.jsonl"
        with caplog.at_level(logging.INFO, logger="infereval.evaluation"):
            eta = evaluate(
                _bench(bound=False),
                _Recorder("INCOHERENT"),
                config=EndorsementConfig(n_samples=1, question_form="coherence"),
                verification_prompt=vp,
                log_path=log,
            )
        assert len(_warnings(caplog)) == 1
        assert "verification_prompt=argument-prompt-v1" in _warnings(caplog)[0].getMessage()
        event = next(e for e in _events(log) if e["event"] == EVENT)
        assert event["unapplied_verification_prompt_id"] == "argument-prompt-v1"
        assert event["binding"] == "argument"
        assert eta.endorsement_config.verification_prompt_id == "default-v1"


class TestNothingToReport:
    def test_coherence_run_without_a_binding(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        log = tmp_path / "run.jsonl"
        with caplog.at_level(logging.INFO, logger="infereval.evaluation"):
            eta = evaluate(
                _bench(bound=False),
                _Recorder("INCOHERENT"),
                config=EndorsementConfig(n_samples=1, question_form="coherence"),
                log_path=log,
            )
        assert _warnings(caplog) == []
        assert not any(e["event"].startswith(EVENT) for e in _events(log))
        assert eta.endorsement_config.verification_prompt_id == "default-v1"

    def test_support_run_applies_and_records_the_bound_prompt(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        log = tmp_path / "run.jsonl"
        recorder = _Recorder("GOOD")
        with caplog.at_level(logging.INFO, logger="infereval.evaluation"):
            eta = evaluate(
                _bench(),
                recorder,
                config=EndorsementConfig(n_samples=1, question_form="support"),
                log_path=log,
            )
        assert _warnings(caplog) == []
        events = _events(log)
        assert not any(e["event"].startswith(EVENT) for e in events)
        assert {r.system for r in recorder.requests} == {BOUND_SYSTEM}
        assert eta.endorsement_config.verification_prompt_id == BOUND_ID
        started = next(e for e in events if e["event"] == "run.started")
        assert started["verification_prompt_id"] == BOUND_ID
        assert started["endorsement_config"]["verification_prompt_id"] == BOUND_ID


class TestEvaluateCommand:
    def _run(self, tmp_path: Path, form: str, *extra: str) -> Any:
        bench_path = tmp_path / "bench.json"
        bench_path.write_text(json.dumps(_bench_dict(bound=True)), encoding="utf-8")
        reply = "INCOHERENT" if form == "coherence" else "GOOD"
        with patch("infereval.cli.evaluate_cmd.get_provider", return_value=_Recorder(reply)):
            return CliRunner().invoke(
                cli,
                [
                    "evaluate", str(bench_path), "--provider", "openai", "--model", "m",
                    "--output", str(tmp_path / f"eta-{form}.json"), "--n-samples", "1",
                    "--question-form", form, *extra,
                ],
            )

    def test_with_a_run_log_the_terminal_is_told_once(self, tmp_path: Path) -> None:
        result = self._run(tmp_path, "coherence", "--log", str(tmp_path / "run.jsonl"))
        assert result.exit_code == 0, result.output
        lines = [line for line in result.output.splitlines() if line.startswith("WARNING:")]
        assert len(lines) == 1
        assert f"verification prompt '{BOUND_ID}'" in lines[0]
        assert "not sent" in lines[0]
        eta = Evaluation.load(tmp_path / "eta-coherence.json")
        assert eta.endorsement_config.verification_prompt_id == "default-v1"
        events = _events(tmp_path / "run.jsonl")
        assert sum(e["event"] == EVENT for e in events) == 1

    def test_without_a_run_log_the_command_adds_no_second_notice(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Without --log the logged warning is the notice (it prints to stderr
        when no log handler is attached); the command does not repeat it."""
        with caplog.at_level(logging.INFO, logger="infereval.evaluation"):
            result = self._run(tmp_path, "coherence")
        assert result.exit_code == 0, result.output
        assert "WARNING:" not in result.output
        assert len(_warnings(caplog)) == 1

    def test_support_prints_no_notice(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.INFO, logger="infereval.evaluation"):
            result = self._run(tmp_path, "support", "--log", str(tmp_path / "run.jsonl"))
        assert result.exit_code == 0, result.output
        assert "WARNING:" not in result.output
        assert _warnings(caplog) == []
        eta = Evaluation.load(tmp_path / "eta-support.json")
        assert eta.endorsement_config.verification_prompt_id == BOUND_ID


class TestRetestAutoCommand:
    """``retest --auto`` writes a run log for every capture (kept only with
    ``--save-etas``), so the logged warning never reaches the terminal."""

    def _bench_path(self, tmp_path: Path) -> Path:
        path = tmp_path / "bench.json"
        path.write_text(json.dumps(_bench_dict(bound=True)), encoding="utf-8")
        return path

    def _retest(self, tmp_path: Path, form: str, *extra: str) -> Any:
        reply = "INCOHERENT" if form == "coherence" else "GOOD"
        with patch("infereval.providers.get_provider", return_value=_Recorder(reply)):
            return CliRunner().invoke(
                cli,
                [
                    "retest", "--auto", "--benchmark", str(self._bench_path(tmp_path)),
                    "--provider", "openai", "--model", "recorder-v1", "--n-samples", "1",
                    "--question-form", form, "-o", str(tmp_path / f"retest-{form}.json"),
                    *extra,
                ],
            )

    def test_two_captures_one_notice(self, tmp_path: Path) -> None:
        result = self._retest(tmp_path, "coherence")
        assert result.exit_code == 0, result.output
        lines = [line for line in result.output.splitlines() if line.startswith("WARNING:")]
        assert len(lines) == 1
        assert f"verification prompt '{BOUND_ID}'" in lines[0]

    def test_support_prints_no_notice(self, tmp_path: Path) -> None:
        result = self._retest(tmp_path, "support")
        assert result.exit_code == 0, result.output
        assert "WARNING:" not in result.output

    def test_fresh_capture_composes_with_an_earlier_baseline(self, tmp_path: Path) -> None:
        """A baseline as v0.17.12 wrote it (it carries the bound prompt's id)
        composes with a capture taken now, and the notice is printed once."""
        baseline = evaluate(
            _bench(),
            _Recorder("INCOHERENT"),
            config=EndorsementConfig(n_samples=1, question_form="coherence"),
            run_id="baseline",
        )
        earlier = baseline.model_copy(
            update={
                "endorsement_config": baseline.endorsement_config.model_copy(
                    update={"verification_prompt_id": BOUND_ID}
                )
            }
        )
        baseline_path = tmp_path / "eta-0.json"
        earlier.dump(baseline_path)
        result = self._retest(tmp_path, "coherence", "--baseline-from", str(baseline_path))
        assert result.exit_code == 0, result.output
        assert "incompatible runs" not in result.output
        lines = [line for line in result.output.splitlines() if line.startswith("WARNING:")]
        assert len(lines) == 1


class TestSweepCommand:
    """``sweep`` writes a run log for every value, so the logged warning
    never reaches the terminal either."""

    def _sweep(self, tmp_path: Path, form: str) -> Any:
        bench_path = tmp_path / "bench.json"
        bench_path.write_text(json.dumps(_bench_dict(bound=True)), encoding="utf-8")
        reply = "INCOHERENT" if form == "coherence" else "GOOD"
        with patch("infereval.cli.sweep_cmd.get_provider", return_value=_Recorder(reply)):
            return CliRunner().invoke(
                cli,
                [
                    "sweep", str(bench_path),
                    "--provider", "openai", "--model", "recorder-v1",
                    "--question-form", form,
                    "--vary", "n_samples", "--values", "1,2",
                    "--out-dir", str(tmp_path / f"sweep-{form}"),
                ],
            )

    def test_two_values_one_notice(self, tmp_path: Path) -> None:
        result = self._sweep(tmp_path, "coherence")
        assert result.exit_code == 0, result.output
        lines = [line for line in result.output.splitlines() if line.startswith("WARNING:")]
        assert len(lines) == 1
        assert f"verification prompt '{BOUND_ID}'" in lines[0]
        for v in (1, 2):
            events = _events(tmp_path / "sweep-coherence" / f"sweep-n_samples={v}-run.jsonl")
            assert sum(e.get("event") == EVENT for e in events) == 1

    def test_support_prints_no_notice(self, tmp_path: Path) -> None:
        result = self._sweep(tmp_path, "support")
        assert result.exit_code == 0, result.output
        assert "WARNING:" not in result.output


class TestRetestComposesAcrossTheChange:
    """Coherence evaluations written up to v0.17.12 carry the bound prompt's
    id; the ones written now do not. Both sent the same prompts, so the
    retest setup check must not refuse the pair."""

    def _coherence_pair(self) -> tuple[Evaluation, Evaluation]:
        fresh = evaluate(
            _bench(),
            _Recorder("INCOHERENT"),
            config=EndorsementConfig(n_samples=1, question_form="coherence"),
            run_id="fresh",
        )
        # The same run as v0.17.12 recorded it.
        earlier = fresh.model_copy(
            update={
                "id": "earlier",
                "endorsement_config": fresh.endorsement_config.model_copy(
                    update={"verification_prompt_id": BOUND_ID}
                ),
            }
        )
        return earlier, fresh

    def test_coherence_runs_compose(self) -> None:
        earlier, fresh = self._coherence_pair()
        assert earlier.endorsement_config != fresh.endorsement_config
        assert not compute_retest(earlier, fresh).flipped_items
        assert not compute_retest(fresh, earlier).flipped_items

    def test_coherence_runs_under_different_frames_are_still_refused(self) -> None:
        earlier, fresh = self._coherence_pair()
        other_frame = fresh.model_copy(
            update={
                "endorsement_config": fresh.endorsement_config.model_copy(
                    update={"coherence_frame_id": "defeasible-coherence-explicit-v1"}
                )
            }
        )
        with pytest.raises(RetestConfigMismatchError, match="endorsement_config"):
            compute_retest(earlier, other_frame)

    def test_support_runs_under_different_prompts_are_still_refused(self) -> None:
        run = evaluate(
            _bench(),
            _Recorder("GOOD"),
            config=EndorsementConfig(n_samples=1, question_form="support"),
            run_id="support",
        )
        other_prompt = run.model_copy(
            update={
                "endorsement_config": run.endorsement_config.model_copy(
                    update={"verification_prompt_id": "another-prompt-v1"}
                )
            }
        )
        with pytest.raises(RetestConfigMismatchError, match="endorsement_config"):
            compute_retest(run, other_prompt)

    def test_support_and_coherence_runs_are_still_refused(self) -> None:
        _, coherence = self._coherence_pair()
        support = evaluate(
            _bench(),
            _Recorder("GOOD"),
            config=EndorsementConfig(n_samples=1, question_form="support"),
            run_id="support",
        )
        with pytest.raises(RetestConfigMismatchError, match="endorsement_config"):
            compute_retest(support, coherence)

    @pytest.mark.parametrize("field, value", [("n_samples", 2), ("tie_break", "good")])
    def test_coherence_runs_that_differ_in_another_field_are_still_refused(
        self, field: str, value: object
    ) -> None:
        earlier, fresh = self._coherence_pair()
        other = fresh.model_copy(
            update={
                "endorsement_config": fresh.endorsement_config.model_copy(update={field: value})
            }
        )
        with pytest.raises(RetestConfigMismatchError, match="endorsement_config"):
            compute_retest(earlier, other)

    def test_an_evaluation_with_no_benchmark_hash_is_compared_on_every_field(self) -> None:
        """``evaluate()`` always records the hash. An evaluation without
        one was built by other means, and its recorded frame need not be
        the one it was elicited under, so the prompt id is not set aside."""
        earlier, fresh = self._coherence_pair()
        assert fresh.benchmark_hash is not None
        hand_built = earlier.model_copy(update={"benchmark_hash": None})
        with pytest.raises(RetestConfigMismatchError, match="endorsement_config"):
            compute_retest(hand_built, fresh)
        with pytest.raises(RetestConfigMismatchError, match="endorsement_config"):
            compute_retest(fresh, hand_built)


class TestTheEventNamesWhatWasUsedInstead:
    def test_a_bound_template_and_frame_are_named(self, tmp_path: Path) -> None:
        data = _bench_dict(bound=True)
        data["template_id"] = "framework-default-v2"
        data["coherence_frame_id"] = "defeasible-coherence-explicit-v1"
        log = tmp_path / "run.jsonl"
        evaluate(
            Benchmark.model_validate(data),
            _Recorder("INCOHERENT"),
            config=EndorsementConfig(n_samples=1, question_form="coherence"),
            log_path=log,
        )
        (event,) = [e for e in _events(log) if e["event"] == EVENT]
        assert event["template_id"] == "framework-default-v2"
        assert event["coherence_frame_id"] == "defeasible-coherence-explicit-v1"


class TestAnArgumentTakesPrecedenceOverTheBinding:
    def test_the_argument_is_named_when_the_benchmark_also_binds_a_prompt(
        self, tmp_path: Path
    ) -> None:
        prompt = VerificationPrompt(
            id="argument-prompt-v1",
            system="sys",
            user_template="{premise_context} {conclusion_context}",
        )
        log = tmp_path / "run.jsonl"
        evaluate(
            _bench(bound=True),
            _Recorder("INCOHERENT"),
            config=EndorsementConfig(n_samples=1, question_form="coherence"),
            verification_prompt=prompt,
            log_path=log,
        )
        (event,) = [e for e in _events(log) if e["event"] == EVENT]
        assert event["binding"] == "argument"
        assert event["unapplied_verification_prompt_id"] == "argument-prompt-v1"


class TestNoticeOnlyWhenSomethingIsBound:
    def test_evaluate_with_a_run_log_on_an_unbound_benchmark(self, tmp_path: Path) -> None:
        bench_path = tmp_path / "bench.json"
        bench_path.write_text(json.dumps(_bench_dict(bound=False)), encoding="utf-8")
        with patch(
            "infereval.cli.evaluate_cmd.get_provider", return_value=_Recorder("INCOHERENT")
        ):
            result = CliRunner().invoke(
                cli,
                [
                    "evaluate", str(bench_path), "--provider", "openai", "--model", "m",
                    "--output", str(tmp_path / "eta.json"), "--n-samples", "1",
                    "--question-form", "coherence", "--log", str(tmp_path / "run.jsonl"),
                ],
            )
        assert result.exit_code == 0, result.output
        assert "WARNING:" not in result.output

    def test_retest_auto_says_how_to_keep_the_run_logs(self, tmp_path: Path) -> None:
        bench_path = tmp_path / "bench.json"
        bench_path.write_text(json.dumps(_bench_dict(bound=True)), encoding="utf-8")

        def retest(*extra: str) -> str:
            with patch("infereval.providers.get_provider", return_value=_Recorder("INCOHERENT")):
                result = CliRunner().invoke(
                    cli,
                    [
                        "retest", "--auto", "--benchmark", str(bench_path),
                        "--provider", "openai", "--model", "recorder-v1", "--n-samples", "1",
                        "--question-form", "coherence", *extra,
                    ],
                )
            assert result.exit_code == 0, result.output
            (line,) = [x for x in result.output.splitlines() if x.startswith("WARNING:")]
            return str(line)

        assert "pass --save-etas to keep them" in retest()
        kept = retest("--save-etas", str(tmp_path / "etas"))
        assert "pass --save-etas" not in kept
        assert "(logged as verification_prompt.not_applied)" in kept

    def test_a_paraphrase_cycle_with_a_run_log_is_told_once(self, tmp_path: Path) -> None:
        data = _bench_dict(bound=True)
        data["bearers"]["p"]["paraphrases"] = ["p, put another way"]
        data["bearers"]["c"]["paraphrases"] = ["c, put another way"]
        bench_path = tmp_path / "bench.json"
        bench_path.write_text(json.dumps(data), encoding="utf-8")
        with patch(
            "infereval.cli.evaluate_cmd.get_provider", return_value=_Recorder("INCOHERENT")
        ):
            result = CliRunner().invoke(
                cli,
                [
                    "evaluate", str(bench_path), "--provider", "openai", "--model", "m",
                    "--output", str(tmp_path / "eta.json"), "--n-samples", "1",
                    "--question-form", "coherence", "--paraphrase-cycle",
                    "--log", str(tmp_path / "run.jsonl"),
                ],
            )
        assert result.exit_code == 0, result.output
        assert len(list(tmp_path.glob("eta-v*.json"))) == 2
        lines = [x for x in result.output.splitlines() if x.startswith("WARNING:")]
        assert len(lines) == 1
