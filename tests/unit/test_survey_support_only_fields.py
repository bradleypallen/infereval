"""Survey fields that only the support form implements are refused under coherence.

A benchmark's verification prompt may declare how a survey shows each case
(``survey_body``, with its listed premises), its own answer labels
(``survey_choices``) and a confidence rating (``survey_confidence``). The
coherence form has no counterpart for any of them. Before this, a coherence
export left them out without a word. Every test passes the question form
explicitly.
"""

from __future__ import annotations

import csv
import json
import logging
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from infereval.benchmark import Benchmark
from infereval.cli.main import cli
from infereval.prompts import VerificationPrompt
from infereval.survey.google_forms_gas import build_gas_script
from infereval.survey.qualtrics_csv import merge_respondents, parse_qualtrics_csv
from infereval.survey.qualtrics_qsf import build_qsf
from infereval.survey.render import (
    COHERENCE_VERDICT_CHOICES,
    SUPPORT_ONLY_SURVEY_FIELDS,
    check_coherence_survey,
    render_survey_question,
    verdict_from_choice_text,
)
from infereval.survey.session import AssignmentSpec, BackgroundSpec
from infereval.survey.surveymonkey_api import build_surveymonkey_payload
from infereval.templates import THIN_COHERENCE_FRAME
from infereval.types import Verdict

HEADER = {"survey_header": "Instructions.\n\nDoes it follow?", "survey_stem": "Does it follow?"}
FIELDS: dict[str, Any] = {
    "survey_body": "{premise_list}\n\nSo: {conclusion_list}",
    "survey_choices": ["Good", "Bad", "Can't tell"],
    "survey_confidence": {"prompt": "How confident are you?", "labels": ["1 Low", "2 High"]},
}
WORDING_WARNING = "survey.frame.support_wording_not_applied"
BUILDERS = (build_qsf, build_gas_script, build_surveymonkey_payload)


def _bench_dict(**survey: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": "survey-fields",
        "bearers": {b: {"expression": f"{b} holds"} for b in ("p", "q", "c")},
        "analysts": [{"id": "a1"}],
        "items": [
            {"id": f"i{n}", "premises": ["p", "q"], "conclusions": ["c"],
             "analyst_verdicts": ["good"]}
            for n in range(1, 5)
        ],
    }
    if survey:
        data["verification_prompt"] = {
            "id": "own-prompt-v1",
            "template": "P: {premise_context}\nC: {conclusion_context}\nVerdict:",
            **survey,
        }
    return data


def _bench(**survey: Any) -> Benchmark:
    return Benchmark.model_validate(_bench_dict(**survey))


def _wording_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if WORDING_WARNING in r.getMessage()]


def test_the_support_only_fields_are_the_three_documented_ones() -> None:
    assert SUPPORT_ONLY_SURVEY_FIELDS == ("survey_body", "survey_choices", "survey_confidence")


class TestRefusedUnderCoherence:
    @pytest.mark.parametrize("field", sorted(FIELDS))
    def test_render_refuses_each_field(self, field: str) -> None:
        bench = _bench(**HEADER, **{field: FIELDS[field]})
        with pytest.raises(ValueError, match=f"'own-prompt-v1' declares {field}, which only"):
            render_survey_question(bench, bench.items[0], question_form="coherence")

    def test_error_names_every_declared_field_and_the_way_out(self) -> None:
        bench = _bench(**HEADER, **FIELDS)
        with pytest.raises(ValueError) as exc_info:
            check_coherence_survey(bench)
        message = str(exc_info.value)
        assert "declares survey_body, survey_choices, survey_confidence" in message
        assert "question_form='support'" in message
        assert "'survey-fields'" in message

    @pytest.mark.parametrize("field", sorted(FIELDS))
    @pytest.mark.parametrize("build", BUILDERS, ids=lambda b: b.__name__)
    def test_every_exporter_refuses(self, build: Any, field: str) -> None:
        bench = _bench(**HEADER, **{field: FIELDS[field]})
        with pytest.raises(ValueError, match=f"declares {field}, which only"):
            build(bench, question_form="coherence")

    def test_explicit_prompt_is_checked_too(self) -> None:
        vp = VerificationPrompt(
            id="explicit-v1",
            system="s",
            user_template="{premise_context} {conclusion_context}",
            survey_header="Does it follow?",
            survey_choices=("Yes", "No", "Can't tell"),
        )
        bench = _bench()
        with pytest.raises(ValueError, match="'explicit-v1' declares survey_choices"):
            render_survey_question(
                bench, bench.items[0], question_form="coherence", verification_prompt=vp
            )

    def test_support_still_renders_them(self) -> None:
        bench = _bench(**HEADER, **FIELDS)
        sq = render_survey_question(bench, bench.items[0], question_form="support")
        assert sq.body == "\u2022 P holds.\n\u2022 Q holds.\n\nSo: \u2022 C holds."
        assert sq.choices == ("Good", "Bad", "Can't tell")
        assert sq.confidence is not None
        assert sq.confidence.labels == ("1 Low", "2 High")
        _, mapping = build_qsf(bench, question_form="support")
        assert all(row["confidence_data_export_tag"] is not None for row in mapping)

    def test_fields_without_a_survey_header_are_not_a_survey_surface(self) -> None:
        """Without ``survey_header`` a support survey ignores the other survey
        fields too, so there is nothing a coherence survey would leave out."""
        bench = _bench(survey_body=FIELDS["survey_body"])
        check_coherence_survey(bench)
        sq = render_survey_question(bench, bench.items[0], question_form="coherence")
        assert sq.choices == COHERENCE_VERDICT_CHOICES


class TestExportCommand:
    @pytest.mark.parametrize("platform", ["qualtrics", "google_forms", "surveymonkey"])
    def test_coherence_export_is_refused_before_anything_is_written(
        self, tmp_path: Path, platform: str
    ) -> None:
        bench_path = tmp_path / "bench.json"
        bench_path.write_text(json.dumps(_bench_dict(**HEADER, **FIELDS)), encoding="utf-8")
        out = tmp_path / "out" / "survey.artifact"
        with patch("infereval.cli.survey_cmd.publish_to_surveymonkey") as publish:
            result = CliRunner().invoke(
                cli,
                [
                    "survey", "export", str(bench_path), "-o", str(out),
                    "--platform", platform, "--question-form", "coherence",
                ],
            )
        assert result.exit_code == 2, result.output
        assert result.output.startswith("ERROR: verification prompt 'own-prompt-v1' declares ")
        assert "survey_body, survey_choices, survey_confidence" in result.output
        publish.assert_not_called()
        assert not out.parent.exists()

    def test_support_export_of_the_same_benchmark_succeeds(self, tmp_path: Path) -> None:
        bench_path = tmp_path / "bench.json"
        bench_path.write_text(json.dumps(_bench_dict(**HEADER, **FIELDS)), encoding="utf-8")
        out = tmp_path / "survey.qsf"
        result = CliRunner().invoke(
            cli,
            ["survey", "export", str(bench_path), "-o", str(out), "--question-form", "support"],
        )
        assert result.exit_code == 0, result.output
        assert out.exists()
        assert "Confidence: asked after every verdict" in result.output


class TestImportCommand:
    """The import reads a benchmark's own labels and confidence rating only
    under support. Before, a coherence import passed over them without a
    word; with labels that begin with "Coherent" / "Incoherent" and no
    sidecar to compare, it wrote every answer with the opposite polarity.

    With nothing recorded about the export, a coherence import of such a
    benchmark is refused. When the sidecar records that the responses were
    exported under coherence (by a version that did not yet refuse that
    export), they hold coherence answers: the import decodes them and logs
    that the declared fields were not part of the survey."""

    LABELS = ["Coherent with the premises", "Incoherent with the premises", "Unclear"]

    def _setup(self, tmp_path: Path) -> tuple[Path, Path]:
        bench_path = tmp_path / "bench.json"
        bench_path.write_text(
            json.dumps(_bench_dict(**HEADER, survey_choices=self.LABELS)), encoding="utf-8"
        )
        responses = tmp_path / "responses.csv"  # no sidecar beside it
        with responses.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            header = ["ResponseId", "Finished", "expertise", "i1", "i2", "i3", "i4"]
            writer.writerow(header)
            writer.writerow(header)
            writer.writerow(["{}"] * len(header))
            writer.writerow(["R_1", "True", "", *self.LABELS, self.LABELS[0]])
        return bench_path, responses

    def test_coherence_import_with_nothing_recorded_is_refused(self, tmp_path: Path) -> None:
        bench_path, responses = self._setup(tmp_path)
        out = tmp_path / "merged.json"
        result = CliRunner().invoke(
            cli,
            [
                "survey", "import", str(bench_path), "-r", str(responses), "-o", str(out),
                "--question-form", "coherence",
            ],
        )
        assert result.exit_code == 2, result.output
        assert result.output.startswith(
            "ERROR: verification prompt 'own-prompt-v1' declares survey_choices, which only"
        )
        assert not out.exists()

    def test_a_sidecar_from_before_the_form_was_recorded_does_not_lift_the_refusal(
        self, tmp_path: Path
    ) -> None:
        bench_path, responses = self._setup(tmp_path)
        older = [{"item_id": f"i{n}", "verdict_data_export_tag": f"i{n}"} for n in range(1, 5)]
        (tmp_path / "responses.csv.mapping.json").write_text(json.dumps(older), encoding="utf-8")
        out = tmp_path / "merged.json"
        result = CliRunner().invoke(
            cli,
            [
                "survey", "import", str(bench_path), "-r", str(responses), "-o", str(out),
                "--question-form", "coherence",
            ],
        )
        assert result.exit_code == 2, result.output
        assert not out.exists()

    def test_coherence_import_of_a_recorded_coherence_export_is_decoded(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        bench_path, _ = self._setup(tmp_path)
        coherent, incoherent, unclear = (
            "Coherent — the position can be held without conflict",
            "Incoherent — the position is untenable",
            "Unclear — cannot judge",
        )
        responses = tmp_path / "coherence.csv"
        with responses.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            header = ["ResponseId", "Finished", "expertise", "i1", "i2", "i3", "i4"]
            writer.writerow(header)
            writer.writerow(header)
            writer.writerow(["{}"] * len(header))
            writer.writerow(["R_1", "True", "", incoherent, coherent, unclear, incoherent])
        recorded = [
            {"item_id": f"i{n}", "verdict_data_export_tag": f"i{n}", "question_form": "coherence"}
            for n in range(1, 5)
        ]
        (tmp_path / "coherence.csv.mapping.json").write_text(
            json.dumps(recorded), encoding="utf-8"
        )
        out = tmp_path / "merged.json"
        with caplog.at_level(logging.WARNING):
            result = CliRunner().invoke(
                cli,
                [
                    "survey", "import", str(bench_path), "-r", str(responses), "-o", str(out),
                    "--question-form", "coherence",
                ],
            )
        assert result.exit_code == 0, result.output
        merged = Benchmark.load(out)
        assert [item.analyst_verdicts[-1] for item in merged.items] == [
            Verdict.GOOD, Verdict.BAD, Verdict.ABSTAIN, Verdict.GOOD,
        ]
        warnings = [
            r.getMessage()
            for r in caplog.records
            if "survey.import.support_fields_not_applied" in r.getMessage()
        ]
        assert len(warnings) == 1
        assert "fields=survey_choices" in warnings[0]

    def test_support_import_decodes_the_declared_labels(self, tmp_path: Path) -> None:
        bench_path, responses = self._setup(tmp_path)
        out = tmp_path / "merged.json"
        result = CliRunner().invoke(
            cli,
            [
                "survey", "import", str(bench_path), "-r", str(responses), "-o", str(out),
                "--question-form", "support",
            ],
        )
        assert result.exit_code == 0, result.output
        merged = Benchmark.load(out)
        assert [item.analyst_verdicts[-1] for item in merged.items] == [
            Verdict.GOOD, Verdict.BAD, Verdict.ABSTAIN, Verdict.GOOD,
        ]


class TestSupportWordingUnderCoherence:
    """``survey_header`` / ``survey_stem`` word the support question. A
    coherence survey renders its coherence frame's header, as documented, and
    now says so once per export."""

    @pytest.mark.parametrize("build", BUILDERS, ids=lambda b: b.__name__)
    def test_one_warning_per_export(
        self, build: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        bench = _bench(**HEADER)
        with caplog.at_level(logging.WARNING, logger="infereval.survey"):
            _, mapping = build(bench, question_form="coherence")
        warnings = _wording_warnings(caplog)
        assert len(warnings) == 1  # four items, one warning
        assert "benchmark=survey-fields" in warnings[0]
        assert "verification_prompt=own-prompt-v1" in warnings[0]
        assert "coherence frame thin-v1" in warnings[0]
        assert {row["frame_id"] for row in mapping} == {"thin-v1"}
        assert {row["question_form"] for row in mapping} == {"coherence"}

    def test_the_coherence_header_is_what_renders(self) -> None:
        bench = _bench(**HEADER)
        sq = render_survey_question(bench, bench.items[0], question_form="coherence")
        assert sq.header == THIN_COHERENCE_FRAME.survey_header
        assert sq.choices == COHERENCE_VERDICT_CHOICES

    @pytest.mark.parametrize("build", BUILDERS, ids=lambda b: b.__name__)
    def test_no_warning_under_support(
        self, build: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING, logger="infereval.survey"):
            build(_bench(**HEADER), question_form="support")
        assert _wording_warnings(caplog) == []

    @pytest.mark.parametrize("build", BUILDERS, ids=lambda b: b.__name__)
    def test_no_warning_without_declared_wording(
        self, build: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING, logger="infereval.survey"):
            build(_bench(), question_form="coherence")
        assert _wording_warnings(caplog) == []


class TestDecodeRefusesSupportLabelsUnderCoherence:
    LABELS = ("Coherent with the premises", "Incoherent with the premises", "Unclear")

    def test_choices_under_coherence_raise(self) -> None:
        with pytest.raises(ValueError, match="choices are a support prompt's survey_choices"):
            verdict_from_choice_text(
                self.LABELS[0], question_form="coherence", choices=self.LABELS
            )

    def test_choices_under_support_decode_by_position(self) -> None:
        got = [
            verdict_from_choice_text(label, question_form="support", choices=self.LABELS)
            for label in self.LABELS
        ]
        assert got == [Verdict.GOOD, Verdict.BAD, Verdict.ABSTAIN]

    def test_parser_reports_the_cell(self, tmp_path: Path) -> None:
        path = tmp_path / "responses.csv"
        with path.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            header = ["ResponseId", "Finished", "expertise", "i1"]
            writer.writerow(header)
            writer.writerow(header)
            writer.writerow(["{}"] * len(header))
            writer.writerow(["R_1", "True", "", self.LABELS[0]])
        with pytest.raises(ValueError, match=r"row 4 column 'i1': choices are a support"):
            parse_qualtrics_csv(path, question_form="coherence", choices=self.LABELS)
        respondents = parse_qualtrics_csv(path, question_form="support", choices=self.LABELS)
        assert respondents[0].verdicts == {"i1": Verdict.GOOD}


class TestSessionPagesDoNotDependOnTheForm:
    """The closed background question and the rotated assignment are built
    from the survey flow, not from the question, so they need no refusal:
    a coherence export carries them exactly as a support export does."""

    def _flow(self, qsf: dict[str, Any]) -> Any:
        return next(el for el in qsf["SurveyElements"] if el["Element"] == "FL")["Payload"]

    def _question(self, qsf: dict[str, Any], tag: str) -> dict[str, Any]:
        return next(
            el["Payload"] for el in qsf["SurveyElements"]
            if el["Element"] == "SQ" and el["Payload"].get("DataExportTag") == tag
        )

    def test_background_question(self) -> None:
        background = BackgroundSpec(prompt="Any training in logic?", choices=("None", "Some"))
        support, _ = build_qsf(_bench(), question_form="support", background=background)
        coherence, _ = build_qsf(_bench(), question_form="coherence", background=background)
        question = self._question(coherence, "expertise")
        assert question == self._question(support, "expertise")
        assert [c["Display"] for c in question["Choices"].values()] == ["None", "Some"]
        assert question["Validation"]["Settings"]["ForceResponse"] == "ON"

    def test_rotated_assignment(self) -> None:
        assignment = AssignmentSpec(core=("i1", "i2"), rotated_per_respondent=1)
        support, _ = build_qsf(_bench(), question_form="support", assignment=assignment)
        coherence, mapping = build_qsf(
            _bench(), question_form="coherence", assignment=assignment
        )
        assert self._flow(coherence) == self._flow(support)
        assert {row["question_form"] for row in mapping} == {"coherence"}

    def test_unshown_rotated_item_imports_as_not_rated(self, tmp_path: Path) -> None:
        assignment = AssignmentSpec(core=("i1", "i2"), rotated_per_respondent=1)
        bench = _bench()
        _, mapping = build_qsf(bench, question_form="coherence", assignment=assignment)
        path = tmp_path / "responses.csv"
        with path.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            header = ["ResponseId", "Finished", "expertise", "i1", "i2", "i3", "i4"]
            writer.writerow(header)
            writer.writerow(header)
            writer.writerow(["{}"] * len(header))
            writer.writerow([
                "R_1", "True", "Some", COHERENCE_VERDICT_CHOICES[1],
                COHERENCE_VERDICT_CHOICES[0], COHERENCE_VERDICT_CHOICES[2], "",
            ])
        merged = merge_respondents(
            bench,
            parse_qualtrics_csv(path, question_form="coherence"),
            mapping=mapping,
            assignment=assignment,
        )
        assert merged.analysts[-1].expertise_description == "Some"
        assert [item.analyst_verdicts[-1] for item in merged.items] == [
            Verdict.GOOD, Verdict.BAD, Verdict.ABSTAIN, None,
        ]
