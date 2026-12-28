"""Platform-agnostic rendering helpers for survey export / import.

The three per-platform generators (Qualtrics ``.qsf``, Google Forms
``.gs``, SurveyMonkey API) all consume the same rendered question text,
sanitize item ids the same way, and yield ``SurveyRespondent``-shaped
records from CSV imports. This module is the shared surface — keep the
platform-specific quirks out of here.
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

from ..context import strip_tex_math
from ..templates import THIN_COHERENCE_FRAME
from ..types import Verdict

if TYPE_CHECKING:
    from ..benchmark import Benchmark, BenchmarkItem
    from ..prompts import ConfidenceScale, VerificationPrompt
    from ..templates import CoherenceFrame

log = logging.getLogger(__name__)

#: Export-tag suffix of an item's confidence question (``f"{tag}_confidence"``).
CONFIDENCE_SUFFIX = "_confidence"

# The thin frame always declares its survey surface; assert at import time so
# the alias below can never silently become None.
assert THIN_COHERENCE_FRAME.survey_header is not None
_THIN_SURVEY_HEADER: str = THIN_COHERENCE_FRAME.survey_header


# ---- Default question template strings ------------------------------------

#: The fixed header rendered above the premises/conclusion bullet form on
#: every MC question. Wording locked at v0.9.0; future-version override
#: via a ``--template-file`` CLI flag is a v0.9.x follow-up.
DEFAULT_QUESTION_HEADER: str = (
    "Given the following premises, is the conclusion a good "
    "diagnostic inference, a bad one, or are you unable to judge?"
)

#: The default-v1 header is a single question line, so under the
#: instructions header mode it serves verbatim as its own per-item stem.
DEFAULT_QUESTION_STEM: str = DEFAULT_QUESTION_HEADER

#: Default MC choice labels rendered in each survey platform. The first
#: word (Good / Bad / Abstain) is the parse key the importer uses to
#: map back to :class:`~infereval.types.Verdict`.
DEFAULT_VERDICT_CHOICES: tuple[str, str, str] = (
    "Good — follows from premises",
    "Bad — does not follow",
    "Abstain — cannot judge",
)

#: Default prompt rendered above the optional per-item rationale field
#: (support form; wording locked at v0.9.0).
DEFAULT_RATIONALE_PROMPT: str = (
    "Optional: briefly explain why you chose that verdict "
    "(especially helpful if you abstained or rated bad)."
)

#: Coherence-form rationale prompt. The support wording leaks support-form
#: vocabulary ("abstained", "bad") onto a surface whose choices are
#: Coherent / Incoherent / Unclear; this variant speaks the coherence
#: labels' language and never mentions the internal good/bad scale.
COHERENCE_RATIONALE_PROMPT: str = (
    "Optional: briefly explain why you chose that verdict (especially "
    "helpful if you chose Unclear or found the position untenable)."
)


def rationale_prompt(question_form: str) -> str:
    """The per-item rationale prompt for ``question_form``."""
    if question_form == "coherence":
        return COHERENCE_RATIONALE_PROMPT
    return DEFAULT_RATIONALE_PROMPT

#: Default prompt for the survey's first (expertise) free-text question.
DEFAULT_EXPERTISE_PROMPT: str = (
    "Briefly describe your clinical or domain expertise relevant to "
    "these inferences — your specialty, years in practice, role, and "
    "any board certifications."
)

#: Coherence question form (v0.17.4). Asked when the benchmark is evaluated under
#: ``question_form="coherence"``, so the human analyst and the model answer the
#: SAME question. Plainly worded — the participant judges coherence directly; the
#: ``incoherent → good`` inversion lives server-side (see
#: :func:`verdict_from_choice_text`). Since the survey frame axis landed, the
#: canonical text lives on the thin frame; this constant aliases it unchanged.
COHERENCE_QUESTION_HEADER: str = _THIN_SURVEY_HEADER

#: Coherence MC choices. First word (Coherent / Incoherent / Unclear) is the parse
#: key the importer maps back to a :class:`~infereval.types.Verdict`.
COHERENCE_VERDICT_CHOICES: tuple[str, str, str] = (
    "Coherent — the position can be held without conflict",
    "Incoherent — the position is untenable",
    "Unclear — cannot judge",
)


# ---- Item-id sanitization (export-tag derivation) ------------------------

_SAFE_TAG_RE = re.compile(r"^[A-Za-z0-9_]{1,80}$")


def sanitize_export_tag(item_id: str) -> tuple[str, bool]:
    """Derive a CSV-column-safe identifier from ``item_id``.

    Returns ``(tag, was_hashed)``. When ``item_id`` matches
    ``^[A-Za-z0-9_]{1,80}$`` (the common case for benchmark item ids
    like ``"item-001"``, ``"pulm_bnp_acute_1"``, etc., once dashes are
    handled — see note), the tag is the item id unchanged and
    ``was_hashed`` is ``False``. Otherwise the tag is
    ``f"item_{sha8(item_id)}"`` and the caller should record the
    mapping in a sidecar ``mapping.json`` for traceability.

    Note: hyphens are NOT in the safe set because Qualtrics
    ``DataExportTag`` values are surfaced as CSV column headers and
    column-header readers in pandas/csv treat hyphens fine but some
    spreadsheet tools mangle them as minus signs in formulas. Using
    underscore-only keeps every downstream tool happy.

    Used by Qualtrics for ``DataExportTag``, and as the parsed-back
    identifier in Google Forms / SurveyMonkey title-prefix encoding.
    """
    if _SAFE_TAG_RE.match(item_id):
        return item_id, False
    digest = hashlib.sha256(item_id.encode("utf-8")).hexdigest()[:8]
    return f"item_{digest}", True


# ---- Implication-text rendering ------------------------------------------


def render_implication_text(benchmark: Benchmark, item: BenchmarkItem) -> str:
    """Render the prose body of a survey question for one benchmark item.

    Looks up each premise/conclusion bearer's English ``expression`` via
    :meth:`Benchmark.bearer`, strips any ``$...$`` TeX delimiters via
    :func:`~infereval.context.strip_tex_math`, and emits the
    fixed premises/conclusion bullet form documented in
    ``docs/surveys.md``.

    The header (``DEFAULT_QUESTION_HEADER``) is *not* included here —
    each platform's generator prepends it according to the platform's
    text/markdown formatting conventions.
    """
    def _bullet_lines(bearer_ids: list[str]) -> list[str]:
        lines: list[str] = []
        for bid in bearer_ids:
            text = strip_tex_math(benchmark.bearer(bid).expression).strip()
            lines.append(f"- {text}")
        return lines

    parts: list[str] = []
    parts.append("Premises:")
    parts.extend(_bullet_lines(list(item.premises)))
    parts.append("")
    parts.append("Conclusion:")
    parts.extend(_bullet_lines(list(item.conclusions)))
    return "\n".join(parts)


SURVEY_BODY_PLACEHOLDERS = ("premise_context", "conclusion_context", "premise_list", "conclusion_list")
"""Placeholders a ``survey_body`` template may use (see :func:`render_context_text`)."""

BOLD_MARKUP = re.compile(r"\*\*(.+?)\*\*")
"""``**text**`` in survey wording: bold in the Qualtrics export, plain elsewhere."""

_SENTENCE_END = re.compile(r"[.!?][\"')\]\u201d\u2019]*$")


def strip_bold(text: str) -> str:
    """Drop ``**`` bold markers, for exporters that render plain text."""
    return BOLD_MARKUP.sub(r"\1", text)


def as_sentence(text: str) -> str:
    """``text`` as a sentence: first letter capitalised, closing full stop
    added unless it already ends in ``.``, ``!`` or ``?`` (before any
    closing quote or bracket). Words are otherwise unchanged."""
    t = text.strip()
    if t and t[0].islower():
        t = t[0].upper() + t[1:]
    if t and not _SENTENCE_END.search(t):
        t += "."
    return t


def render_context_text(benchmark: Benchmark, item: BenchmarkItem, template: str) -> str:
    """Fill ``template`` with the premise/conclusion contexts the model sees.

    Uses the same bearer ordering (:func:`~infereval.endorsement._expressions_for`)
    and the benchmark's own context builders as the evaluation path, so a
    survey body rendered with the prompt's ``user_template`` shape is the
    model's stimulus character for character (canonical expressions,
    TeX stripped).

    ``{premise_list}`` / ``{conclusion_list}`` give the same sentences in the
    same order, one per line as ``• Sentence.`` (see :func:`as_sentence`),
    instead of joined into one line by the context builder. That is a layout
    for people only: the wording of each sentence is the model's, but the
    page is no longer the model's stimulus character for character.
    """
    from ..context import resolve_context_builders
    from ..endorsement import _expressions_for

    bearers = benchmark.runtime_bearers()
    premise_builder, conclusion_builder = resolve_context_builders(benchmark.context_builders)
    premise_ctx = premise_builder(
        _expressions_for(frozenset(item.premises), bearers, strip_tex=True)
    )
    conclusion_ctx = conclusion_builder(
        _expressions_for(frozenset(item.conclusions), bearers, strip_tex=True)
    )
    def _listed(ids: frozenset[str]) -> str:
        return "\n".join(
            f"\u2022 {as_sentence(e)}" for e in _expressions_for(ids, bearers, strip_tex=True)
        )

    return template.format(
        premise_context=premise_ctx,
        conclusion_context=conclusion_ctx,
        premise_list=_listed(frozenset(item.premises)),
        conclusion_list=_listed(frozenset(item.conclusions)),
    )


# ---- Support-only survey fields ---------------------------------------------

SUPPORT_ONLY_SURVEY_FIELDS: tuple[str, ...] = (
    "survey_body",
    "survey_choices",
    "survey_confidence",
)
"""Survey fields of a :class:`~infereval.prompts.VerificationPrompt` that only
the ``support`` question form implements: the case layout (with its listed
premises), the benchmark's own answer labels, and the confidence rating. The
coherence form has no counterpart: its body is the template's commit/deny
rendering, its labels are fixed by the polarity firewall, and it asks no
rating. A coherence survey therefore refuses a prompt that declares one
(:func:`check_coherence_survey`) instead of leaving it out unannounced."""


def _support_survey_prompt(
    benchmark: Benchmark, verification_prompt: VerificationPrompt | None
) -> VerificationPrompt | None:
    """The support prompt whose survey surface a support survey of
    ``benchmark`` would render, or ``None`` when it declares none.

    Resolution is the support branch's: an explicit ``verification_prompt``,
    then the benchmark's binding. A prompt without ``survey_header`` has no
    survey surface (a support survey ignores its other survey fields too).
    """
    from ..prompts import resolve_verification_prompt

    vp = (
        verification_prompt
        if verification_prompt is not None
        else resolve_verification_prompt(benchmark.verification_prompt)
    )
    return vp if vp.survey_header is not None else None


def declared_support_only_fields(
    benchmark: Benchmark, verification_prompt: VerificationPrompt | None = None
) -> list[str]:
    """The :data:`SUPPORT_ONLY_SURVEY_FIELDS` that the support prompt of
    ``benchmark`` (or the explicit ``verification_prompt``) declares, in
    that order. Empty when the prompt has no survey surface."""
    vp = _support_survey_prompt(benchmark, verification_prompt)
    if vp is None:
        return []
    return [f for f in SUPPORT_ONLY_SURVEY_FIELDS if getattr(vp, f) is not None]


def check_coherence_survey(
    benchmark: Benchmark, verification_prompt: VerificationPrompt | None = None
) -> None:
    """Refuse a coherence-form survey that would leave out declared survey fields.

    Raises ``ValueError`` when the support prompt of ``benchmark`` (or the
    explicit ``verification_prompt``) declares any of
    :data:`SUPPORT_ONLY_SURVEY_FIELDS`. Called by
    :func:`render_survey_question` for every coherence question, and by
    ``infereval survey export`` before anything is written. ``infereval
    survey import`` calls it too, unless the mapping sidecar records that
    the responses were exported under ``coherence`` (the import reads the
    benchmark's own labels and confidence rating only under ``support``).
    """
    vp = _support_survey_prompt(benchmark, verification_prompt)
    if vp is None:
        return
    declared = declared_support_only_fields(benchmark, verification_prompt)
    if declared:
        raise ValueError(
            f"verification prompt {vp.id!r} declares {', '.join(declared)}, which only "
            f"question_form='support' implements; a question_form='coherence' survey "
            f"of benchmark {benchmark.id!r} would leave "
            f"{'it' if len(declared) == 1 else 'them'} out. Use question_form='support' "
            f"for this benchmark's surveys (export and import)."
        )


def warn_support_wording_not_applied(
    benchmark: Benchmark,
    verification_prompt: VerificationPrompt | None,
    *,
    frame_id: str | None,
    platform: str,
) -> None:
    """Log one warning when a coherence export passes over declared survey wording.

    A support prompt's ``survey_header`` / ``survey_stem`` word the support
    question; a coherence survey renders its coherence frame's header
    instead. The exporters call this once per coherence export, so the
    substitution is logged once and not per item. ``frame_id`` is ``None``
    when the benchmark has no item, so no header was rendered and nothing
    is logged.
    """
    vp = _support_survey_prompt(benchmark, verification_prompt)
    if vp is None or frame_id is None:
        return
    log.warning(
        "survey.frame.support_wording_not_applied platform=%s benchmark=%s "
        "verification_prompt=%s declares survey_header for the support question "
        "form; question_form=coherence renders the header of coherence frame %s "
        "instead. Use question_form='support' to ask under the declared wording.",
        platform,
        benchmark.id,
        vp.id,
        frame_id,
    )


# ---- Question-form-aware survey question (v0.17.4) -------------------------


@dataclass(frozen=True, slots=True)
class SurveyQuestion:
    """A rendered survey question: header + body + MC choices, for one item.

    ``question_form`` records which logical question the survey asks so the
    importer applies the matching decode (see :func:`verdict_from_choice_text`).
    Humans and the model must be asked the same ``question_form`` for
    ``κ_C(model vs analyst)`` to compare like with like.
    """

    question_form: str
    header: str
    body: str
    choices: tuple[str, str, str]
    frame_id: str | None = None
    """The frame the header renders (the norm-statement axis): the
    :class:`~infereval.templates.CoherenceFrame` id under ``coherence``, the
    :class:`~infereval.prompts.VerificationPrompt` id under ``support``.
    Recorded so the export sidecar can carry it and the merger can refuse
    mixed-frame compositions — humans and the model must share question form
    AND frame for ``κ_C`` to compare like with like. ``None`` only on
    questions rendered before the frame axis existed."""
    stem: str | None = None
    """The frame's closing question line (its ``survey_stem``), for
    exporters that render the header once as a survey-level instructions
    page and repeat only this line per item. Always a verbatim trailing
    substring of ``header`` for the built-in frames (tested), so the
    instructions mode introduces no wording beyond the frame's reviewed
    surface. ``None`` when the resolved frame declares no stem, in which
    case :meth:`body_with_stem` fails loudly."""
    confidence: ConfidenceScale | None = None
    """The frame's confidence rating (its ``survey_confidence``), asked
    right after the verdict on the same page. ``None`` asks none. Only the
    Qualtrics exporter renders it; the others refuse a frame that
    declares one."""

    def full_text(self) -> str:
        """Header + blank line + body — what each platform renders per item."""
        return f"{self.header}\n\n{self.body}"

    def body_with_stem(self) -> str:
        """Body + blank line + the frame's question stem — the per-item
        text under the instructions header mode."""
        if self.stem is None:
            raise ValueError(
                f"frame {self.frame_id!r} declares no survey_stem; the "
                f"instructions header mode cannot render per-item questions "
                f"under it. Declare the header's closing question line as "
                f"survey_stem, or export with header_mode='per-question'."
            )
        return f"{self.body}\n\n{self.stem}"


def render_survey_question(
    benchmark: Benchmark,
    item: BenchmarkItem,
    *,
    question_form: str = "support",
    coherence_frame: CoherenceFrame | None = None,
    verification_prompt: VerificationPrompt | None = None,
) -> SurveyQuestion:
    """Render one item's survey question under ``question_form``.

    ``support`` reproduces the pre-v0.17.4 support surface (single-succedent
    only). ``coherence`` renders the bilateral coherence question through the
    same template registry the model uses, so the human sees the same content
    scaffolding at every arity.

    The header is the frame surface (the norm-statement axis). Resolution
    mirrors the model path: under ``coherence``, an explicit
    ``coherence_frame`` argument, then a programmatic registration, then the
    benchmark's ``coherence_frame_id``, then the thin default; under
    ``support``, an explicit ``verification_prompt``, then the benchmark's
    ``verification_prompt`` binding, then the default prompt. A resolved
    frame without a declared ``survey_header`` raises rather than silently
    eliciting humans under different wording than the recorded frame — the
    only fallback is the locked v0.9.0 support header for ``default-v1``.
    Choice labels and the importer decode are frame-independent at every
    frame (the survey side of the polarity firewall), except that a support
    prompt with a ``survey_header`` may also declare ``survey_body`` (the
    case shown through the model's own context builders) and
    ``survey_choices`` (labels in the fixed good/bad/abstain order, decoded
    by position on import, so polarity cannot flip).

    Those fields, and ``survey_confidence``, exist for the support form only.
    Under ``coherence`` a support prompt that declares one (the benchmark's
    binding, or ``verification_prompt``) raises ``ValueError``
    (:func:`check_coherence_survey`): the coherence question cannot show
    them, and leaving them out unannounced would field a different survey
    than the benchmark declares.
    """
    if question_form == "support":
        if not item.premises:
            raise ValueError(
                f"question_form='support' survey questions need at least one premise; item "
                f"{item.id!r} has none (⟨∅, Δ⟩). Use question_form='coherence'."
            )
        if len(item.conclusions) != 1:
            raise ValueError(
                f"question_form='support' survey questions are single-succedent "
                f"(|Δ|=1); item {item.id!r} has |Δ|={len(item.conclusions)}. Use "
                f"question_form='coherence'."
            )
        from ..prompts import resolve_verification_prompt

        if verification_prompt is not None:
            # An explicit prompt is an explicit frame choice: it must declare
            # its human-facing wording or the render refuses.
            if verification_prompt.survey_header is None:
                raise ValueError(
                    f"verification prompt {verification_prompt.id!r} declares "
                    f"no survey_header; a survey cannot be rendered under it "
                    f"without one (declaring the human-facing wording is part "
                    f"of the frame's identity)."
                )
            header, frame_id = verification_prompt.survey_header, verification_prompt.id
            stem = verification_prompt.survey_stem
            body_tpl, labels = verification_prompt.survey_body, verification_prompt.survey_choices
            confidence = verification_prompt.survey_confidence
        else:
            vp = resolve_verification_prompt(benchmark.verification_prompt)
            body_tpl, labels, confidence = None, None, None
            if vp.survey_header is not None:
                header, frame_id = vp.survey_header, vp.id
                stem = vp.survey_stem
                body_tpl, labels = vp.survey_body, vp.survey_choices
                confidence = vp.survey_confidence
            else:
                # Pre-frame behavior, preserved: support surveys always used
                # the locked v0.9.0 header regardless of the benchmark's
                # verification-prompt binding. frame_id records what was
                # actually shown ("default-v1" wording), and the warning makes
                # a model/survey frame misalignment visible instead of hidden.
                header, frame_id = DEFAULT_QUESTION_HEADER, "default-v1"
                stem = DEFAULT_QUESTION_STEM
                if vp.id != "default-v1":
                    log.warning(
                        "survey.frame.fallback benchmark=%s verification_prompt=%s "
                        "declares no survey_header; rendering the default-v1 survey "
                        "header — the model and survey frames differ for this item. "
                        "Declare survey_header (and optionally survey_stem) in the "
                        "benchmark's verification_prompt to ask humans the model's question.",
                        benchmark.id,
                        vp.id,
                    )
        return SurveyQuestion(
            question_form="support",
            header=header,
            body=(
                render_implication_text(benchmark, item)
                if body_tpl is None
                else render_context_text(benchmark, item, body_tpl)
            ),
            choices=labels if labels is not None else DEFAULT_VERDICT_CHOICES,
            frame_id=frame_id,
            stem=stem,
            confidence=confidence,
        )
    if question_form == "coherence":
        from ..templates import resolve_coherence_frame

        check_coherence_survey(benchmark, verification_prompt)
        frame = (
            coherence_frame
            if coherence_frame is not None
            else resolve_coherence_frame(
                benchmark.id, frame_id=benchmark.coherence_frame_id
            )
        )
        if frame.survey_header is None:
            raise ValueError(
                f"coherence frame {frame.id!r} declares no survey_header; a "
                f"survey cannot be rendered under it without one (declaring "
                f"the human-facing wording is part of the frame's identity)."
            )
        return SurveyQuestion(
            question_form="coherence",
            header=frame.survey_header,
            body=_render_coherence_body(benchmark, item),
            choices=COHERENCE_VERDICT_CHOICES,
            frame_id=frame.id,
            stem=frame.survey_stem,
        )
    raise ValueError(f"unknown question_form {question_form!r}")


def _render_coherence_body(benchmark: Benchmark, item: BenchmarkItem) -> str:
    """Render the commit/deny scaffolding via the benchmark's bound template.

    Uses the same context builders + template the model's coherence path uses,
    so the human and the model see identical scaffolding.
    """
    from ..context import resolve_context_builders
    from ..templates import VerdictRequest, arity_of, resolve_template

    premise_builder, _ = resolve_context_builders(benchmark.context_builders)
    prem = [strip_tex_math(benchmark.bearer(b).expression).strip() for b in sorted(item.premises)]
    concl = [strip_tex_math(benchmark.bearer(b).expression).strip() for b in sorted(item.conclusions)]
    req = VerdictRequest(
        arity=arity_of(sorted(item.conclusions)),
        gamma_ctx=premise_builder(prem),
        delta_ctx=tuple(concl),
        antecedent_empty=not item.premises,
    )
    return resolve_template(benchmark.id, template_id=benchmark.template_id).render(req)


def verdict_from_choice_text(
    cell: str,
    *,
    question_form: str = "support",
    choices: tuple[str, ...] | None = None,
) -> Verdict:
    """Map a chosen MC label back to a :class:`Verdict` under ``question_form``.

    ``choices`` (support form only): the frame's declared
    ``survey_choices``, in the order good, bad, abstain. A cell that equals
    one of them exactly decodes by position; anything else falls back to
    the first-word rule below. Passing ``choices`` with
    ``question_form="coherence"`` raises ``ValueError``: coherence answers
    are decoded from the library's own labels only, and ignoring the
    argument could read a support label that begins with "Coherent" or
    "Incoherent" with the opposite polarity.

    ``support``: ``Good → good``, ``Bad → bad``, ``Abstain → abstain``.
    ``coherence``: the server-side inversion — ``Incoherent → good``,
    ``Coherent → bad``, ``Unclear → abstain`` — so imported ``analyst_verdicts``
    are on the identical good/bad/abstain scale as the model's :math:`E_M`.
    """
    if choices is not None and question_form == "coherence":
        raise ValueError(
            "choices are a support prompt's survey_choices; question_form='coherence' "
            "decodes only the library's Coherent / Incoherent / Unclear labels. Decode "
            "with question_form='support', or pass no choices."
        )
    if choices is not None and question_form == "support":
        for label, verdict in zip(choices, (Verdict.GOOD, Verdict.BAD, Verdict.ABSTAIN),
                                  strict=True):
            if cell.strip() == label.strip():
                return verdict
    first = cell.strip().split()[0].lower() if cell.strip() else ""
    if question_form == "coherence":
        mapping = {
            "incoherent": Verdict.GOOD,
            "coherent": Verdict.BAD,
            "unclear": Verdict.ABSTAIN,
        }
    elif question_form == "support":
        mapping = {
            "good": Verdict.GOOD,
            "bad": Verdict.BAD,
            "abstain": Verdict.ABSTAIN,
        }
    else:
        raise ValueError(f"unknown question_form {question_form!r}")
    if first not in mapping:
        raise ValueError(
            f"unrecognised verdict choice text {cell!r} for "
            f"question_form={question_form!r}; expected a cell beginning with one "
            f"of {sorted(m.capitalize() for m in mapping)}."
        )
    return mapping[first]


# ---- Respondent shape (shared by all three platforms' CSV importers) -----


@dataclass(frozen=True, slots=True)
class SurveyRespondent:
    """One respondent's verdicts as parsed from a platform CSV export.

    The three platform-specific CSV parsers
    (:func:`~infereval.survey.qualtrics_csv.parse_qualtrics_csv`,
    :func:`~infereval.survey.google_forms_csv.parse_google_forms_csv`,
    :func:`~infereval.survey.surveymonkey_csv.parse_surveymonkey_csv`)
    all return ``list[SurveyRespondent]``. The shared
    :func:`~infereval.survey.qualtrics_csv.merge_respondents` then
    extends a :class:`~infereval.benchmark.Benchmark` with one new
    analyst column per respondent.
    """

    response_id: str
    """Platform-issued respondent identifier. Used as the suffix of the
    new analyst id (e.g. ``f"clinician-{response_id}"``). Stable +
    opaque + unique per the platform's contract."""

    started_at: datetime | None
    """When the respondent started the survey. ``None`` if the platform
    CSV doesn't carry a start timestamp."""

    finished: bool
    """Whether the respondent submitted a finished response (as opposed
    to abandoning partway through). Drives ``require_complete=True``
    rejection in the merger."""

    expertise: str | None
    """The free-text expertise blurb the respondent typed in the
    survey's first block. Lands in
    :attr:`AnalystModel.expertise_description` on the merged
    benchmark. ``None`` if the respondent skipped it."""

    verdicts: dict[str, Verdict] = field(default_factory=dict)
    """Map ``{sanitized_export_tag -> Verdict}``. The tag matches what
    :func:`sanitize_export_tag` returned at export time, so the merger
    can look each item.id up unambiguously."""

    rationales: dict[str, str | None] = field(default_factory=dict)
    """Map ``{sanitized_export_tag -> rationale-or-None}``. A missing
    key means the importer didn't see a rationale column for that
    item; an explicit ``None`` means the column existed but the
    respondent left it blank."""

    confidences: dict[str, int] = field(default_factory=dict)
    """Map ``{sanitized_export_tag -> confidence}``: the 1-based position
    of the chosen confidence label (see
    :class:`~infereval.prompts.ConfidenceScale`). A missing key means no
    rating was given or asked on that item."""

    duration_seconds: float | None = None
    """Time the respondent took, from the platform export (Qualtrics
    ``Duration (in seconds)``); ``None`` when absent. For a speeding rule."""

    check_answers: dict[str, str | None] = field(default_factory=dict)
    """Map ``{attention-check id -> chosen label or None}`` (``check_<id>``
    columns)."""

    repeat_verdicts: dict[str, Verdict] = field(default_factory=dict)
    """Map ``{sanitized_export_tag -> Verdict}`` for items shown a second
    time (``repeat_<tag>`` columns). Never merged as verdicts."""

    repeat_confidences: dict[str, int] = field(default_factory=dict)
    """Confidence ratings on the second showing, as :attr:`confidences`."""
