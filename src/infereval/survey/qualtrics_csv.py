"""Qualtrics CSV response-export reader + shared respondent merger.

Two surfaces here:

1. :func:`parse_qualtrics_csv` reads the 3-header-row Qualtrics
   ``Data + Choice Text`` CSV export and yields a list of
   :class:`~infereval.survey.render.SurveyRespondent`.
2. :func:`merge_respondents` takes a benchmark and a list of
   ``SurveyRespondent`` from any platform (Qualtrics, Google Forms,
   SurveyMonkey) and returns a new validated benchmark with one new
   analyst column per respondent. This is the *shared* merger — the
   Google Forms and SurveyMonkey CSV parsers import it from here.

The CSV format the Qualtrics user must export:

- Format → ``CSV``
- Format options → ``Use choice text`` (the cell value is the visible
  choice label, e.g. ``"Good — follows from premises"``)
- Include the first three header rows (the Qualtrics default).
"""

from __future__ import annotations

import csv
import logging
import re
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..types import Verdict
from .prolific import PROLIFIC_FIELDS
from .render import CONFIDENCE_SUFFIX, SurveyRespondent, verdict_from_choice_text
from .session import CHECK_TAG_PREFIX, CONSENT_TAG, REPEAT_TAG_PREFIX, is_session_tag

if TYPE_CHECKING:
    from ..benchmark import Benchmark
    from ..prompts import ConfidenceScale
    from .session import AssignmentSpec

log = logging.getLogger(__name__)


# Reserved DataExportTags the parser knows about (everything else is an
# item verdict or rationale column).
_EXPERTISE_TAG = "expertise"
_RATIONALE_SUFFIX = "_rationale"

# Qualtrics's stock columns (also appear in the CSV; we use these to
# extract the respondent metadata).
_RESPONSE_ID_COL = "ResponseId"
_START_DATE_COL = "StartDate"
_FINISHED_COL = "Finished"
_DURATION_COL = "Duration (in seconds)"

# Qualtrics's standard CSV export columns that are NOT verdict/rationale
# columns. We skip these unconditionally to avoid mis-parsing
# timestamps, progress percentages, etc., as verdict choice text.
_QUALTRICS_STOCK_COLUMNS: frozenset[str] = frozenset({
    "StartDate", "EndDate", "Status", "IPAddress",
    "Progress", "Duration (in seconds)", "Finished", "RecordedDate",
    "ResponseId", "RecipientLastName", "RecipientFirstName",
    "RecipientEmail", "ExternalReference", "LocationLatitude",
    "LocationLongitude", "DistributionChannel", "UserLanguage",
    # Embedded Data captured by the Prolific hand-off (export with
    # --prolific-completion-code). Skipped, never stored: Prolific ids are
    # pseudonymous personal data and the analyst id stays the ResponseId.
    *PROLIFIC_FIELDS,
})

#: Display-order columns Qualtrics adds for each randomizer when the export
#: option "Export viewing order data for randomized surveys" is ticked, such
#: as ``FL_3_DO`` (cell: ``FL_4|FL_9|...``). Skipped: the order is not a verdict.
_DISPLAY_ORDER_COLUMN = re.compile(r"^FL_\d+_DO$")


def parse_qualtrics_csv(
    path: Path,
    *,
    question_form: str = "support",
    choices: tuple[str, ...] | None = None,
    confidence: ConfidenceScale | None = None,
) -> list[SurveyRespondent]:
    """Parse a Qualtrics CSV export into a list of
    :class:`SurveyRespondent`.

    Skips the two question-text / metadata header rows that Qualtrics
    inserts after the column-name header. Maps each verdict cell's
    "Good …" / "Bad …" / "Abstain …" choice text back to
    :class:`~infereval.types.Verdict` via first-word match.

    Tolerant of missing rationale columns (rationales are optional);
    strict on malformed verdict values (anything that doesn't begin
    with one of the three keywords → :class:`ValueError` with the cell
    location). ``choices`` are the frame's declared ``survey_choices``
    (good, bad, abstain), decoded by exact match first. ``confidence`` is
    the frame's declared ``survey_confidence``: with it, each
    ``<tag>_confidence`` column is read as that item's rating (the 1-based
    position of the chosen label; an unknown label raises). Without it,
    such columns are read like any other.
    """
    with path.open("r", encoding="utf-8") as fh:
        reader = csv.reader(fh)
        try:
            header = next(reader)
        except StopIteration as exc:  # pragma: no cover -- defensive
            raise ValueError(f"Qualtrics CSV {path} is empty") from exc
        # Skip the next two metadata rows.
        try:
            next(reader)
            next(reader)
        except StopIteration:
            log.warning(
                "qualtrics.csv.short_header path=%s — expected 3 header rows; "
                "proceeding with what's available",
                path,
            )
        rows = list(reader)

    return _rows_to_respondents(
        header, rows, path=path, question_form=question_form, choices=choices,
        confidence=confidence,
    )


def _rows_to_respondents(
    header: list[str],
    rows: list[list[str]],
    *,
    path: Path,
    question_form: str = "support",
    choices: tuple[str, ...] | None = None,
    confidence: ConfidenceScale | None = None,
) -> list[SurveyRespondent]:
    """Convert parsed CSV rows to ``SurveyRespondent``s."""
    col_index = {name: i for i, name in enumerate(header)}
    respondents: list[SurveyRespondent] = []
    for row_n, row in enumerate(rows, start=4):  # human-friendly 1-based + 3 header rows
        if not any(cell.strip() for cell in row):
            continue  # skip blank trailing rows

        response_id = _cell(row, col_index, _RESPONSE_ID_COL, default=f"row{row_n}")
        started_at = _parse_started_at(_cell(row, col_index, _START_DATE_COL))
        finished = _cell(row, col_index, _FINISHED_COL, default="True").strip().lower() in {
            "true", "1", "yes",
        }
        expertise_raw = _cell(row, col_index, _EXPERTISE_TAG, default="").strip() or None

        verdicts: dict[str, Verdict] = {}
        rationales: dict[str, str | None] = {}
        confidences: dict[str, int] = {}
        check_answers: dict[str, str | None] = {}
        repeat_verdicts: dict[str, Verdict] = {}
        repeat_confidences: dict[str, int] = {}
        for col_name, col_idx in col_index.items():
            if (
                col_name in _QUALTRICS_STOCK_COLUMNS
                or col_name == _EXPERTISE_TAG
                or _DISPLAY_ORDER_COLUMN.match(col_name)
            ):
                continue
            cell = row[col_idx] if col_idx < len(row) else ""
            try:
                _quality_cell(
                    col_name, cell, question_form=question_form, choices=choices,
                    confidence=confidence, check_answers=check_answers,
                    repeat_verdicts=repeat_verdicts, repeat_confidences=repeat_confidences,
                )
            except ValueError as exc:
                raise ValueError(f"{path}: row {row_n} column {col_name!r}: {exc}") from None
            if is_session_tag(col_name):
                # Consent and practice answers (export with --consent /
                # --practice) are never verdicts.
                continue
            cell = row[col_idx] if col_idx < len(row) else ""
            if col_name.endswith(_RATIONALE_SUFFIX):
                tag = col_name[: -len(_RATIONALE_SUFFIX)]
                rationales[tag] = cell.strip() or None
            elif confidence is not None and col_name.endswith(CONFIDENCE_SUFFIX):
                if cell.strip():
                    try:
                        confidences[col_name[: -len(CONFIDENCE_SUFFIX)]] = (
                            confidence.value_of(cell)
                        )
                    except ValueError as exc:
                        raise ValueError(
                            f"{path}: row {row_n} column {col_name!r}: {exc}"
                        ) from None
            else:
                tag = col_name
                if not cell.strip():
                    # Missing verdict — leave it out of the dict; the
                    # merger's require_complete check picks this up.
                    continue
                try:
                    verdicts[tag] = _verdict_from_choice_text(
                        cell, question_form=question_form, choices=choices
                    )
                except ValueError as exc:
                    raise ValueError(
                        f"{path}: row {row_n} column {col_name!r}: {exc}"
                    ) from None

        if CONSENT_TAG in col_index and not verdicts:
            # A survey with a consent page ends before any item for those
            # who do not consent: their row carries no verdicts and is not
            # a respondent.
            log.info(
                "qualtrics.csv.no_consent path=%s row=%d response_id=%s consent=%r",
                path, row_n, response_id, _cell(row, col_index, CONSENT_TAG),
            )
            continue
        respondents.append(
            SurveyRespondent(
                response_id=response_id,
                started_at=started_at,
                finished=finished,
                expertise=expertise_raw,
                verdicts=verdicts,
                rationales=rationales,
                confidences=confidences,
                duration_seconds=_parse_duration(_cell(row, col_index, _DURATION_COL)),
                check_answers=check_answers,
                repeat_verdicts=repeat_verdicts,
                repeat_confidences=repeat_confidences,
            )
        )
    if confidence is not None:
        log.info(
            "qualtrics.csv.confidence path=%s respondents=%d ratings=%d",
            path, len(respondents), sum(len(r.confidences) for r in respondents),
        )
    return respondents


def _quality_cell(
    col_name: str,
    cell: str,
    *,
    question_form: str,
    choices: tuple[str, ...] | None,
    confidence: ConfidenceScale | None,
    check_answers: dict[str, str | None],
    repeat_verdicts: dict[str, Verdict],
    repeat_confidences: dict[str, int],
) -> None:
    """Record an attention-check or repeated-item cell (export with
    ``quality``); other columns are left alone."""
    text = cell.strip()
    if col_name.startswith(CHECK_TAG_PREFIX):
        check_id = col_name.removeprefix(CHECK_TAG_PREFIX)
        if not check_id.endswith((CONFIDENCE_SUFFIX, _RATIONALE_SUFFIX)):
            check_answers[check_id] = text or None
    elif col_name.startswith(REPEAT_TAG_PREFIX) and text:
        tag = col_name.removeprefix(REPEAT_TAG_PREFIX)
        if tag.endswith(_RATIONALE_SUFFIX):
            return
        if confidence is not None and tag.endswith(CONFIDENCE_SUFFIX):
            repeat_confidences[tag.removesuffix(CONFIDENCE_SUFFIX)] = confidence.value_of(text)
        else:
            repeat_verdicts[tag] = _verdict_from_choice_text(
                text, question_form=question_form, choices=choices
            )


def _parse_duration(raw: str) -> float | None:
    try:
        return float(raw) if raw.strip() else None
    except ValueError:
        return None


def _cell(row: list[str], col_index: dict[str, int], name: str, *, default: str = "") -> str:
    idx = col_index.get(name)
    if idx is None or idx >= len(row):
        return default
    return row[idx]


def _parse_started_at(raw: str) -> datetime | None:
    raw = raw.strip()
    if not raw:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(raw, fmt)  # noqa: DTZ007 -- Qualtrics uses local time
        except ValueError:
            continue
    log.warning("qualtrics.csv.bad_start_date raw=%r — leaving None", raw)
    return None


def _verdict_from_choice_text(
    cell: str,
    *,
    question_form: str = "support",
    choices: tuple[str, ...] | None = None,
) -> Verdict:
    """Map an MC choice label back to a :class:`Verdict`.

    Thin wrapper over the shared
    :func:`~infereval.survey.render.verdict_from_choice_text` (the single
    source of the choice→verdict mapping, including the coherence polarity
    inversion). Kept as a module-local name because the Google Forms and
    SurveyMonkey CSV parsers import it from here."""
    return verdict_from_choice_text(cell, question_form=question_form, choices=choices)


# ---- Shared merger (used by all three platforms' importers) --------------


class IncompleteRespondentError(ValueError):
    """Raised by :func:`merge_respondents` when ``require_complete=True``
    and a respondent has missing verdicts or didn't finish the survey."""


class FrameMismatchError(ValueError):
    """Raised by :func:`merge_respondents` when the coherence frame recorded
    in the export mapping sidecar conflicts with the frame the caller
    declares, or when the sidecar's rows record conflicting frames.

    Responses elicited under one norm-statement frame cannot be composed
    into a benchmark as if they were elicited under another — the frame
    is part of the instrument's identity (the survey-side analogue of the
    retest path's refusal to compose across ``question_form``)."""


class QuestionFormMismatchError(ValueError):
    """Raised by :func:`check_question_form` when the question form recorded
    in the export mapping sidecar conflicts with the form the caller
    declares, or when the sidecar's rows record conflicting forms.

    The two forms decode answers with opposite polarity (``coherence``
    reads Incoherent as good), so responses exported under one cannot be
    decoded under the other."""


def merge_respondents(
    benchmark: Benchmark,
    respondents: list[SurveyRespondent],
    *,
    mapping: list[dict[str, Any]] | None = None,
    analyst_id_prefix: str = "clinician-",
    require_complete: bool = True,
    frame_id: str | None = None,
    assignment: AssignmentSpec | None = None,
) -> Benchmark:
    """Extend ``benchmark`` with one new analyst column per respondent.

    Parameters
    ----------
    benchmark
        The benchmark to extend. Not mutated; returned as a new
        validated model.
    respondents
        From any platform's CSV parser (Qualtrics, Google Forms,
        SurveyMonkey).
    mapping
        Optional explicit ``item_id ↔ export_tag`` mapping (the sidecar
        ``mapping.json`` written at export time). When ``None``, the
        merger derives the mapping by calling
        :func:`~infereval.survey.render.sanitize_export_tag` on each
        ``item.id`` — works when no hashed-id mapping sidecar was
        written.
    analyst_id_prefix
        Prefix for the new analyst ids. Final id is
        ``f"{prefix}{response_id}"``. Default ``"clinician-"``.
    require_complete
        When ``True`` (default), reject any respondent who didn't
        ``finished=True`` or whose verdicts cover fewer than all items.
    frame_id
        The frame the caller declares the responses were elicited under.
        Compared against the ``frame_id`` recorded per row in the export
        mapping sidecar: a mismatch raises :class:`FrameMismatchError`
        instead of silently merging analyst columns elicited under a
        different instrument. ``None`` means no declaration — the guard
        then only checks that the sidecar's own rows agree with each
        other. Decode is untouched: this guards composition, not the
        choice→verdict mapping.
    assignment
        The incomplete design the survey was exported with (``--assignment``).
        An item a respondent has no verdict on is then recorded as ``None``
        (not rated) instead of ``abstain``, and ``require_complete`` asks
        for every core item plus exactly ``rotated_per_respondent`` rotated
        ones.

    Returns
    -------
    Benchmark
        A new benchmark with ``m_old + len(respondents)`` analyst
        columns. Validated via :meth:`Benchmark.model_validate` — any
        merger bug surfaces with a clear error.

    Raises
    ------
    IncompleteRespondentError
        When ``require_complete=True`` and a respondent fails the
        completeness check.
    FrameMismatchError
        When the sidecar-recorded frame conflicts with ``frame_id`` (or
        the sidecar rows conflict with each other).
    """
    from ..benchmark import Benchmark as _Benchmark  # local import; avoid TYPE_CHECKING cycle

    _check_frame_consistency(mapping, declared_frame_id=frame_id)

    tag_for_item: dict[str, str] = _build_tag_lookup(benchmark, mapping)
    rotated_ids: set[str] = set()
    if assignment is not None:
        rotated_ids = set(assignment.rotated([item.id for item in benchmark.items]))

    # Work with dicts throughout — model_validate runs at the end and
    # surfaces any merger bug with the existing Benchmark validator's
    # error messages.
    new_analysts: list[dict[str, Any]] = [a.model_dump() for a in benchmark.analysts]
    new_items_dicts = [item.model_dump() for item in benchmark.items]

    # The any_rationales flag drives whether we have to expand the
    # analyst_rationales list (None) into a populated [str|None] list.
    any_rationales = any(
        v for r in respondents for v in r.rationales.values() if v is not None
    )

    # Confidence ratings follow the same rule: once any analyst (old or
    # new) has them, every item carries a full-length list, None-padded.
    any_confidences = any(r.confidences for r in respondents) or any(
        item.analyst_confidences is not None for item in benchmark.items
    )
    if any_confidences:
        for item_dict in new_items_dicts:
            if item_dict.get("analyst_confidences") is None:
                item_dict["analyst_confidences"] = [None] * len(benchmark.analysts)

    for respondent in respondents:
        if require_complete:
            if not respondent.finished:
                raise IncompleteRespondentError(
                    f"respondent {respondent.response_id!r} did not finish the survey; "
                    "pass --allow-partial to import anyway"
                )
            missing = [
                item.id for item in benchmark.items
                if item.id not in rotated_ids and tag_for_item[item.id] not in respondent.verdicts
            ]
            if assignment is not None:
                n_rotated = sum(tag_for_item[i] in respondent.verdicts for i in rotated_ids)
                if n_rotated != assignment.rotated_per_respondent:
                    raise IncompleteRespondentError(
                        f"respondent {respondent.response_id!r} rated {n_rotated} rotated "
                        f"item(s), expected {assignment.rotated_per_respondent}; was the survey "
                        "exported with this assignment? Pass --allow-partial to import anyway"
                    )
            if missing:
                raise IncompleteRespondentError(
                    f"respondent {respondent.response_id!r} is missing verdicts on "
                    f"{len(missing)} item(s): {missing[:5]}{'…' if len(missing) > 5 else ''}; "
                    "pass --allow-partial to import anyway"
                )

        new_analysts.append({
            "id": f"{analyst_id_prefix}{respondent.response_id}",
            "display_name": None,
            "notes": None,
            "expertise_description": respondent.expertise,
            "panel": None,
        })

        for item_dict, item in zip(new_items_dicts, benchmark.items, strict=True):
            tag = tag_for_item[item.id]
            # Under an assignment a missing verdict is an item the
            # respondent was not shown (or did not reach): not rated.
            verdict = respondent.verdicts.get(
                tag, None if assignment is not None else Verdict.ABSTAIN
            )
            item_dict["analyst_verdicts"].append(verdict)

            if any_rationales:
                # ``analyst_rationales`` semantics: the WHOLE list is
                # None (no rationale discipline on this benchmark) or a
                # ``list[str]`` where empty string ``""`` is the
                # "this analyst gave no reason on this item" sentinel.
                # Per-entry ``None`` is deliberately not supported by
                # the model — see ``BenchmarkItem.analyst_rationales``
                # docstring.
                existing_rationales = item_dict.get("analyst_rationales")
                if existing_rationales is None:
                    # Expand the previously-None list to populated:
                    # all prior analysts get the empty-string sentinel.
                    existing_rationales = [""] * len(benchmark.analysts)
                    item_dict["analyst_rationales"] = existing_rationales
                rationale = respondent.rationales.get(tag)
                existing_rationales.append(rationale if rationale is not None else "")

            if any_confidences:
                item_dict["analyst_confidences"].append(respondent.confidences.get(tag))

    # Build and validate the new benchmark.
    merged = _Benchmark.model_validate(
        {
            **benchmark.model_dump(),
            "analysts": new_analysts,
            "items": new_items_dicts,
        }
    )
    return merged


def _check_frame_consistency(
    mapping: list[dict[str, Any]] | None,
    *,
    declared_frame_id: str | None,
) -> None:
    """The merge-side frame guard (survey analogue of the retest path's
    question_form composition rule).

    Reads the ``frame_id`` recorded per row in the export mapping sidecar
    and refuses to merge when (a) the rows record conflicting frames, or
    (b) the caller declares a frame that differs from the recorded one.
    Pre-frame sidecars (no ``frame_id`` keys) and absent sidecars pass —
    there is nothing recorded to conflict with.
    """
    recorded: set[str] = set()
    if mapping is not None:
        recorded = {
            row["frame_id"]
            for row in mapping
            if isinstance(row.get("frame_id"), str)
        }
    if len(recorded) > 1:
        raise FrameMismatchError(
            f"export mapping records conflicting frame ids "
            f"{sorted(recorded)}; responses elicited under different frames "
            f"cannot be merged into one benchmark — split the artifacts and "
            f"import each under its own frame."
        )
    recorded_id = next(iter(recorded), None)
    if (
        declared_frame_id is not None
        and recorded_id is not None
        and declared_frame_id != recorded_id
    ):
        raise FrameMismatchError(
            f"declared frame_id={declared_frame_id!r} but the export mapping "
            f"records frame_id={recorded_id!r}; responses elicited under one "
            f"frame cannot be imported as another — declare the recorded "
            f"frame or re-export under the declared one."
        )
    log.info(
        "survey.merge.frame_guard declared=%s recorded=%s",
        declared_frame_id,
        recorded_id,
    )


def check_question_form(
    mapping: list[dict[str, Any]] | None,
    *,
    declared_question_form: str,
) -> str | None:
    """The import-side question-form guard: call it before decoding.

    Every exporter writes ``question_form`` on each row of the mapping
    sidecar. This reads it back and raises
    :class:`QuestionFormMismatchError` when (a) the rows record conflicting
    forms, or (b) the recorded form differs from
    ``declared_question_form``, the form the responses are about to be
    decoded under.

    When nothing is recorded there is nothing to compare, and the caller
    decodes under the declared form as before: no sidecar (``mapping`` is
    ``None``; a Qualtrics export under a default frame with clean item ids
    writes none), or a sidecar whose rows carry no ``question_form`` (one
    written before the field existed). The log line records which case
    applied.

    Returns the recorded form, or ``None`` when nothing is recorded.
    """
    recorded: set[str] = set()
    if mapping is not None:
        recorded = {
            row["question_form"]
            for row in mapping
            if isinstance(row.get("question_form"), str)
        }
    if len(recorded) > 1:
        raise QuestionFormMismatchError(
            f"export mapping records conflicting question forms "
            f"{sorted(recorded)}; responses collected under different question "
            f"forms cannot be decoded together. Split the artifacts and import "
            f"each under its own question form."
        )
    recorded_form = next(iter(recorded), None)
    if recorded_form is not None and recorded_form not in ("support", "coherence"):
        raise QuestionFormMismatchError(
            f"the export mapping records an unrecognised question_form="
            f"{recorded_form!r}; expected 'support' or 'coherence'. Nothing was "
            f"decoded."
        )
    if recorded_form is not None and recorded_form != declared_question_form:
        raise QuestionFormMismatchError(
            f"the export mapping records question_form={recorded_form!r} but the "
            f"import declares question_form={declared_question_form!r}; the two "
            f"forms decode answers with opposite polarity, so nothing was decoded. "
            f"Import with question_form={recorded_form!r} "
            f"(--question-form {recorded_form})."
        )
    log.info(
        "survey.import.question_form_guard declared=%s recorded=%s sidecar=%s",
        declared_question_form,
        recorded_form,
        mapping is not None,
    )
    return recorded_form


def _build_tag_lookup(
    benchmark: Benchmark, mapping: list[dict[str, Any]] | None
) -> dict[str, str]:
    """Build ``{item.id -> sanitized_export_tag}``. Mapping sidecar
    takes precedence; fallback is :func:`sanitize_export_tag` on the
    item.id directly."""
    from .render import sanitize_export_tag

    if mapping is not None:
        out = {
            row["item_id"]: row["verdict_data_export_tag"]
            for row in mapping
            if "item_id" in row and "verdict_data_export_tag" in row
        }
        # Fill gaps with the fallback.
        for item in benchmark.items:
            if item.id not in out:
                out[item.id], _ = sanitize_export_tag(item.id)
        return out
    return {item.id: sanitize_export_tag(item.id)[0] for item in benchmark.items}
