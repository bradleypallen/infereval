"""More cases for the survey question-form guard and the support-only fields.

The import refusal on every platform and for each of the three fields, a
sidecar in which only some rows record a form, the frame the wording
warning names, the sidecar in the place where ``survey export`` writes
it, and the wording of the refusals, the warnings and the help. Every
test passes the question form explicitly.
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
from infereval.survey.google_forms_gas import build_gas_script
from infereval.survey.qualtrics_csv import QuestionFormMismatchError, check_question_form
from infereval.survey.qualtrics_qsf import build_qsf
from infereval.survey.surveymonkey_api import build_surveymonkey_payload
from infereval.templates import coherence_frame_for_id

HEADER = {"survey_header": "Instructions.\n\nDoes it follow?", "survey_stem": "Does it follow?"}
FIELDS: dict[str, Any] = {
    "survey_body": "{premise_list}\n\nSo: {conclusion_list}",
    "survey_choices": ["Good", "Bad", "Can't tell"],
    "survey_confidence": {"prompt": "How confident are you?", "labels": ["1 Low", "2 High"]},
}
COHERENT, INCOHERENT, UNCLEAR = (
    "Coherent — the position can be held without conflict",
    "Incoherent — the position is untenable",
    "Unclear — cannot judge",
)
ITEMS = ["i1", "i2", "i3"]
BUILDERS = (build_qsf, build_gas_script, build_surveymonkey_payload)
WORDING_WARNING = "survey.frame.support_wording_not_applied"


def _bench_dict(*, items: list[str] | None = None, **survey: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": "form-cases",
        "bearers": {b: {"expression": f"{b} holds"} for b in ("p", "c")},
        "analysts": [{"id": "seed"}],
        "items": [
            {"id": i, "premises": ["p"], "conclusions": ["c"], "analyst_verdicts": ["good"]}
            for i in (ITEMS if items is None else items)
        ],
    }
    if survey:
        data["verification_prompt"] = {
            "id": "own-prompt-v1",
            "template": "P: {premise_context}\nC: {conclusion_context}\nVerdict:",
            **survey,
        }
    return data


def _write_bench(tmp_path: Path, **survey: Any) -> Path:
    path = tmp_path / "bench.json"
    path.write_text(json.dumps(_bench_dict(**survey)), encoding="utf-8")
    return path


def _responses(tmp_path: Path, platform: str, answers: list[str]) -> Path:
    """A one-respondent responses file in the shape each platform downloads."""
    path = tmp_path / "responses.csv"
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        if platform == "qualtrics":
            header = ["ResponseId", "Finished", "expertise", *ITEMS]
            writer.writerow(header)
            writer.writerow(header)
            writer.writerow(["{}"] * len(header))
            writer.writerow(["R_1", "True", "x", *answers])
        elif platform == "google_forms":
            writer.writerow(["Timestamp", "Expertise", *(f"Item {n} verdict" for n in (1, 2, 3))])
            writer.writerow(["6/1/2026 9:15:32", "x", *answers])
        else:
            writer.writerow(
                ["Respondent ID", "Collector ID", "Start Date", "End Date", "Expertise",
                 *(f"Item {n} verdict" for n in (1, 2, 3))]
            )
            writer.writerow(
                ["SM_1", "c1", "06/01/2026 09:15:32", "06/01/2026 09:42:11", "x", *answers]
            )
    return path


def _import(bench: Path, responses: Path, out: Path, *args: str) -> Any:
    return CliRunner().invoke(
        cli, ["survey", "import", str(bench), "-r", str(responses), "-o", str(out), *args]
    )


# ---- The refusal and the guard, case by case ------------------------------


class TestImportRefusalEveryPlatformAndField:
    @pytest.mark.parametrize("platform", ["qualtrics", "google_forms", "surveymonkey"])
    @pytest.mark.parametrize("field", sorted(FIELDS))
    def test_coherence_import_with_nothing_recorded_is_refused(
        self, tmp_path: Path, platform: str, field: str
    ) -> None:
        bench = _write_bench(tmp_path, **HEADER, **{field: FIELDS[field]})
        responses = _responses(tmp_path, platform, [INCOHERENT, COHERENT, UNCLEAR])
        out = tmp_path / "merged.json"
        result = _import(
            bench, responses, out, "--platform", platform, "--question-form", "coherence"
        )
        assert result.exit_code == 2, result.output
        assert result.output.startswith(
            f"ERROR: verification prompt 'own-prompt-v1' declares {field}, which only"
        )
        assert not out.exists()

    @pytest.mark.parametrize("platform", ["google_forms", "surveymonkey"])
    @pytest.mark.parametrize("field", sorted(FIELDS))
    def test_recorded_coherence_export_is_decoded(
        self, tmp_path: Path, platform: str, field: str, caplog: pytest.LogCaptureFixture
    ) -> None:
        bench = _write_bench(tmp_path, **HEADER, **{field: FIELDS[field]})
        responses = _responses(tmp_path, platform, [INCOHERENT, COHERENT, UNCLEAR])
        sidecar = tmp_path / "form.gs.mapping.json"  # where the export writes it
        sidecar.write_text(
            json.dumps(
                [
                    {"item_id": i, "verdict_data_export_tag": i,
                     "rationale_data_export_tag": None, "was_hashed": False,
                     "question_form": "coherence", "frame_id": "thin-v1"}
                    for i in ITEMS
                ]
            ),
            encoding="utf-8",
        )
        out = tmp_path / "merged.json"
        with caplog.at_level(logging.WARNING):
            result = _import(
                bench, responses, out, "--platform", platform, "--question-form", "coherence",
                "--mapping", str(sidecar),
            )
        assert result.exit_code == 0, result.output
        merged = Benchmark.load(out)
        assert [str(item.analyst_verdicts[-1]) for item in merged.items] == [
            "good", "bad", "abstain",
        ]
        warnings = [
            r.getMessage() for r in caplog.records
            if "survey.import.support_fields_not_applied" in r.getMessage()
        ]
        assert len(warnings) == 1
        assert f"fields={field}" in warnings[0]


class TestGuardWithPartlyRecordedRows:
    """Rows without ``question_form`` are not a second form: the rows that
    record one decide."""

    ROWS = [{"item_id": "i1", "question_form": "support"}, {"item_id": "i2"},
            {"item_id": "i3", "question_form": None}]

    def test_the_recorded_rows_decide(self) -> None:
        assert check_question_form(self.ROWS, declared_question_form="support") == "support"

    def test_and_a_mismatch_with_them_is_refused(self) -> None:
        with pytest.raises(QuestionFormMismatchError, match="records question_form='support'"):
            check_question_form(self.ROWS, declared_question_form="coherence")


class TestWordingWarningNamesTheFrameRendered:
    @pytest.mark.parametrize("build", BUILDERS, ids=lambda b: b.__name__)
    def test_non_default_frame(self, build: Any, caplog: pytest.LogCaptureFixture) -> None:
        bench = Benchmark.model_validate(_bench_dict(**HEADER))
        frame = coherence_frame_for_id("defeasible-coherence-explicit-v1")
        with caplog.at_level(logging.WARNING, logger="infereval.survey"):
            _, mapping = build(bench, question_form="coherence", coherence_frame=frame)
        warnings = [r.getMessage() for r in caplog.records if WORDING_WARNING in r.getMessage()]
        assert len(warnings) == 1
        assert "coherence frame defeasible-coherence-explicit-v1 instead" in warnings[0]
        assert {row["frame_id"] for row in mapping} == {"defeasible-coherence-explicit-v1"}


class TestGuardWithTheSidecarWhereTheExportWroteIt:
    """The export writes ``<export output>.mapping.json``; the import finds
    it only when it is passed with ``--mapping``."""

    def test_mismatch_is_refused_through_the_exports_own_sidecar(self, tmp_path: Path) -> None:
        bench = _write_bench(tmp_path)
        qsf = tmp_path / "survey.qsf"
        result = CliRunner().invoke(
            cli,
            ["survey", "export", str(bench), "-o", str(qsf), "--question-form", "coherence",
             "--coherence-frame", "defeasible-coherence-explicit-v1"],
        )
        assert result.exit_code == 0, result.output
        sidecar = tmp_path / "survey.qsf.mapping.json"
        assert sidecar.exists()
        responses = _responses(tmp_path, "qualtrics", [INCOHERENT, COHERENT, UNCLEAR])
        out = tmp_path / "merged.json"
        result = _import(
            bench, responses, out, "--question-form", "support", "--mapping", str(sidecar)
        )
        assert result.exit_code == 2
        assert result.output.startswith("ERROR: question form mismatch — ")
        assert not out.exists()


# ---- Messages, warnings and help -----------------------------------------

class TestMessagesAndHelp:
    def test_import_refusal_says_what_to_do_with_collected_coherence_responses(
        self, tmp_path: Path
    ) -> None:
        bench = _write_bench(tmp_path, **HEADER, survey_body=FIELDS["survey_body"])
        responses = _responses(tmp_path, "qualtrics", [INCOHERENT, COHERENT, UNCLEAR])
        result = _import(bench, responses, tmp_path / "merged.json", "--question-form", "coherence")
        assert result.exit_code == 2
        assert "--mapping" in result.output
        assert "the version that exported them" in result.output

    def test_export_refusal_keeps_the_one_line_message(self, tmp_path: Path) -> None:
        bench = _write_bench(tmp_path, **HEADER, survey_body=FIELDS["survey_body"])
        result = CliRunner().invoke(
            cli,
            ["survey", "export", str(bench), "-o", str(tmp_path / "s.qsf"),
             "--question-form", "coherence"],
        )
        assert result.exit_code == 2
        assert "--mapping" not in result.output
        assert result.output.count("\n") == 1

    @pytest.mark.parametrize("recorded", ["Support", "support ", "", "both"])
    @pytest.mark.parametrize("declared", ["support", "coherence"])
    def test_unrecognised_recorded_form(self, recorded: str, declared: str) -> None:
        rows = [{"item_id": "i1", "question_form": recorded}]
        with pytest.raises(QuestionFormMismatchError) as exc_info:
            check_question_form(rows, declared_question_form=declared)
        message = str(exc_info.value)
        assert "unrecognised question_form=" in message
        assert "--question-form" not in message
        assert "opposite polarity" not in message

    @pytest.mark.parametrize("build", BUILDERS, ids=lambda b: b.__name__)
    def test_no_wording_warning_when_no_item_is_rendered(
        self, build: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        bench = Benchmark.model_validate(_bench_dict(items=[], **HEADER))
        with caplog.at_level(logging.WARNING, logger="infereval.survey"):
            build(bench, question_form="coherence")
        assert [r for r in caplog.records if WORDING_WARNING in r.getMessage()] == []

    def test_help_texts(self) -> None:
        export_help = " ".join(
            CliRunner().invoke(cli, ["survey", "export", "--help"]).output.split()
        )
        import_help = " ".join(
            CliRunner().invoke(cli, ["survey", "import", "--help"]).output.split()
        )
        assert "together with survey_header is refused under 'coherence'" in export_help
        assert "unless the mapping sidecar records that the export was made under" in import_help
        assert "<csv-stem>.mapping.json" not in import_help
        assert "<CSV file name>.mapping.json" in import_help
