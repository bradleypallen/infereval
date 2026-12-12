"""Build derived implication frames over the clinical pilot's bearers and check them.

An implication frame is a pair <B, I>: a set of bearers and a set of pairs
(premise set, conclusion set), the good implications. This script records how far
the clinical pilot is describable in those terms and what the description leaves
unfixed.

For each *verdict source* it builds the derived frame in the general
(any-conclusion-set) form used by ``infereval.frame``: a pair is in I if its two
sides share a bearer (Containment), or if the source called it good. <{}, {}> is
excluded by stipulation. Nothing else is a member: an implication that was never
asked counts as not good, exactly as one judged bad does.

Verdict sources: the six models of the 30 June 2026 dry run, and the
design-intent placeholders. The placeholders are the builders' provisional
readings, NOT analyst verdicts; the frame built from them is diagnostic only. No
frame of the clinical practice itself can be built: no analyst verdicts exist.

Reported separately, because they are in no derived frame: the structure declared
in the bearers file, compiled by ``infereval.compiler`` into one incompatibility
<{x, y}, {}> per pair of tiers of a family and <{septic_shock}, {sep}>. These are
stipulations. None has been put to a model or a clinician.

Checks, per source: the two conditions Hlobil and Brandom assume of a frame
(<{}, {}> out, <B, B> in; stated after their Def. 62, p. 212, and cited that way
in the note; both hold here by construction) and that every member lies in
P(B) x P(B); that no item
contains a declared-incompatible pair; ladders A and B read as the range of
subjunctive robustness of their base (item B4 replaces a tier of the base and so
lies outside it); non-monotonicity witnesses among the asked items; and, for the
ten adjacent tier pairs walked by ladders C, F and G, whether the declared order
is contradicted (a good tier below a tier that is not good) and whether it is
actually separated (a tier that is not good below a good one). A run of tiers
that are all good or all not good tests nothing.

Writes a LaTeX table to the paper repository and a JSON record (inputs hashed,
every count and witness listed) beside the dry-run results.
"""

from __future__ import annotations

import argparse
import collections
import glob
import hashlib
import json
import logging
from pathlib import Path

from infereval import DerivedFrame
from infereval.benchmark import Benchmark
from infereval.compiler import compile_constraints
from infereval.evaluation import Evaluation
from infereval.types import Implication, Verdict

REPO = Path(__file__).resolve().parents[2]
BENCH = REPO / "examples" / "clinical_pilot" / "benchmark.json"
DRYRUN = REPO / "experiments" / "results" / "clinical_pilot" / "dryrun_2026-06-30"
PAPER_REPO = REPO.parent / "stop-sign-note"
RECORD = REPO / "experiments" / "results" / "clinical_pilot" / "frame_check.json"
MODEL_LABEL = {
    "gpt-4.1": "GPT-4.1",
    "gpt-5.5": "GPT-5.5",
    "claude-opus-4.7": "Claude Opus 4.7",
    "gemini-2.5-pro": "Gemini 2.5 Pro",
    "deepseek-v4-pro": "DeepSeek v4-pro",
    "qwen3-max": "Qwen3-Max",
}
BASE = {
    "A": frozenset({"ad", "bi_mod"}),
    "B": frozenset({"ad", "bi_diffuse", "pf_mod", "rs_imvlow"}),
}

log = logging.getLogger("clinical_pilot_frame")


def sha256(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def declared_members(bench: Benchmark) -> tuple[list[Implication], list[Implication]]:
    """(incompatibilities, entailments) stated in the bearers file, as implications."""
    res = compile_constraints(
        bench.ordinal_families,
        entailments=[(r.antecedent, r.consequent) for r in bench.entailment_rules],
        emit_entailment_sequents=True,
    )
    return list(res.exclusivity_sequents), list(res.entailment_sequents)


def check_source(name: str, bench: Benchmark, verdict: dict[str, str]) -> dict:
    """Build the derived frame for one verdict source and run every check.

    ``verdict`` maps item id to the source's value for that item.
    """
    bearers = bench.runtime_bearers()
    items = {it.id: it for it in bench.items}
    incompat, entail = declared_members(bench)

    # Only "good" puts an item in I. Bad, abstain and contested all leave it out;
    # the frame does not tell them apart, nor from an implication never asked.
    endorsed = {
        items[i].to_implication(): (Verdict.GOOD if v == "good" else Verdict.BAD)
        for i, v in verdict.items()
    }
    frame = DerivedFrame.from_endorsements(bearers, endorsed)

    ids = set(bearers)
    conditions = {
        "empty_empty_excluded": Implication.of([], []) not in frame,
        "B_B_included": Implication.of(ids, ids) in frame,
        "containment_by_construction": frame.satisfies_containment(),
        "members_within_bearer_set": all(
            imp.premises <= ids and imp.conclusions <= ids for imp in endorsed
        ),
    }
    clashes = [
        it.id for it in bench.items for inc in incompat if inc.premises <= frozenset(it.premises)
    ]
    declared_in_frame = sum(imp in frame for imp in incompat + entail)

    good = sorted(i for i, v in verdict.items() if v == "good")
    not_good = collections.Counter(v for v in verdict.values() if v != "good")

    # Ladders A and B as the range of subjunctive robustness of a base inference:
    # <Y, {}> is in RSR(<X, {psi}>) iff <X u Y, {psi}> is in I. Only asked additions
    # are listed; every unasked addition is out by default.
    rsr: dict[str, dict[str, list[str]]] = {}
    for ladder, x in BASE.items():
        ins, outs, replaced = [], [], []
        for it in bench.items:
            if it.ladder != ladder:
                continue
            prem = frozenset(it.premises)
            if not x <= prem:
                gone = ", ".join(sorted(x - prem))
                came = ", ".join(sorted(prem - x))
                status = "in I" if it.to_implication() in frame else "not in I"
                replaced.append(f"{it.id}: {gone} replaced by {came} ({status})")
                continue
            y = "{" + ", ".join(sorted(prem - x)) + "}"
            (ins if it.to_implication() in frame else outs).append(f"{it.id}:{y}")
        rsr[ladder] = {"in": ins, "out": outs, "outside_the_range_of_the_base": replaced}

    # Non-monotonicity among asked items: a good item with an asked superset, same
    # conclusion, that is not good.
    witnesses = []
    for a in bench.items:
        for b in bench.items:
            pa, pb = frozenset(a.premises), frozenset(b.premises)
            if (
                pa < pb
                and a.conclusions == b.conclusions
                and a.to_implication() in frame
                and b.to_implication() not in frame
            ):
                witnesses.append(f"{a.id} good, {b.id} (+{', '.join(sorted(pb - pa))}) not")

    # Declared tier order against membership, on the adjacent pairs the ladders walk.
    order: dict[str, dict] = {}
    for ladder in sorted({it.ladder for it in bench.items if it.monotonicity_step}):
        steps = sorted(
            (it for it in bench.items if it.ladder == ladder),
            key=lambda it: it.monotonicity_step.tier_index,
        )
        seq = [it.to_implication() in frame for it in steps]
        pairs = [(steps[k].id, steps[k + 1].id, seq[k], seq[k + 1]) for k in range(len(seq) - 1)]
        order[ladder] = {
            "family": steps[0].monotonicity_step.family,
            "sequence": "".join("G" if s else "-" for s in seq),
            "adjacent_pairs": len(pairs),
            "contradicted": [f"{lo}>{hi}" for lo, hi, a, b in pairs if a and not b],
            "separated": [f"{lo}<{hi}" for lo, hi, a, b in pairs if not a and b],
        }
    n_pairs = sum(o["adjacent_pairs"] for o in order.values())
    n_contra = sum(len(o["contradicted"]) for o in order.values())
    n_sep = sum(len(o["separated"]) for o in order.values())

    out = {
        "source": name,
        "sizes": {
            "bearers": len(ids),
            "endorsed_items": len(good),
            "asked_items": len(verdict),
            "declared_incompatibilities": len(incompat),
            "declared_entailments": len(entail),
            "declared_members_in_the_derived_frame": declared_in_frame,
        },
        "conditions": conditions,
        "items_containing_a_declared_incompatible_pair": clashes,
        "good_items": good,
        "not_good_by_value": dict(not_good),
        "rsr": rsr,
        "nonmonotonicity_witnesses": witnesses,
        "tier_order": {
            "ladders": order,
            "adjacent_pairs": n_pairs,
            "contradicted": n_contra,
            "separated": n_sep,
        },
    }
    log.info(
        "%s: conditions %s; %d of %d asked items in I; %d declared members in I; "
        "%d non-monotonicity witnesses; order on %d adjacent pairs: %d contradicted, %d separated %s",
        name,
        "hold" if all(conditions.values()) and not clashes else f"FAIL {conditions} {clashes}",
        len(good),
        len(verdict),
        declared_in_frame,
        len(witnesses),
        n_pairs,
        n_contra,
        n_sep,
        {k: v["sequence"] for k, v in order.items()},
    )
    return out


def write_table(out: Path, results: list[dict]) -> None:
    lines = [
        "% Generated by infereval/experiments/scripts/clinical_pilot_frame.py. Do not edit by hand.",
        r"\begin{table}[!ht]",
        r"\centering\small\setlength{\tabcolsep}{4pt}",
        r"\begin{tabular}{@{}l c c c l c c@{}}",
        r"\toprule",
        r" & Conditions & Items & Non-monotone & Ladders & \multicolumn{2}{c}{Declared order, 10 pairs} \\",
        r"Verdict source & checked & in $I$ & witnesses & C / F / G & contradicted & separated \\",
        r"\midrule",
    ]
    for r in results:
        ok = (
            all(r["conditions"].values()) and not r["items_containing_a_declared_incompatible_pair"]
        )
        o = r["tier_order"]
        seqs = " / ".join(o["ladders"][k]["sequence"] for k in ("C", "F", "G"))
        if r["source"] == "design intent":
            lines.append(r"\addlinespace")
        lines.append(
            " & ".join(
                [
                    r["source"],
                    "hold" if ok else "FAIL",
                    f"{r['sizes']['endorsed_items']} of {r['sizes']['asked_items']}",
                    str(len(r["nonmonotonicity_witnesses"])),
                    rf"\texttt{{{seqs.replace('-', '{-}')}}}",
                    str(o["contradicted"]),
                    str(o["separated"]),
                ]
            )
            + r" \\"
        )
    s = results[0]["sizes"]
    lines += [
        r"\bottomrule",
        r"\end{tabular}",
        r"\caption{Derived frames $\langle B, I \rangle$ over the 47 bearers, one per verdict source:"
        r" the six models of the 30 June 2026 dry run, and the design-intent placeholders (the"
        r" builders' provisional readings, not analyst verdicts). Each $I$ is Containment plus the"
        r" items the source calls \textit{good}; an implication never asked is not a member."
        r" \emph{Conditions checked}: $\langle\emptyset,\emptyset\rangle \notin I$ and"
        r" $\langle B, B\rangle \in I$ (both hold by construction), every member within"
        r" $\wp(B) \times \wp(B)$, and, as a rule of the benchmark, no item containing two tiers"
        r" of one family. \emph{Non-monotone witnesses}: a good item with an"
        r" asked superset, same conclusion, that is not good. \emph{Ladders}: along each walked"
        r" family, G marks a tier whose item is in $I$ and a hyphen one whose item is not."
        r" \emph{Declared order}: of the ten adjacent"
        r" tier pairs the three ladders walk, how many the frame contradicts (a good tier below one"
        r" that is not) and how many it separates (a tier that is not good below a good one); a pair"
        r" that is neither tests nothing. The "
        + str(s["declared_incompatibilities"])
        + r" declared incompatibilities and the declared entailment are in none of these frames ("
        + str(s["declared_members_in_the_derived_frame"])
        + r" members). No row exists for the clinical practice: there are no analyst verdicts.}",
        r"\label{tab:cp-frames}",
        r"\end{table}",
    ]
    out.write_text("\n".join(lines) + "\n")
    log.info("wrote %s (%d verdict sources)", out, len(results))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out-dir", type=Path, default=PAPER_REPO)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    bench = Benchmark.load(BENCH)
    shape = {it.id: (frozenset(it.premises), frozenset(it.conclusions)) for it in bench.items}
    results = []
    inputs = {str(BENCH.relative_to(REPO)): sha256(BENCH)}
    hash_notes = {}
    etas = {
        Path(f).name.replace("-eta.json", ""): Path(f)
        for f in glob.glob(str(DRYRUN / "*-eta.json"))
    }
    for key, label in MODEL_LABEL.items():
        ev = Evaluation.load(etas[key])
        inputs[str(etas[key].relative_to(REPO))] = sha256(etas[key])
        # The evaluations predate a later metadata edit to the benchmark, so their recorded
        # benchmark hash differs from today's file. The items themselves must be identical.
        for it in ev.items:
            assert shape[it.id] == (frozenset(it.premises), frozenset(it.conclusions)), (
                label,
                it.id,
            )
        hash_notes[label] = {"benchmark_hash_recorded_in_evaluation": ev.benchmark_hash}
        results.append(
            check_source(label, bench, {it.id: it.model_verdict.value for it in ev.items})
        )
    # Design intent: diagnostic only. Placeholders are not analyst verdicts and feed no agreement measure.
    results.append(
        check_source("design intent", bench, {it.id: str(it.placeholder) for it in bench.items})
    )

    write_table(args.out_dir / "clinical_pilot_frames.tex", results)
    n_b = len(bench.bearers)
    record = {
        "inputs": inputs,
        "evaluations": {
            "item_premises_and_conclusions_identical_to_present_benchmark": True,
            "hashes": hash_notes,
        },
        "bearers": n_b,
        "candidate_implications": f"2^{2 * n_b} (pairs of subsets of B)",
        "asked": len(bench.items),
        "analyst_frame": "not constructible: no analyst verdicts exist",
        "sources": results,
    }
    RECORD.write_text(json.dumps(record, indent=2) + "\n")
    log.info("wrote %s", RECORD)


if __name__ == "__main__":
    main()
