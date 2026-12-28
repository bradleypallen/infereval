"""``survey import`` refuses a question form other than the one the export recorded.

The exporters write ``question_form`` on every row of the mapping sidecar.
Nothing read it back: an import under the other form either stopped in the
decoder with a traceback or, with a benchmark's own answer labels, decoded
every answer with the opposite polarity. Every test passes the question form
explicitly.
"""

from __future__ import annotations

import csv
import json
import logging
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from infereval.benchmark import Benchmark
from infereval.cli.main import cli
from infereval.survey.qualtrics_csv import QuestionFormMismatchError, check_question_form

COHERENT, INCOHERENT, UNCLEAR = (
    "Coherent — the position can be held without conflict",
    "Incoherent — the position is untenable",
    "Unclear — cannot judge",
)
GOOD, BAD, ABSTAIN = (
    "Good — follows from premises",
    "Bad — does not follow",
    "Abstain — cannot judge",
)
# A benchmark's own support labels (good, bad, abstain) that begin with the
# words the coherence decoder reads with the opposite polarity.
OWN_LABELS = ["Coherent with the premises", "Incoherent with the premises", "Unclear"]
ITEMS = ["i1", "i2", "i3"]


def _bench_dict(*, own_labels: bool = False) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": "form-guard",
        "bearers": {b: {"expression": b} for b in ("p", "c")},
        "analysts": [{"id": "seed"}],
        "items": [
            {"id": i, "premises": ["p"], "conclusions": ["c"], "analyst_verdicts": ["good"]}
            for i in ITEMS
        ],
    }
    if own_labels:
        data["verification_prompt"] = {
            "id": "own-labels-v1",
            "template": "P: {premise_context}\nC: {conclusion_context}\nVerdict:",
            "survey_header": "Instructions.\n\nDoes it follow?",
            "survey_stem": "Does it follow?",
            "survey_choices": OWN_LABELS,
        }
    return data


def _write_bench(tmp_path: Path, **kw: Any) -> Path:
    path = tmp_path / "bench.json"
    path.write_text(json.dumps(_bench_dict(**kw)), encoding="utf-8")
    return path


def _export(bench: Path, out: Path, *args: str) -> list[dict[str, Any]]:
    """Run ``survey export`` and return the sidecar it wrote."""
    result = CliRunner().invoke(cli, ["survey", "export", str(bench), "-o", str(out), *args])
    assert result.exit_code == 0, result.output
    sidecar = out.with_suffix(out.suffix + ".mapping.json")
    mapping: list[dict[str, Any]] = json.loads(sidecar.read_text())
    return mapping


def _qualtrics_csv(path: Path, answers: list[str]) -> Path:
    header = ["ResponseId", "Finished", "expertise", *ITEMS]
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerow(header)
        writer.writerow(["{}"] * len(header))
        writer.writerow(["R_1", "True", "x", *answers])
    return path


def _import(bench: Path, responses: Path, out: Path, *args: str) -> Any:
    return CliRunner().invoke(
        cli, ["survey", "import", str(bench), "-r", str(responses), "-o", str(out), *args]
    )


def _new_verdicts(out: Path) -> list[str | None]:
    merged = Benchmark.load(out)
    return [
        None if item.analyst_verdicts[-1] is None else str(item.analyst_verdicts[-1])
        for item in merged.items
    ]


class TestCheckQuestionForm:
    ROWS = [{"item_id": "i1", "question_form": "support"}, {"item_id": "i2",
                                                           "question_form": "support"}]

    def test_matching_form_passes(self) -> None:
        check_question_form(self.ROWS, declared_question_form="support")

    @pytest.mark.parametrize(
        ("recorded", "declared"), [("support", "coherence"), ("coherence", "support")]
    )
    def test_mismatch_is_refused(self, recorded: str, declared: str) -> None:
        rows = [{"item_id": "i1", "question_form": recorded}]
        with pytest.raises(QuestionFormMismatchError) as exc_info:
            check_question_form(rows, declared_question_form=declared)
        message = str(exc_info.value)
        assert f"records question_form='{recorded}'" in message
        assert f"declares question_form='{declared}'" in message
        assert f"--question-form {recorded}" in message

    def test_conflicting_rows_are_refused(self) -> None:
        rows = [{"item_id": "i1", "question_form": "support"},
                {"item_id": "i2", "question_form": "coherence"}]
        with pytest.raises(QuestionFormMismatchError, match="conflicting question forms"):
            check_question_form(rows, declared_question_form="support")

    @pytest.mark.parametrize("declared", ["support", "coherence"])
    def test_nothing_recorded_is_nothing_to_compare(
        self, declared: str, caplog: pytest.LogCaptureFixture
    ) -> None:
        """No sidecar, or a sidecar from before the field existed."""
        older_rows = [{"item_id": "i1", "verdict_data_export_tag": "i1", "was_hashed": False}]
        with caplog.at_level(logging.INFO, logger="infereval.survey.qualtrics_csv"):
            check_question_form(None, declared_question_form=declared)
            check_question_form(older_rows, declared_question_form=declared)
        guard = [r.getMessage() for r in caplog.records
                 if "survey.import.question_form_guard" in r.getMessage()]
        assert guard == [
            f"survey.import.question_form_guard declared={declared} recorded=None sidecar=False",
            f"survey.import.question_form_guard declared={declared} recorded=None sidecar=True",
        ]

    def test_mismatch_error_is_a_value_error(self) -> None:
        assert issubclass(QuestionFormMismatchError, ValueError)


class TestCoherenceExportImportedAsSupport:
    """Before: the decoder raised on the first cell (exit code 1, traceback)."""

    def _setup(self, tmp_path: Path) -> tuple[Path, Path]:
        bench = _write_bench(tmp_path)
        mapping = _export(
            bench, tmp_path / "survey.qsf", "--question-form", "coherence",
            "--coherence-frame", "defeasible-coherence-explicit-v1",
        )
        assert {row["question_form"] for row in mapping} == {"coherence"}
        responses = _qualtrics_csv(tmp_path / "responses.csv", [INCOHERENT, COHERENT, UNCLEAR])
        (tmp_path / "responses.csv.mapping.json").write_text(json.dumps(mapping))
        return bench, responses

    def test_refused_with_a_clear_error(self, tmp_path: Path) -> None:
        bench, responses = self._setup(tmp_path)
        out = tmp_path / "merged.json"
        result = _import(bench, responses, out, "--question-form", "support")
        assert result.exit_code == 2
        assert result.exception is None or isinstance(result.exception, SystemExit)
        assert result.output.startswith("ERROR: question form mismatch — ")
        assert "records question_form='coherence'" in result.output
        assert "--question-form coherence" in result.output
        assert not out.exists()

    def test_imports_under_the_recorded_form(self, tmp_path: Path) -> None:
        bench, responses = self._setup(tmp_path)
        out = tmp_path / "merged.json"
        result = _import(
            bench, responses, out, "--question-form", "coherence",
            "--coherence-frame", "defeasible-coherence-explicit-v1",
        )
        assert result.exit_code == 0, result.output
        assert _new_verdicts(out) == ["good", "bad", "abstain"]


class TestSupportExportImportedAsCoherence:
    """Before: with the benchmark's own labels this exited 0 and wrote every
    answer with the opposite polarity."""

    def _setup(self, tmp_path: Path) -> tuple[Path, Path]:
        bench = _write_bench(tmp_path, own_labels=True)
        mapping = _export(bench, tmp_path / "survey.qsf", "--question-form", "support")
        assert {row["question_form"] for row in mapping} == {"support"}
        # The respondent answers good, bad, abstain in the export's own labels.
        responses = _qualtrics_csv(tmp_path / "responses.csv", OWN_LABELS)
        (tmp_path / "responses.csv.mapping.json").write_text(json.dumps(mapping))
        return bench, responses

    def test_refused_instead_of_decoded_with_the_wrong_polarity(self, tmp_path: Path) -> None:
        bench, responses = self._setup(tmp_path)
        out = tmp_path / "merged.json"
        result = _import(bench, responses, out, "--question-form", "coherence")
        assert result.exit_code == 2
        assert result.output.startswith("ERROR: question form mismatch — ")
        assert "records question_form='support'" in result.output
        assert not out.exists()

    def test_explicit_mapping_path_is_checked_too(self, tmp_path: Path) -> None:
        bench, responses = self._setup(tmp_path)
        moved = tmp_path / "elsewhere.mapping.json"
        (tmp_path / "responses.csv.mapping.json").rename(moved)
        out = tmp_path / "merged.json"
        result = _import(
            bench, responses, out, "--question-form", "coherence", "--mapping", str(moved)
        )
        assert result.exit_code == 2
        assert "question form mismatch" in result.output
        assert not out.exists()

    def test_imports_under_the_recorded_form(self, tmp_path: Path) -> None:
        bench, responses = self._setup(tmp_path)
        out = tmp_path / "merged.json"
        result = _import(bench, responses, out, "--question-form", "support")
        assert result.exit_code == 0, result.output
        assert _new_verdicts(out) == ["good", "bad", "abstain"]


class TestOtherPlatforms:
    """Google Forms and SurveyMonkey imports always read a sidecar."""

    @pytest.mark.parametrize("platform", ["google_forms", "surveymonkey"])
    def test_mismatch_is_refused(self, tmp_path: Path, platform: str) -> None:
        bench = _write_bench(tmp_path)
        mapping = [
            {"item_id": i, "verdict_data_export_tag": i, "rationale_data_export_tag": None,
             "was_hashed": False, "question_form": "coherence", "frame_id": "thin-v1"}
            for i in ITEMS
        ]
        responses = tmp_path / "responses.csv"
        with responses.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(["Timestamp", "Expertise", *(f"Item {n} verdict" for n in (1, 2, 3))])
            writer.writerow(["6/1/2026 9:15:32", "x", INCOHERENT, COHERENT, UNCLEAR])
        (tmp_path / "responses.csv.mapping.json").write_text(json.dumps(mapping))
        out = tmp_path / "merged.json"
        result = _import(
            bench, responses, out, "--platform", platform, "--question-form", "support"
        )
        assert result.exit_code == 2
        assert result.output.startswith("ERROR: question form mismatch — ")
        assert not out.exists()


class TestNothingRecorded:
    """With no recorded form the import decodes under ``--question-form``,
    exactly as it did before."""

    def test_no_sidecar(self, tmp_path: Path) -> None:
        bench = _write_bench(tmp_path)
        responses = _qualtrics_csv(tmp_path / "responses.csv", [GOOD, BAD, ABSTAIN])
        out = tmp_path / "merged.json"
        result = _import(bench, responses, out, "--question-form", "support")
        assert result.exit_code == 0, result.output
        assert _new_verdicts(out) == ["good", "bad", "abstain"]

    @pytest.mark.parametrize(
        ("form", "answers"),
        [("support", [GOOD, BAD, ABSTAIN]), ("coherence", [INCOHERENT, COHERENT, UNCLEAR])],
    )
    def test_sidecar_from_before_the_field_existed(
        self, tmp_path: Path, form: str, answers: list[str]
    ) -> None:
        bench = _write_bench(tmp_path)
        responses = _qualtrics_csv(tmp_path / "responses.csv", answers)
        older = [
            {"item_id": i, "verdict_data_export_tag": i,
             "rationale_data_export_tag": f"{i}_rationale", "was_hashed": False}
            for i in ITEMS
        ]
        (tmp_path / "responses.csv.mapping.json").write_text(json.dumps(older))
        out = tmp_path / "merged.json"
        result = _import(bench, responses, out, "--question-form", form)
        assert result.exit_code == 0, result.output
        assert _new_verdicts(out) == ["good", "bad", "abstain"]

    def test_matching_sidecar_changes_nothing(self, tmp_path: Path) -> None:
        """The merged benchmark is the same file with or without a sidecar
        that records the form the import declares."""
        bench = _write_bench(tmp_path)
        plain_dir, sidecar_dir = tmp_path / "plain", tmp_path / "sidecar"
        plain_dir.mkdir()
        sidecar_dir.mkdir()
        answers = [GOOD, BAD, ABSTAIN]
        plain = _qualtrics_csv(plain_dir / "responses.csv", answers)
        with_sidecar = _qualtrics_csv(sidecar_dir / "responses.csv", answers)
        rows = [
            {"item_id": i, "verdict_data_export_tag": i, "rationale_data_export_tag": None,
             "confidence_data_export_tag": None, "was_hashed": False,
             "question_form": "support", "frame_id": "default-v1",
             "header_mode": "per-question"}
            for i in ITEMS
        ]
        (sidecar_dir / "responses.csv.mapping.json").write_text(json.dumps(rows))
        outs = []
        for responses in (plain, with_sidecar):
            out = responses.parent / "merged.json"
            result = _import(bench, responses, out, "--question-form", "support")
            assert result.exit_code == 0, result.output
            assert result.output == (
                f"OK: wrote merged benchmark to {out} (m=2 analysts, +1 new)\n"
            )
            outs.append(out.read_bytes())
        assert outs[0] == outs[1]
