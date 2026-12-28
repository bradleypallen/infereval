# Surveys

`infereval survey {export, import}` is the asynchronous-recruitment surface: it lets you turn a benchmark into a Qualtrics, Google Forms, or SurveyMonkey survey link, send that link to a clinician (or any domain expert), and merge the responses back into the benchmark as a new analyst column — fully validated against the same `Benchmark` schema everything else in the framework consumes.

Three platforms are supported. The shape you get is essentially the same on all three; the only difference is the auth model and a single randomization caveat on Google Forms.

| Platform | Export artifact | Auth needed | Randomization | Import format |
|---|---|---|---|---|
| **Qualtrics** | `.qsf` file (offline, you upload via the Qualtrics UI) | none | full, native | CSV download (Use choice text) |
| **Google Forms** | `.gs` Apps Script file (you paste into script.google.com) | none | **no-op** (whole-form-only API; see below) | CSV from the form's linked Sheet |
| **SurveyMonkey** | live `POST /v3/surveys` API call | `SURVEYMONKEY_ACCESS_TOKEN` env var | full, native | CSV download |

## The shared survey shape

Every export — regardless of platform — produces a survey with:

1. **A free-text expertise question at position 0** (not randomized). The prompt is:

   > Briefly describe your clinical or domain expertise relevant to these inferences — your specialty, years in practice, role, and any board certifications.

   The respondent's answer lands on a new `Analyst.expertise_description` field at import time.

2. **One multiple-choice question per benchmark item**, force-response, with three choices:

   - **Good** — follows from premises
   - **Bad** — does not follow
   - **Abstain** — cannot judge

   The question body is the implication rendered as a premises/conclusion bullet form (TeX-stripped):

   > **Item 7 of 29**
   >
   > Given the following premises, is the conclusion a good diagnostic inference, a bad one, or are you unable to judge?
   >
   > **Premises:**
   > - the patient has acute dyspnea
   > - the patient has bilateral pulmonary infiltrates on imaging
   >
   > **Conclusion:**
   > - the patient has cardiogenic pulmonary edema

3. **An optional free-text rationale** following each MC (default on; disable with `--no-include-rationales`). The prompt is:

   > Optional: briefly explain why you chose that verdict (especially helpful if you abstained or rated bad).

   Rationales land in `BenchmarkItem.analyst_rationales[j]` (existing schema; positionally aligned to `analyst_verdicts`).

4. **Items randomized per respondent** (default on; disable with `--no-randomize-items`). The expertise question stays at position 0 even under randomization. See the Google Forms caveat below.

## Question form (`--question-form`)

A survey must ask the **same** logical question the model is evaluated under, or `κ_C(model vs analyst)` compares two different judgments. Both `infereval survey export` and `infereval survey import` take `--question-form {support,coherence}` (default `support`).

- **`support`** (the default) — the classic single-succedent question: *"Given these premises, is the conclusion a good diagnostic inference, a bad one, or are you unable to judge?"* Choices are Good / Bad / Abstain. Defined only for `|Δ|=1` items.
- **`coherence`** — the bilateral question, rendered through the *same* template the model uses (so the human sees the same content scaffolding), defined for every arity: *"Could this whole position be held at once without conflict, or is it untenable?"* Choices are **Coherent / Incoherent / Unclear**. On import the answer is decoded with the server-side polarity inversion — **Incoherent → good, Coherent → bad, Unclear → abstain** — so imported `analyst_verdicts` sit on the identical good/bad/abstain scale as the model's `E_M`.

**Export and import must use the same `--question-form`.** Whatever `question_form` you evaluate the model under (`EndorsementConfig.question_form`), export the human survey under the same one:

```sh
infereval survey export benchmark.json -o survey.qsf --question-form coherence
# … collect responses …
infereval survey import benchmark.json -r responses.csv -o benchmark_with_analysts.json --question-form coherence
```

`survey import` checks this where the export left a record. Every exporter writes the question form on each row of the mapping sidecar (see *The `mapping.json` sidecar* below). When the import reads a sidecar that records a question form, it compares that form with `--question-form` before it decodes any answer. On a mismatch it stops with an error and exit code 2 and writes nothing, and it does the same when the rows record two different forms. When no form is recorded, nothing is compared and the answers are decoded under `--question-form`: that is the case when the import reads no sidecar, and when the sidecar's rows carry no `question_form`, as in a sidecar written before the field existed.

## Survey frames

The question form fixes *which* logical question the survey asks; the **frame** fixes *under which stated norms* it is asked. On the model side the frame is the system prompt (a [`CoherenceFrame`](api.md#infereval.templates) under `coherence`, a `VerificationPrompt` under `support`); on the survey side, the frame's human-facing surface is its **`survey_header`** — the instruction text rendered above each item's body, stating the same assessment norms in respondent voice.

The header is the *only* thing a frame controls on a survey. Choice labels (Good / Bad / Abstain, Coherent / Incoherent / Unclear) and the importer's decode — including the coherence polarity inversion — stay library-controlled at every frame, exactly as the question line, labels, and parse regex do on the model side. This is the survey side of the polarity firewall: no frame can silently invert verdicts on either elicitation surface.

### Resolution order

`render_survey_question` resolves the frame by mirroring the model path:

- **`coherence`** — an explicit `coherence_frame=` argument, then a programmatic `register_coherence_frame(benchmark_id, …)` binding, then the benchmark's declared `coherence_frame_id`, then the thin default (`thin-v1`). All three built-in frames (`thin-v1`, `defeasible-coherence-explicit-v1`, `defeasible-coherence-underdet-v1`) ship authored headers.
- **`support`** — an explicit `verification_prompt=` argument, then the benchmark's `verification_prompt` binding (its `survey_header` / `survey_stem`, when the benchmark JSON declares them), then the default prompt (`default-v1`).

The resolved frame's id is recorded on the rendered question as `SurveyQuestion.frame_id`, so exports can carry it as provenance and imports can refuse mixed-frame compositions.

### Fail-loud, with one documented fallback

A resolved frame that declares **no** `survey_header` raises `ValueError` rather than silently eliciting humans under different wording than the frame the evaluation records — declaring the human-facing wording is part of the frame's identity. This applies to any coherence frame without a header and to any *explicitly passed* verification prompt without one.

The single deliberate exception: a **benchmark-bound** support prompt without a header (a `verification_prompt` override in the benchmark JSON that leaves out `survey_header`) falls back to the locked v0.9.0 default header. This preserves every pre-frame support survey byte-for-byte — support surveys have always shown the default wording regardless of the benchmark's verification-prompt binding. The fallback is honest and loud: `frame_id` records `"default-v1"` (what was actually shown, not the benchmark's binding), and a `survey.frame.fallback` warning is logged naming the benchmark and the bound prompt id, so the model/survey frame misalignment is visible in the run logs instead of hidden. To remove it, declare the wording in the benchmark: `"verification_prompt": {…, "survey_header": "<the prompt's norms in respondent voice, ending in the question>", "survey_stem": "<that closing question>"}` (see [Authoring benchmarks](authoring_benchmarks.md)). The stem must be a verbatim trailing substring of the header. The export then records the override's `id` as `frame_id` and writes the mapping sidecar.

### Case text and answer labels

A support prompt that declares a `survey_header` can also set how each case and its answers appear:

```json
"verification_prompt": {
  "template": "Premises: {premise_context}\nConclusion: {conclusion_context}\nVerdict:",
  "survey_header": "…", "survey_stem": "…",
  "survey_body": "Premises: {premise_context}\nConclusion: {conclusion_context}",
  "survey_choices": ["Good", "Bad", "Can't tell"]
}
```

- **`survey_body`** is filled with exactly the premise and conclusion text the model receives: the same bearer order and the benchmark's own context builders. With the prompt's template minus its answer line, each case reads as the model saw it. Without it, the case is shown as the bulleted premises/conclusion list.
  - `{premise_list}` / `{conclusion_list}` give the same sentences in the same order, one per line as `• Sentence.` (first letter capitalised, a full stop added if missing), for a layout that reads better than the builder's one-line join. The words are the model's; the layout is not, so record it as a difference between the human and model conditions.
  - `**text**` in any survey wording (header, body, consent, practice, background) is shown bold in the Qualtrics export; Google Forms and SurveyMonkey show it as plain text.
- **`survey_choices`** are three labels in the order good, bad, abstain. `survey import` decodes these exact labels by position (so the polarity cannot flip), then falls back to the usual first-word rule. Without it, the library labels are used.

Both only change what respondents see; the model's prompt is unaffected.

Both belong to the `support` form, as does the confidence rating below: a `coherence` survey implements none of `survey_body`, `survey_choices` and `survey_confidence`. When a prompt with a `survey_header` declares any of them, `survey export --question-form coherence` stops with an error that names the fields and exit code 2, before anything is written. `survey import --question-form coherence` stops in the same way, with one exception: when the mapping sidecar records that the responses were exported under `coherence`, as an export made before v0.17.13 can, the answers are decoded as coherence answers and one `survey.import.support_fields_not_applied` warning is logged. Without that record the import is refused, and such responses have to be imported with the version that exported them. The prompt's `survey_header` and `survey_stem` are not refused: a coherence survey shows its coherence frame's header (see [Resolution order](#resolution-order)), and the export logs one `survey.frame.support_wording_not_applied` warning.

### Confidence rating

A support prompt with a `survey_header` can also ask for a confidence rating after each verdict:

```json
"survey_confidence": {
  "prompt": "How confident are you in that answer?",
  "labels": ["1 Not at all", "2 Slightly", "3 Fairly", "4 Very"]
}
```

- **Export (Qualtrics only).** A force-response question with these labels follows every verdict on the same page, practice items included, exported as `<tag>_confidence`. The mapping sidecar records each item's `confidence_data_export_tag`. Google Forms and SurveyMonkey exports refuse a prompt that declares one.
- **Labels.** At least two distinct labels, least confident first.
- **Import.** `survey import` reads each rating as the 1-based position of its label and stores it in the merged benchmark's `analyst_confidences`, aligned with `analyst_verdicts`. An unknown label is an error. Analysts without a rating (earlier analysts, or a blank cell) get `null`.
- **Hash.** Benchmarks without ratings keep their canonical hash: `analyst_confidences` is omitted when unset.
- **Question form.** `support` only. A `coherence` export of a benchmark whose prompt declares a rating is refused, and so is a `coherence` import, with the one exception described under [Case text and answer labels](#case-text-and-answer-labels).

The rating is never shown to the model and does not enter any agreement statistic.

### Frames and `κ_C`

The rule above — *"a survey must ask the **same** logical question the model is evaluated under, or `κ_C(model vs analyst)` compares two different judgments"* — extends to the frame axis: model and human elicitation must share the question form **and** the frame. The frame-anchoring captures showed the stated norms are the variable that decides how the coherence question behaves, so a model evaluated under an anchored frame but compared against humans surveyed under the thin header (or vice versa) is a cross-instrument comparison, not an agreement measurement. Whatever frame the model is evaluated under (`coherence_frame_id` / `verification_prompt`), export the human survey under the same one, and check `frame_id` at import time.

## Qualtrics

### Export

```sh
infereval survey export examples/pulmonary_edema/benchmark.json \
    -o recruit.qsf
# Default --platform qualtrics
```

This writes a `.qsf` file. To publish:

1. Log in to Qualtrics → **Projects → Create new project → From a file → Import Qualtrics Survey Format**.
2. Select the `.qsf`.
3. Distribute via **Anonymous Link** (or whatever distribution channel you prefer).

### Recruiting through Prolific

Pass the study's completion code (from the Prolific study page) to add the Prolific hand-off:

```sh
infereval survey export examples/pulmonary_edema/benchmark.json \
    -o recruit.qsf --prolific-completion-code C1A2B3C4
```

The `.qsf` then:

- opens its Survey Flow with an **Embedded Data** element that captures `PROLIFIC_PID`, `STUDY_ID` and `SESSION_ID` from the survey link;
- ends with **Redirect to a URL**: `https://app.prolific.com/submissions/complete?cc=C1A2B3C4`.

In Prolific, set the study URL to the Qualtrics anonymous link with Prolific's URL parameters appended:

```
https://<your-org>.qualtrics.com/jfe/form/SV_...?PROLIFIC_PID={{%PROLIFIC_PID%}}&STUDY_ID={{%STUDY_ID%}}&SESSION_ID={{%SESSION_ID%}}
```

Preview the survey from Prolific once before publishing, and check that the three fields appear in a test response and that the end page lands on Prolific. The importer skips the three columns: they are never parsed as verdicts or copied into the benchmark, and the new analyst ids stay the Qualtrics `ResponseId`. Reconcile approvals and payment against the Qualtrics export, which keeps the Prolific ids.

### Consent page and practice items

Two optional JSON files add the pages a study usually needs around the items. Their wording is the study's own (normally the text approved by the ethics committee), so infereval never supplies it.

```sh
infereval survey export benchmark.json -o recruit.qsf \
    --consent consent.json --practice practice.json \
    --prolific-completion-code C1A2B3C4 --prolific-no-consent-code NOCONS12
```

`consent.json`:

```json
{
  "information": "How do people judge everyday reasoning? ...",
  "statements": ["I am 18 or older.", "I take part voluntarily ..."],
  "agree": "I agree to take part",
  "decline": "I do not wish to take part"
}
```

The consent page is the survey's first block: the information text, one tick box per statement, then the agree/decline choice (required). A **Branch** right after it ends the survey for anyone who declines or leaves a statement unticked, so they never see an item. That ending overrides the Prolific completion redirect, so someone who declines never gets the completion code. With `--prolific-no-consent-code` they are sent back to Prolific with that code instead; set it up in Prolific as a code that asks the participant to return the study. Without it they see Qualtrics's default end message. `agree` and `decline` default to the strings shown.

`practice.json`:

```json
{
  "intro": "First, three practice questions ...",
  "items": [
    {"id": "kettle", "premises": ["Sam fills a kettle ..."], "conclusion": "The water in the kettle will be hot"}
  ],
  "outro": "That is the end of the practice ..."
}
```

Practice items come after the instructions (and the expertise question), outside randomization, one per page, with optional intro and outro pages and no feedback. They go through the same renderer, question form and frame as the benchmark items, so they look exactly like the real task. Answers are exported as `practice_<id>`.

The importer skips the `consent`, `consent_*` and `practice_*` columns (and the `check_*` and `repeat_*` columns below), and drops rows that have a consent answer but no verdicts (people who did not consent). With either option, a benchmark item whose export tag takes one of those forms is refused at export.

As with the Prolific hand-off, preview the survey in Qualtrics before publishing: decline once and leave one statement unticked once to check both end the survey, then agree once and check the practice pages appear before the items.

### Background question

By default the survey opens with a free-text question asking for the respondent's expertise. For a study that wants one closed question instead, give its wording in a JSON file:

```sh
infereval survey export benchmark.json -o recruit.qsf --background background.json
```

`background.json`:

```json
{
  "prompt": "Have you had any formal training in logic or philosophy?",
  "choices": ["None", "Some", "A degree"]
}
```

The question replaces the free-text one in the same place (after the instructions, before any practice item). It is single choice with an answer required, and is exported under the same `expertise` tag, so the importer stores the chosen label as each new analyst's `expertise_description`. It cannot be combined with `--expertise-prompt`. Qualtrics only.

### Attention checks and repeated items

A third JSON file adds quality checks that use only each respondent's own answers. Agreement with a model is never used, since excluding people for disagreeing with the models would build the models into the human reference.

```sh
infereval survey export benchmark.json -o recruit.qsf --quality-checks quality.json
```

`quality.json`:

```json
{
  "attention_checks": [
    {"id": "ac1", "text": "This is an attention check. Please choose Bad.", "answer": "Bad"}
  ],
  "repeats": ["item_017", "item_042"]
}
```

- **Attention checks** are instructed-response pages, exported as `check_<id>`. Each one shows `text` with the items' own answer labels, followed by the confidence and rationale questions when the items have them, so it looks like an item. `answer` must be one of the labels. The checks are randomized among the items; without `--randomize-items` they are evenly spaced instead.
- **Repeats** show the listed items a second time, exactly as before, exported as `repeat_<tag>`. They come after all the items, in a second random order, so a repeat is never next to its first showing.

Neither appears in the mapping sidecar, and the importer never reads them as verdicts. With the option, an item whose export tag starts with `check_` or `repeat_` is refused.

To get the report, import with the same file:

```sh
infereval survey import benchmark.json -r responses.csv -o merged.json \
    --quality-checks quality.json
```

This writes `merged.quality.json` with one row per respondent:
- each attention check's chosen and expected label, and how many were passed;
- each repeated item's verdict and confidence on both showings, and how many verdicts matched;
- `Duration (in seconds)`, for a speeding rule.

The summary gives the number who failed any check, the overall repeat agreement and the median duration.

The report excludes no one. Apply the study's pre-registered rule, then import again with `--exclude-respondent ID` for each person to leave out (repeatable; an unknown id is an error).

### Rotated subset (incomplete design)

With many items, each respondent can rate a core set everyone sees plus a rotated share of the rest. A fourth JSON file declares it:

```sh
infereval survey export benchmark.json -o recruit.qsf --assignment assignment.json
```

`assignment.json`:

```json
{
  "core": ["item_001", "item_002"],
  "rotated_per_respondent": 100
}
```

Every item not in `core` is rotated. The survey flow is an outer randomizer that shows two groups in a counterbalanced order (Qualtrics' *evenly present*, so half the respondents get each order):

- **Core items:** every core item, in random order.
- **Rotated items:** `rotated_per_respondent` of the others, evenly presented, so across respondents every rotated item is shown about equally often. With `n` respondents each rotated item gets about `n × rotated_per_respondent / (number of rotated items)` ratings.

Attention checks alternate between the two groups, starting with the core. In the core they are randomized among the items; in the rotated group they follow the subset, because a subset randomizer cannot guarantee a check is chosen. Repeated items must be core items, so everyone has seen them; others are refused. The option needs randomized items.

Import with the same file:

```sh
infereval survey import benchmark.json -r responses.csv -o merged.json --assignment assignment.json
```

An item a respondent was not shown is recorded as `null` in `analyst_verdicts` (not rated), never `abstain`, so it cannot be confused with a "Can't tell". With `--require-complete` (the default) each respondent must have every core item and exactly `rotated_per_respondent` rotated ones. The import prints the minimum, maximum and mean number of new ratings per rotated item.

Downstream, an unrated cell is not a vote. Consensus counts only the analysts who rated an item. Per-analyst coverage is over the items that analyst rated. An analyst used as the reference reads `abstain` on an item they did not rate, so it is left out. Fleiss' κ*, which needs every analyst on every item, covers only the items all the analysts rated, which in a rotated survey is the core.

If you tick *Export viewing order data for randomized surveys* in Qualtrics, the `FL_<n>_DO` columns it adds are skipped.

### Import

After collecting responses, export the CSV from Qualtrics:

1. **Data & Analysis → Export → CSV → Use choice text** (this is important — numeric export breaks the importer).
2. Keep the default "Include the first three header rows" setting.

Then:

```sh
infereval survey import examples/pulmonary_edema/benchmark.json \
    -r qualtrics-responses.csv \
    -o examples/pulmonary_edema/benchmark-with-clinicians.json
```

The output is a new benchmark with one new analyst column per respondent. Default require-complete mode rejects any respondent who didn't finish or whose verdicts don't cover all items; pass `--allow-partial` to merge partials (missing verdicts become `ABSTAIN`, or not rated with `--assignment`).

## Google Forms

### Export

```sh
infereval survey export examples/pulmonary_edema/benchmark.json \
    -o recruit.gs \
    --platform google_forms
```

This writes a `.gs` Apps Script file. To publish:

1. Open <https://script.google.com> → **New Project**.
2. Paste the `.gs` contents into `Code.gs`, replacing the placeholder.
3. Click **Run → createForm** and authorize when prompted (one-time Google consent for your own account).
4. Read the form's published URL from the execution log (View → Logs).

> **Randomization caveat.** Google Forms' `FormApp.setShuffleQuestions` is *whole-form* — it would shuffle the expertise question too, which we want to keep first. There's no per-section randomization API. So `--randomize-items` is a no-op on this platform: the questions emit in canonical order, and a warning appears at export time. If item-order randomization is critical to your study, use Qualtrics or SurveyMonkey instead.

### Import

After collecting responses:

1. In the form's responses tab, click **View in Sheets** to open the linked Google Sheet.
2. **File → Download → CSV**.

Then:

```sh
infereval survey import examples/pulmonary_edema/benchmark.json \
    -r google-forms-responses.csv \
    -o examples/pulmonary_edema/benchmark-with-clinicians.json \
    --platform google_forms \
    --mapping recruit.gs.mapping.json
```

The export wrote `recruit.gs.mapping.json` beside `recruit.gs`. A Google Forms import needs it to match the form's columns to the benchmark's items, and it is not found by itself unless it sits beside the responses file under that file's name (see *The `mapping.json` sidecar* below).

## SurveyMonkey

SurveyMonkey doesn't have an offline survey-definition format the UI can import; the only programmatic path is the v3 REST API. This means **`infereval survey export --platform surveymonkey` makes a live API call** and requires an access token.

### Getting an access token

1. Sign in at <https://developer.surveymonkey.com>.
2. **My Apps → Create app** (or use an existing app).
3. **Settings → Access Token** — copy the bearer token.
4. Export it:

   ```sh
   export SURVEYMONKEY_ACCESS_TOKEN='<paste>'
   ```

   Or pass it inline via `--surveymonkey-token`.

### Export

```sh
infereval survey export examples/pulmonary_edema/benchmark.json \
    -o surveymonkey-response.json \
    --platform surveymonkey
```

The output file contains the full `POST /v3/surveys` response (survey id, edit URL, share URL). The CLI also echoes the URLs to stdout. Open the edit URL in your browser, click **Collect responses**, and distribute via the SurveyMonkey distribution UI.

EU customers can override the API base URL:

```sh
infereval survey export … \
    --platform surveymonkey \
    --surveymonkey-base-url https://eu-api.surveymonkey.com/v3
```

### Import

Export the CSV from SurveyMonkey: **Analyze Results → Export → Original View, CSV format, Use choice text**. Then:

```sh
infereval survey import examples/pulmonary_edema/benchmark.json \
    -r surveymonkey-responses.csv \
    -o examples/pulmonary_edema/benchmark-with-clinicians.json \
    --platform surveymonkey \
    --mapping surveymonkey-response.json.mapping.json
```

As with Google Forms, the import needs the sidecar the export wrote beside its output file.

## Multi-respondent batching

The default behaviour on `infereval survey import` is **all respondents at once** — one CSV with N rows becomes one output benchmark with `m_old + N` analyst columns. The merger:

- Synthesizes each new analyst's id as `f"clinician-{response_id}"` (override the prefix via `--analyst-id-prefix`).
- Threads each respondent's expertise prose into `Analyst.expertise_description`.
- Appends verdicts to `BenchmarkItem.analyst_verdicts` in stable order (one append per respondent, positional with the new analyst order).
- Expands `BenchmarkItem.analyst_rationales` from `None` to a populated `list[str]` when any respondent provided a rationale — pre-existing analysts get the empty-string `""` sentinel (the existing model semantics for "this analyst gave a verdict but recorded no reason").

To filter to a single respondent (useful for piloting), pass `--respondent <ResponseId>`.

## The `mapping.json` sidecar

When any benchmark item id contains characters outside `[A-Za-z0-9_]` (hyphens, slashes, spaces, …), the exporter hashes the id into a `sha8` prefix and writes a sidecar `mapping.json` next to the exported artifact, named after it (`recruit.qsf.mapping.json` for `recruit.qsf`). The importer reads the sidecar you name with `--mapping`. Without the option it looks next to the responses CSV for a file named after the CSV (`responses.csv.mapping.json` for `responses.csv`), so copy the sidecar there under that name or pass `--mapping`.

For benchmarks with clean ids (the common case: `c1`, `pulm_001`, …), a Qualtrics export under a default frame (`default-v1` or `thin-v1`) and the default header mode writes no sidecar, and `--mapping` is unnecessary. Google Forms and SurveyMonkey exports always write one.

Each row of the sidecar also records the `question_form` the item was exported under. `survey import` reads it before decoding any answer: it refuses to import under another question form (see *Question form* above), and it decides by it whether a `coherence` import of a benchmark with support-only survey fields can go ahead (see [Case text and answer labels](#case-text-and-answer-labels)). A sidecar the import does not read is not checked.

## Schema impact

Only one additive field is added in v0.9.0: `AnalystModel.expertise_description: str | None = None`. Pre-v0.9.0 benchmarks validate unchanged. The shared rationale field (`BenchmarkItem.analyst_rationales: list[str] | None`) was already in the schema — the merger just populates it when respondents write rationales.

## Downstream pipeline interop

The merged benchmark is a regular `Benchmark` JSON file. After import, run any of:

- `infereval describe …` — see the new analyst column count.
- `infereval metrics …` against an evaluation — `κ_F*` recomputes over the expanded analyst pool.
- `infereval report …` — section 2 reflects the new `κ_F*` and the report's analyst tally counts the recruited clinicians.

Nothing downstream changes; only the benchmark's `m` is larger.
