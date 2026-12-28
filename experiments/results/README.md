# Notes on the files under `experiments/results/`

## Files stamped `framework_version` 0.18.0 (2 and 3 July 2026)

Ninety-three files under this directory record `"framework_version": "0.18.0"`: 57 evaluations (`*-eta.json`) and 36 run logs (`*.jsonl`, stamped on every line). **They do not come from a release numbered 0.18.0.** No such release existed when they were written.

The files are in ten directories:

| Directory | Evaluations | Run logs |
|---|---:|---:|
| `clinical_pilot/anchored_coherence_2026-07-02` | 5 | 1 |
| `clinical_pilot/frame_by_rendering_2026-07-02` | 14 | 14 |
| `clinical_pilot/generic_frame_2026-07-02` | 5 | 5 |
| `clinical_pilot/r0r1r2_2026-07-02` | 3 | 3 |
| `clinical_pilot/r3_situational_2026-07-02` | 2 | 2 |
| `clinical_pilot/r4_epistemic_2026-07-02` | 1 | 1 |
| `clinical_pilot/r5_normative_2026-07-02` | 4 | 1 |
| `clinical_pilot/s3s4_support_2026-07-02` | 3 | 3 |
| `clinical_pilot/underdet_coherence_2026-07-03` | 5 | 0 |
| `stop_sign/rendering_gradient_2026-07-02` | 15 | 6 |
| Total | 57 | 36 |

To list them, run `git grep -l '"framework_version": "0.18.0"' -- 'experiments/results/*.json' 'experiments/results/*.jsonl'` from the repository root. The other files in these directories (`analysis.md`, `summary.json`, and nine run logs that have no `framework_version` field) do not carry the stamp.

Two `analysis.md` files in these directories and `experiments/scripts/anchored_coherence.py` refer to a "v0.18.0 coherence default". That describes the unreleased code that produced these files. In every release through 0.17.13 the default question form is `support`.

### What the repository shows about the stamp

- The run timestamps in the files run from 2026-07-02T21:43:55Z to 2026-07-03T02:44:39Z. Fifteen of the evaluations record no timestamps.
- [`CHANGELOG.md`](../../CHANGELOG.md) dates release 0.17.5 to 2026-07-02 and release 0.17.6 to 2026-07-03. No release up to 0.17.5 contains a file with this stamp. Release 0.17.6 is the first in which these 93 files carry it, and they have not changed since.
- Up to and including release 0.17.12, no commit on `main` sets the package version to 0.18.0, and `CHANGELOG.md` has no entry of that number.
- The library writes `framework_version` from its own version string when it writes an evaluation or a run log ([`src/infereval/evaluation.py`](../../src/infereval/evaluation.py)). The stamp therefore shows that the code which produced these files reported its version as 0.18.0. That code was not a release.

If a release numbered 0.18.0 is published after this note was written, the stamp in these 93 files does not refer to it.

### What to rely on instead

Each file records how it was produced. Those records are the authority, not the version stamp.

- An evaluation records its question form in `endorsement_config.question_form`, and its prompt and context-builder identifiers in `endorsement_config.verification_prompt_id`, `endorsement_config.context_builder_premise_id` and `endorsement_config.context_builder_conclusion_id`. Of the 57 evaluations, 32 record `support` and 25 record `coherence`.
- A run log records the same configuration in its `run.started` event. Each `item.started` event records the `question_form`, the `verification_prompt_id` and the text of the prompt that was sent. Of the 36 run logs, 26 record `support` and 10 record `coherence`.
- A verification prompt is the prompt of the `support` form. A `coherence` run does not send it, so in the 25 `coherence` evaluations the recorded `verification_prompt_id` does not name a prompt the model saw: 18 record the library default and 7 record the id their benchmark binds. These evaluations do not record which coherence frame they used. Where a run log exists, the prompt text in its `item.started` events shows what was sent, and the `analysis.md` in each directory describes the configuration.

The stamp does not say which question form a file used: files of both forms carry it.

No code in `src/infereval` compares or branches on `framework_version`. The field is written, copied when a retest file is extended, and logged when `infereval report` reads a structure file, so the stamp does not change how these files are read. The files are left as they were written.
