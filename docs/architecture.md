# Architecture

A single dataflow diagram for the whole framework, plus a brief tour of
each component. The narrative version is in [Concepts](concepts.md);
this page is for readers who want to see the wiring at a glance.

## Dataflow

```mermaid
flowchart TB
    subgraph ANALYST["Analyst inputs"]
        A1["bearers B<br/>expression δ : B → L<br/>context builders ctx_Γ, ctx_Δ"]
        A2["items I_i = ⟨Γ_i, Δ_i⟩<br/>analyst verdicts V_i<br/>tags · rsr_target · factor_levels<br/>construction_metadata · analyst_rationales"]
    end

    A1 --> BENCH["benchmark.json (β)"]
    A2 --> BENCH

    BENCH -->|infereval validate| VAL["schema check"]
    BENCH -->|infereval describe| DESC["bearer dictionary, panel<br/>summary, tag freq, κ_F*(β),<br/>factor cells, provenance,<br/>verdict-by-tag-group cross-tab"]

    BENCH --> EVAL["infereval evaluate"]
    M["LLM under evaluation M"] -.->|"endorsement E_M (good/bad/abstain),<br/>majority-vote over n_samples"| EVAL
    EVAL --> ETA["evaluation.json (η)<br/>η = {(I_i, V_i, E_M(I_i))}"]
    EVAL --> LOG["run.jsonl<br/>per-sample audit log"]

    ETA --> METRICS["infereval metrics"]
    ETA --> STRUCT["infereval structure"]
    ETA --> MODEL["infereval model"]
    BENCH --> SWEEP["infereval sweep<br/>one evaluation of M per swept value"]
    M -.-> SWEEP

    METRICS --> MET_OUT["cov · κ_C · κ_F · κ_F*<br/>by-tag · by-rsr-target"]
    STRUCT --> STR_OUT["containment closure<br/>RSR role consistency<br/>base-case stability<br/>thin-margin agreement"]
    MODEL --> MOD_OUT["per-factor Wald<br/>per-level coefficients<br/>pseudo-R²"]
    SWEEP --> SWP_OUT["sweep-summary.json<br/>κ_C range across swept parameter<br/>stability verdict"]

    CLAIMS["claims.json<br/>mastery_sense · scope · constitution<br/>carving · competing_explanations · reliability"] --> REPORT
    ETA --> REPORT
    BENCH --> REPORT
    STR_OUT --> REPORT
    MOD_OUT --> REPORT
    SWP_OUT --> REPORT
    REPORT["infereval report"] --> RENDER["construct-validity report (Markdown)<br/>deterministic verdict, three labels"]
```

## Layer-by-layer tour

### Layer 1 — analyst inputs

Everything the framework consumes is **analyst-supplied**:

- **Bearers `B`**, an expression function `δ : B → L`, and context-construction
  functions `ctx_Γ`, `ctx_Δ`. Together they determine how implications get
  presented to the model. See [Concepts](concepts.md).
- **Items**, each a single-bearer-succedent implication `⟨Γ_i, {ψ_i}⟩`
  paired with a verdict tuple `V_i = (v_{i,1}, …, v_{i,m})` from the
  analyst panel. Optional richer metadata — tags, `rsr_target`,
  `factor_levels`, `construction_metadata`, `analyst_rationales` — feeds
  the construct-validity layer.

### Layer 2 — the benchmark `β`

`benchmark.json` packages the analyst inputs as a Pydantic-validated
artifact. Two entry points without ever calling a model:

- **`infereval validate`** — schema + cross-field validation. Pure check.
- **`infereval describe`** — comprehensive inspector: bearer dictionary,
  per-analyst verdict distribution, `κ_F*(β)` baseline (when defined),
  tag frequency, factorial-design coverage, paraphrase-variant count,
  per-panel summaries, construction-provenance roll-up, and the
  verdict-by-tag-group cross-tab. Run it first on any new benchmark.

### Layer 3 — evaluate `M` on `β`

**`infereval evaluate`** drives the model `M` through every item,
sampling `n_samples` verdicts via a verification prompt and computing
`E_M` by majority vote (tie-break configurable; default `abstain`).
Outputs:

- **`η`** (`evaluation.json`) — the evaluation artifact: the benchmark's
  items plus `M`'s verdicts, with a tamper-evident `benchmark_hash` for
  integrity.
- **`run.jsonl`** — per-sample audit log: prompt hash, raw response,
  parsed verdict, usage, timing, finish reason, reasoning tokens. One
  event per provider call.

### Layer 4 — the four analytical commands

`metrics`, `structure` and `model` take `η` (and usually `β`). `sweep`
takes `β` and a provider and runs its own evaluations, one per swept
value. Each addresses a distinct construct-validity axis. `structure`
and `model` (each with `-o`) and `sweep` write JSON files that the report
(layer 5) reads.
`metrics` prints text, Markdown or JSON (`--format`); the report does not
read its output and computes the agreement metrics itself.

| Command | Question it answers | Output |
|---|---|---|
| `infereval metrics` | How well does `M` agree with the analysts? | `cov`, `κ_C`, `κ_F`, `κ_F*` + by-tag / by-rsr-target decompositions |
| `infereval structure` | Does the derived frame ⟨B, I_M⟩ exhibit the structural properties the inferentialist framework treats as constitutive of mastery? | Containment closure, RSR role consistency, base-case stability, thin-margin agreement; per-item anomaly list |
| `infereval model` | Which declared `factors` actually differentiate `M`'s behaviour? | Logistic regression of per-sample agreement with item-clustered SEs; per-factor joint Wald + per-level coefficients |
| `infereval sweep` | Are the headline metrics robust to the framework parameters chosen? | Evaluates `β` once per value of a swept parameter; reports a deterministic stability verdict on the `κ_C` range |

### Layer 5 — the construct-validity report

**`infereval report`** combines a `claims.json` file (the analyst's
explicit declarations about mastery sense, scope, constitution, carving,
which competing-explanation checks were run, and the identity criterion
for test-retest reliability) with `η`, `β` and up to four optional JSON
artifacts: the structure report, the sweep summary, a model fit and a
test-retest result. It computes the agreement metrics itself from `η`
and `β`. It emits a Markdown report ending in a deterministic verdict
with three labels (`defensible`, `partially_defensible`,
`not_defensible`) computed by [`compute_verdict()`](api.md). The verdict
consults the benchmark and the structure and retest artifacts, not just
the self-report booleans — structural anomalies and, at
`items_in_benchmark` scope, `m<2` panels cap the verdict at
`partially_defensible` per the v0.5.3 audit-cap rules, and since v0.17.12
an unstable retest lowers it when the claims mark `test_retest_run`. The
sweep summary and the model fit are shown in the report, and what they
contain does not change the verdict. A check marked as run counts toward
`defensible` only when its artifact is supplied.

## What this diagram doesn't show

- **The Hlobil–Brandom layer** — the derived frame `⟨B, I_M⟩` is the
  formal object the analysis works on; the framework guarantees Containment
  by construction (clause i). RSR, ≈, implicational roles, conceptual
  content all live on top of `⟨B, I_M⟩` and aren't separately materialised
  in code (`DerivedFrame.contains()` is the lazy gateway).
- **Replay / mock providers** — `ReplayProvider` and `ScriptedProvider`
  occupy the `M` slot in the diagram for deterministic CI / quickstart;
  the structure is identical, only the provider differs.
- **The paraphrase axis** — `infereval evaluate --paraphrase-variant K`
  or `--paraphrase-cycle` re-runs the same benchmark with `δ` substituted
  per variant. Drops into the diagram at layer 3, producing per-variant
  `η` files that feed independent metrics / structure / model runs.
- **Test-retest reliability** — `infereval retest` compares two
  evaluations of the same benchmark, or captures them itself with
  `--auto`. With `-o` it writes a JSON result, which `report` takes
  through `--retest`.

## Multi-succedent generalization (v0.17.x)

The v0.17.x series generalized the item to `⟨Γ, Δ⟩` at any arity and factored
elicitation into a `question_form` (support / coherence) composed with a
per-domain **template registry** (`templates.py`): one prompt,
`prompt = question_form.frame(template.render(req))`, with the measurement layer
(`metrics.py`) untouched. Under `coherence`, the `question_form.frame(...)`
step itself has a named, versioned axis: the **coherence frame**
(`CoherenceFrame`), the system prompt stating the assessment's norms — the
norm-statement analogue of the support path's `VerificationPrompt`, while the
template controls content rendering and the library keeps the question line,
labels, and polarity decode fixed. Resolution precedence at `evaluate()`:
explicit `coherence_frame` argument > non-default input-config
`coherence_frame_id` > programmatic `register_coherence_frame` binding >
benchmark-declared `coherence_frame_id` > the thin default (`thin-v1`); the
resolved id is stamped into the recorded `EndorsementConfig`.
It also added native v0.5-schema support
(`bearers.py`, `compiler.py`), monotonicity scoring (`monotonicity.py`),
cross-run comparison + validity guards (`comparison.py`, `guards.py`), and
question-form-aware surveys. The
[instrument validation walkthrough](instrument_validation.md) is the
reviewer-facing dossier tying all of this to the construct-validity argument;
the [reviewer checklist](reviewer_checklist.md) turns it into a referee's
yes/no list.
