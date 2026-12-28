"""Options that ``infereval sweep`` holds fixed, and the values it accepts.

An explicit ``--coherence-frame`` takes precedence over the benchmark's
binding, the thin frame included (before, ``--coherence-frame thin-v1``
was ignored when the benchmark bound another frame). A swept
``paraphrase_variant`` must be one the benchmark has. Every test names
its question form.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from infereval.benchmark import Benchmark
from infereval.cli.main import cli
from infereval.evaluation import EndorsementConfig, Evaluation
from infereval.providers.base import SampleRequest, SampleResult
from infereval.sweep import SweepError, run_sweep
from infereval.templates import THIN_COHERENCE_FRAME, coherence_frame_for_id

BOUND_FRAME = "defeasible-coherence-explicit-v1"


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


def _bench_dict(*, frame: str | None) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": "sweep-fixed-options",
        "bearers": {b: {"expression": b} for b in ("p", "c")},
        "analysts": [{"id": "a1"}],
        "items": [
            {"id": "i1", "premises": ["p"], "conclusions": ["c"], "analyst_verdicts": ["good"]},
        ],
    }
    if frame is not None:
        data["coherence_frame_id"] = frame
    return data


class TestExplicitCoherenceFrame:
    def _sweep(self, tmp_path: Path, *flags: str) -> tuple[_Recorder, Evaluation]:
        bench_path = tmp_path / "bench.json"
        bench_path.write_text(json.dumps(_bench_dict(frame=BOUND_FRAME)), encoding="utf-8")
        provider = _Recorder("INCOHERENT")
        out_dir = tmp_path / "out"
        with patch("infereval.cli.sweep_cmd.get_provider", return_value=provider):
            result = CliRunner().invoke(
                cli,
                [
                    "sweep", str(bench_path),
                    "--provider", "openai", "--model", "recorder-v1",
                    "--question-form", "coherence",
                    "--vary", "n_samples", "--values", "1",
                    "--out-dir", str(out_dir),
                    *flags,
                ],
            )
        assert result.exit_code == 0, result.output
        return provider, Evaluation.load(out_dir / "sweep-n_samples=1-eta.json")

    def test_thin_frame_is_honoured_over_the_benchmark_binding(self, tmp_path: Path) -> None:
        provider, eta = self._sweep(tmp_path, "--coherence-frame", THIN_COHERENCE_FRAME.id)
        assert [r.system for r in provider.requests] == [THIN_COHERENCE_FRAME.system]
        assert eta.endorsement_config.coherence_frame_id == THIN_COHERENCE_FRAME.id

    def test_without_the_option_the_benchmark_binding_applies(self, tmp_path: Path) -> None:
        provider, eta = self._sweep(tmp_path)
        assert [r.system for r in provider.requests] == [
            coherence_frame_for_id(BOUND_FRAME).system
        ]
        assert eta.endorsement_config.coherence_frame_id == BOUND_FRAME

    def test_run_sweep_passes_the_frame_to_every_value(self, tmp_path: Path) -> None:
        provider = _Recorder("INCOHERENT")
        run_sweep(
            Benchmark.model_validate(_bench_dict(frame=BOUND_FRAME)),
            provider,
            parameter="n_samples",
            values=[1, 2],
            out_dir=tmp_path,
            config=EndorsementConfig(question_form="coherence"),
            coherence_frame=THIN_COHERENCE_FRAME,
        )
        assert {r.system for r in provider.requests} == {THIN_COHERENCE_FRAME.system}
        assert len(provider.requests) == 3


class TestSweptParaphraseVariant:
    @pytest.mark.parametrize("values", [[0, 1], [-1], [2]])
    def test_a_variant_the_benchmark_does_not_have_is_refused(
        self, tmp_path: Path, values: list[object]
    ) -> None:
        """The benchmark has no paraphrases, so its only variant is 0."""
        provider = _Recorder("GOOD")
        with pytest.raises(SweepError, match="out of range; benchmark admits variants 0..0"):
            run_sweep(
                Benchmark.model_validate(_bench_dict(frame=None)),
                provider,
                parameter="paraphrase_variant",
                values=values,
                out_dir=tmp_path,
                config=EndorsementConfig(question_form="support"),
            )
        assert provider.requests == []

    def test_the_command_reports_it_as_an_error(self, tmp_path: Path) -> None:
        bench_path = tmp_path / "bench.json"
        bench_path.write_text(json.dumps(_bench_dict(frame=None)), encoding="utf-8")
        with patch("infereval.cli.sweep_cmd.get_provider", return_value=_Recorder("GOOD")):
            result = CliRunner().invoke(
                cli,
                [
                    "sweep", str(bench_path),
                    "--provider", "openai", "--model", "recorder-v1",
                    "--question-form", "support",
                    "--vary", "paraphrase_variant", "--values", "0,1",
                    "--out-dir", str(tmp_path / "out"),
                ],
            )
        assert result.exit_code == 1
        assert "ERROR: sweep aborted: paraphrase_variant=1 out of range" in result.output
