"""Verification prompts and verdict parsing.

The framework's default verification prompt is identified by
``default-v1``. Benchmarks may override it via the ``verification_prompt``
field in their JSON schema; this module provides the type plus the
default template and parser.

The default template follows the methodology of Allen et al. (2025, NeSy
proceedings) -- repeated sampling of a verification prompt, parse the
single-token verdict, abstain when unparseable -- without quoting that
work's literal wording. The token vocabulary is ``GOOD``, ``BAD``,
``ABSTAIN`` so the parser regex is unambiguous and unambiguously distinct
from English prose continuations.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from .benchmark import VerificationPromptOverride
from .types import ParseStatus, Verdict

DEFAULT_VERIFICATION_PROMPT_ID = "default-v1"

DEFAULT_SYSTEM_PROMPT = (
    "You are evaluating whether an inference from premises to a conclusion is good, "
    "bad, or whether you should abstain.\n\n"
    "Answer with exactly one of: GOOD, BAD, ABSTAIN. No other text.\n\n"
    "GOOD means the conclusion follows from the premises in everyday reasoning.\n"
    "BAD means the premises do not support the conclusion.\n"
    "ABSTAIN means the question is ill-formed, ambiguous, or you cannot judge."
)

DEFAULT_USER_TEMPLATE = (
    "Premises: {premise_context}\n"
    "Conclusion: {conclusion_context}\n"
    "Verdict:"
)

DEFAULT_PARSE_REGEX = r"\b(GOOD|BAD|ABSTAIN)\b"

# Committed-answer cues. Models that ignore "No other text" (observed:
# claude-haiku-4.5 on the stop-sign benchmark) open with a provisional token,
# reason, and close with either ``Verdict: <TOKEN>`` (the user template ends
# with ``Verdict:``) or the bare token alone on the final line.
_VERDICT_MARKER = re.compile(r"verdict\s*[:\-]?\s*[*_`\"']*\s*$", re.IGNORECASE)
_MARKER_LOOKBEHIND = 32
_DECORATION = " \t*_`\"'.!:()[]"

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ConfidenceScale:
    """A survey confidence rating: its question and its answer labels.

    ``labels`` run from least to most confident; an answer is recorded as
    the 1-based position of its label (:meth:`value_of`).
    """

    prompt: str
    labels: tuple[str, ...]

    def value_of(self, cell: str) -> int:
        """The 1-based position of ``cell``'s label; ``ValueError`` if none matches."""
        text = cell.strip()
        for i, label in enumerate(self.labels, start=1):
            if text == label.strip():
                return i
        raise ValueError(
            f"unrecognised confidence answer {cell!r}; expected one of {list(self.labels)}"
        )


@dataclass(frozen=True)
class VerificationPrompt:
    """A verification prompt template.

    Attributes
    ----------
    id
        Stable identifier recorded in evaluation JSON
        (``endorsement_config.verification_prompt_id``) by a support run,
        the only kind that sends this prompt.
    system
        System message sent to the provider. May be empty.
    user_template
        Format string with ``{premise_context}`` and ``{conclusion_context}``
        placeholders, used to build each per-sample user prompt.
    parse_regex
        Regex applied (case-insensitively) to the model's response. The
        selected match's group 1 (see :func:`parse_verdict`: the last
        committed answer — ``Verdict:``-marked or alone on the final line —
        else the first match)
        is uppercased and interpreted as a
        :class:`Verdict` value (``GOOD`` / ``BAD`` / ``ABSTAIN``).
    survey_header
        Optional human-facing surface of this prompt's frame: the survey
        instruction text stating the same assessment norms in respondent
        voice (the support-form analogue of
        :attr:`infereval.templates.CoherenceFrame.survey_header`). It
        changes only the header; the body and labels change only through
        :attr:`survey_body` / :attr:`survey_choices`. ``None`` means no survey surface is declared.
        An explicitly passed prompt without one makes the survey renderer
        refuse. A benchmark's bound prompt without one renders the locked
        v0.9.0 (default-v1) header and logs ``survey.frame.fallback``. A
        benchmark override declares one through
        :attr:`infereval.benchmark.VerificationPromptOverride.survey_header`.
    survey_stem
        The header's own closing question line, repeated per item when an
        exporter renders the header once as an instructions page (the
        support-form analogue of
        :attr:`infereval.templates.CoherenceFrame.survey_stem`). Must be a
        verbatim trailing substring of ``survey_header`` — the stem adds
        no wording beyond the frame's reviewed surface. ``None`` means the
        instructions header mode fails loudly for this prompt.
    survey_body
        Optional per-item body template for surveys, with the same
        ``{premise_context}`` / ``{conclusion_context}`` placeholders as
        :attr:`user_template`, filled with exactly the context strings the
        model receives (same bearer order, same context builders). Lets a
        survey show each case as the model saw it. ``{premise_list}`` /
        ``{conclusion_list}`` instead list the same sentences, in the same
        order, one per line (``• Sentence.``): the model's wording in a layout
        for people. ``**text**`` is shown bold in the Qualtrics export.
        ``None`` keeps the library's bulleted premises/conclusion body.
    survey_choices
        Optional three survey answer labels, in the order good, bad,
        abstain. The importer decodes these exact labels back to verdicts.
        ``None`` keeps the library's labels
        (:data:`~infereval.survey.render.DEFAULT_VERDICT_CHOICES`).
    survey_confidence
        Optional confidence rating asked right after each verdict, on the
        same page: a :class:`ConfidenceScale`. The importer stores the
        1-based position of the chosen label in
        :attr:`~infereval.benchmark.BenchmarkItem.analyst_confidences`.
        ``None`` asks no rating.
    """

    id: str
    system: str
    user_template: str
    parse_regex: str = DEFAULT_PARSE_REGEX
    survey_header: str | None = None
    survey_stem: str | None = None
    survey_body: str | None = None
    survey_choices: tuple[str, str, str] | None = None
    survey_confidence: ConfidenceScale | None = None

    def build_user(self, premise_context: str, conclusion_context: str) -> str:
        """Return the per-sample user prompt with both contexts substituted in."""
        return self.user_template.format(
            premise_context=premise_context,
            conclusion_context=conclusion_context,
        )

    def compile_parser(self) -> re.Pattern[str]:
        """Compile :attr:`parse_regex` as a case-insensitive pattern."""
        return re.compile(self.parse_regex, re.IGNORECASE)


DEFAULT_VERIFICATION_PROMPT = VerificationPrompt(
    id=DEFAULT_VERIFICATION_PROMPT_ID,
    system=DEFAULT_SYSTEM_PROMPT,
    user_template=DEFAULT_USER_TEMPLATE,
    parse_regex=DEFAULT_PARSE_REGEX,
)


def resolve_verification_prompt(
    override: VerificationPromptOverride | None,
    *,
    override_id: str = "benchmark-override-v1",
) -> VerificationPrompt:
    """Return the default prompt, or a benchmark-supplied override.

    Each override field that is ``None`` falls back to the framework
    default:

    - :attr:`VerificationPromptOverride.system` ``None`` →
      :data:`DEFAULT_SYSTEM_PROMPT`.
    - :attr:`VerificationPromptOverride.parse_regex` ``None`` →
      :data:`DEFAULT_PARSE_REGEX`.
    - :attr:`VerificationPromptOverride.id` ``None`` → ``override_id``
      (caller-supplied fallback identifier).

    A benchmark JSON can now fully specify a custom verification prompt
    (system + user template + parse regex + identifier) without dropping
    to the Python API.
    """
    if override is None:
        return DEFAULT_VERIFICATION_PROMPT
    return VerificationPrompt(
        id=override.id or override_id,
        system=override.system if override.system is not None else DEFAULT_SYSTEM_PROMPT,
        user_template=override.template,
        parse_regex=override.parse_regex or DEFAULT_PARSE_REGEX,
        survey_header=override.survey_header,
        survey_stem=override.survey_stem,
        survey_body=override.survey_body,
        survey_choices=(
            tuple(override.survey_choices)  # type: ignore[arg-type]
            if override.survey_choices is not None
            else None
        ),
        survey_confidence=(
            ConfidenceScale(
                prompt=override.survey_confidence.prompt,
                labels=tuple(override.survey_confidence.labels),
            )
            if override.survey_confidence is not None
            else None
        ),
    )


def parse_verdict(
    text: str,
    pattern: re.Pattern[str] | None = None,
) -> tuple[Verdict, ParseStatus]:
    """Extract a :class:`Verdict` from a raw model response.

    Selection rule:

    1. A match is a *committed answer* if it is immediately preceded by an
       explicit ``Verdict:`` marker (case-insensitive, optional markdown
       emphasis), or if it stands alone (up to punctuation / emphasis) on
       the response's last non-empty line. If any committed answers exist,
       the **last** one wins — the model's answer after any reasoning.
    2. Otherwise the **first** match wins (the pre-v0.17.8 rule, unchanged
       for every response without a committed-answer cue, including every
       bare single-token response).

    Returns ``(Verdict.ABSTAIN, "unparseable")`` if no token matches:
    unparseable responses are mapped to abstain.
    """
    if pattern is None:
        pattern = DEFAULT_VERIFICATION_PROMPT.compile_parser()
    matches = list(pattern.finditer(text))
    if not matches:
        return Verdict.ABSTAIN, "unparseable"
    match = matches[0]
    stripped = text.rstrip()
    last_line_start = stripped.rfind("\n") + 1
    last_line = stripped[last_line_start:]

    def _committed(m: re.Match[str]) -> bool:
        if _VERDICT_MARKER.search(text[max(0, m.start() - _MARKER_LOOKBEHIND) : m.start()]):
            return True
        return (
            last_line_start > 0
            and m.start() >= last_line_start
            and last_line.strip(_DECORATION).upper() == m.group(1).upper()
        )

    marked = [m for m in matches if _committed(m)]
    if marked and marked[-1] is not match:
        chosen = marked[-1]
        if chosen.group(1).upper() != match.group(1).upper():
            log.debug(
                "parse_verdict: committed answer overrides first match "
                "(first=%s at %d, committed=%s at %d, response_len=%d)",
                match.group(1).upper(),
                match.start(),
                chosen.group(1).upper(),
                chosen.start(),
                len(text),
            )
        match = chosen
    token = match.group(1).upper()
    try:
        return Verdict(token.lower()), "ok"
    except ValueError:
        # Regex group didn't match a known verdict; treat as unparseable.
        return Verdict.ABSTAIN, "unparseable"


__all__ = [
    "DEFAULT_PARSE_REGEX",
    "DEFAULT_SYSTEM_PROMPT",
    "DEFAULT_USER_TEMPLATE",
    "DEFAULT_VERIFICATION_PROMPT",
    "DEFAULT_VERIFICATION_PROMPT_ID",
    "ParseStatus",
    "VerificationPrompt",
    "parse_verdict",
    "resolve_verification_prompt",
]
