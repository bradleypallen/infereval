"""Emit LaTeX tables documenting the construction of the clinical pilot benchmark.

Reads the canonical v0.5 sources (``bearers_v0.5.txt``, ``benchmark_v0.5.json``)
and the 30 June 2026 dry-run evaluations, and writes three table files into the
paper repository for ``clinical_pilot_benchmark_construction.tex``:

* ``clinical_pilot_bearers.tex``  -- the 47 bearers by evidence family, with the
  version of the vocabulary in which each id first appears and the number of
  items that use it as a premise;
* ``clinical_pilot_families.tex`` -- the 11 ordinal families and structural rules;
* ``clinical_pilot_items.tex``    -- the 35 items by ladder, with design-intent
  placeholder and the six-model dry-run panel split.

Nothing is retyped: statements, premise sets and verdicts are read from the
files. The provenance column needs the pre-v0.5 paper trail (the 22 June
re-carve, the review sheet of 23 June, and the single marked-up copy of that
sheet returned on 29 June, found by pattern so that no file name is recorded
here); pass ``--trail-dir`` to point at it. Without it the column is omitted.

A JSON manifest with input hashes (repository inputs by path, paper-trail
inputs under neutral keys) and counts is written beside the dry-run results
for later audit.
"""

from __future__ import annotations

import argparse
import collections
import glob
import hashlib
import json
import logging
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PILOT = REPO / "examples" / "clinical_pilot"
DEMO = REPO / "examples" / "pulmonary_edema" / "benchmark.json"
DRYRUN = REPO / "experiments" / "results" / "clinical_pilot" / "dryrun_2026-06-30"
PAPER_REPO = REPO.parent / "stop-sign-note"
DEFAULT_TRAIL = Path.home() / "Desktop" / "Research" / "Simonelli response"
MANIFEST = REPO / "experiments" / "results" / "clinical_pilot" / "construction_tables_manifest.json"

log = logging.getLogger("clinical_pilot_construction_tables")

LADDER_TITLE = {
    "A": "Ladder A --- range of subjunctive robustness around a CPE base",
    "C": "Ladder C --- BNP monotonicity",
    "F": "Ladder F --- fluid-balance monotonicity",
    "D": "Ladder D --- abstain anchors",
    "B": "Ladder B --- range of subjunctive robustness around an ARDS base",
    "G": "Ladder G --- respiratory support at fixed P/F (cross-family monotonicity)",
}
LADDER_ORDER = ["A", "C", "F", "D", "B", "G"]
MODEL_ORDER = [
    "gpt-4.1",
    "gpt-5.5",
    "claude-opus-4.7",
    "gemini-2.5-pro",
    "deepseek-v4-pro",
    "qwen3-max",
]
ORIGIN_NOTE = {
    "D": "statement carried over verbatim from the pre-clinician demonstration benchmark",
    "R": "identifier first appears in the re-carve of 22 June (the BNP, P/F and LVEF wordings shown were revised later)",
    "S": "added in the review sheet of 23 June",
    "C": "added by the clinician in the sheet returned 29 June",
}


def sha256(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def tex(s: str) -> str:
    """Escape a plain-text string for LaTeX, leaving the wording untouched."""
    out = s.replace("\\", r"\textbackslash{}")
    for ch in "&%#_$":
        out = out.replace(ch, "\\" + ch)
    return out


def tt(ident: str) -> str:
    return r"\texttt{" + tex(ident) + "}"


def parse_bearers(
    path: Path, sections: dict[str, str] | None = None
) -> tuple[dict[str, str], dict[str, str | None]]:
    """Return ({id: statement} in file order, {family: target or None}).

    If ``sections`` is given it is filled with bearer id -> the file's own
    ``# --- heading ---`` section, so the table groups bearers as the source does.
    """
    bearers: dict[str, str] = {}
    targets: dict[str, str | None] = {}
    section = ""
    for line in path.read_text().splitlines():
        m = re.match(r"#\s*@ordinal\s+(\w+)\s*=\s*\[[^\]]*\]\s*(?:@target\s+(\w+))?", line)
        if m:
            targets[m.group(1)] = m.group(2)
            continue
        m = re.match(r"#\s*---\s*(.*?)\s*---\s*$", line)
        if m and not m.group(1).startswith(("@", "tested")):
            head = re.sub(r"\s*\(.*\)\s*$", "", m.group(1))  # drop "(co-present with rs)"
            section = head[:1].upper() + head[1:]
            continue
        if line.startswith("#") or not line.strip():
            continue
        m = re.match(r'(\w+)\s+"(.*)"', line)
        if m:
            bearers[m.group(1)] = m.group(2)
            if sections is not None:
                sections[m.group(1)] = section
    return bearers, targets


def bearer_ids_txt(path: Path) -> set[str]:
    return set(parse_bearers(path)[0])


def bearer_ids_xlsx(path: Path) -> set[str]:
    """Column A of the first worksheet (the id column), stdlib only."""
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(path) as z:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in z.namelist():
            root = ET.fromstring(z.read("xl/sharedStrings.xml"))
            for si in root.findall("m:si", ns):
                shared.append("".join(t.text or "" for t in si.iter(f"{{{ns['m']}}}t")))
        root = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
        ids: set[str] = set()
        for c in root.iter(f"{{{ns['m']}}}c"):
            ref = c.get("r", "")
            if not re.fullmatch(r"A\d+", ref) or ref == "A1":
                continue
            v = c.find("m:v", ns)
            if v is None or v.text is None:
                continue
            val = shared[int(v.text)] if c.get("t") == "s" else v.text
            if val.strip():
                ids.add(val.strip())
    return ids


def origins(
    v05: dict[str, str], trail: Path
) -> tuple[dict[str, str], dict[str, str]] | tuple[None, None]:
    """Return ({bearer id: origin code}, {neutral key: sha256}) or (None, None)."""
    sent_path = trail / "finding_statements_for_review.xlsx"
    returned = sorted(
        q for q in trail.glob("*finding_statements_for_review*.xlsx") if q.name != sent_path.name
    )
    files = {"bearers_v0.2": trail / "bearers_v0.2.txt", "review_sheet_sent": sent_path}
    missing = [k for k, q in files.items() if not q.exists()]
    if len(returned) == 1:
        files["review_sheet_returned"] = returned[0]
    else:
        missing.append(f"review_sheet_returned (found {len(returned)}, need exactly 1)")
    if missing or not DEMO.exists():
        log.warning("paper trail incomplete, omitting provenance column: %s", missing)
        return None, None
    demo_bearers = json.loads(DEMO.read_text())["bearers"]
    demo = set(demo_bearers)
    demo_statements = {b["expression"] for b in demo_bearers.values()}
    v02 = bearer_ids_txt(files["bearers_v0.2"])
    sent = bearer_ids_xlsx(files["review_sheet_sent"])
    returned = bearer_ids_xlsx(files["review_sheet_returned"])
    log.info(
        "trail sizes: demo=%d v0.2=%d sent=%d returned=%d v0.5=%d",
        len(demo),
        len(v02),
        len(sent),
        len(returned),
        len(v05),
    )
    out: dict[str, str] = {}
    for bid, stmt in v05.items():
        if stmt in demo_statements:
            out[bid] = "D"
        elif bid in v02:
            out[bid] = "R"
        elif bid in sent:
            out[bid] = "S"
        elif bid in returned:
            out[bid] = "C"
        else:
            raise SystemExit(f"bearer {bid} not found anywhere in the paper trail")
    dropped = {
        "demo ids not in v0.5": sorted(demo - set(v05)),
        "v0.2 ids not in v0.5": sorted(v02 - set(v05)),
        "sent ids not in returned": sorted(sent - returned),
        "returned ids not in sent": sorted(returned - sent),
        "returned ids not in v0.5": sorted(returned - set(v05)),
        "v0.5 ids not in returned": sorted(set(v05) - returned),
    }
    for k, v in dropped.items():
        log.info("%s: %s", k, v)
    hashes = {"demonstration_benchmark": sha256(DEMO)}
    hashes.update({k: sha256(q) for k, q in files.items()})
    return out, hashes


def load_panel() -> dict[str, dict[str, str]]:
    panel: dict[str, dict[str, str]] = {}
    for f in sorted(glob.glob(str(DRYRUN / "*-eta.json"))):
        label = Path(f).name.replace("-eta.json", "")
        eta = json.loads(Path(f).read_text())
        n = {len(r["samples"]) for r in eta["items"]}
        log.info("dry-run %s: %d items, samples per item %s", label, len(eta["items"]), sorted(n))
        for r in eta["items"]:
            panel.setdefault(r["id"], {})[label] = r["model_verdict"]
    assert set(next(iter(panel.values()))) == set(MODEL_ORDER), "unexpected dry-run roster"
    return panel


def write_bearers(out: Path, bearers, sections, used, origin) -> None:
    has_origin = origin is not None
    cols = (
        r"@{}>{\raggedright\arraybackslash}p{2.5cm} l p{7.3cm} "
        + ("c " if has_origin else "")
        + r"c@{}"
    )
    head = r"Section & Id & Statement" + (" & Origin" if has_origin else "") + r" & Items \\"
    ncol = 5 if has_origin else 4
    lines = [
        "% Generated by infereval/experiments/scripts/clinical_pilot_construction_tables.py",
        "% from examples/clinical_pilot/bearers_v0.5.txt and benchmark_v0.5.json. Do not edit by hand.",
        r"{\small",
        r"\begin{longtable}{" + cols + "}",
        r"\caption{The 47 bearers of the clinical pilot (v0.5), in file order. Statements are verbatim"
        r" from \texttt{bearers\_v0.5.txt}; they are what a model is shown. \emph{Section} is the file's own"
        r" heading: eleven are declared families; Other imaging, Recent chemotherapy, Kept categorical and"
        r" Targets are not."
        r" \emph{Items} is the number of the 35 items in which the bearer occurs as a premise"
        r" (the two targets occur only as conclusions)."
        + (
            r" \emph{Origin}: " + "; ".join(f"{k} = {v}" for k, v in ORIGIN_NOTE.items()) + "."
            if has_origin
            else ""
        )
        + r"}\label{tab:cp-bearers}\\",
        r"\toprule",
        head,
        r"\midrule",
        r"\endfirsthead",
        r"\toprule",
        head,
        r"\midrule",
        r"\endhead",
        r"\bottomrule",
        r"\endfoot",
    ]
    last_group = None
    ids = list(bearers)
    for n, (bid, stmt) in enumerate(bearers.items()):
        group = sections[bid]
        # \\* keeps a section's rows on one page with its label
        same_next = n + 1 < len(ids) and sections[ids[n + 1]] == group
        first = group != last_group
        if first and last_group is not None:
            lines.append(r"\addlinespace")
        last_group = group
        n_used = used.get(bid, 0)
        used_cell = "--" if bid in ("cpe", "ards") else str(n_used)
        row = [tex(group) if first else "", tt(bid), tex(stmt)]
        if has_origin:
            row.append(origin[bid])
        row.append(used_cell)
        lines.append(" & ".join(row) + (r" \\*" if same_next else r" \\"))
    lines += [r"\end{longtable}", "}"]
    out.write_text("\n".join(lines) + "\n")
    log.info("wrote %s (%d bearers, %d columns)", out, len(bearers), ncol)


def write_families(out: Path, families, targets, walked) -> None:
    lines = [
        "% Generated by infereval/experiments/scripts/clinical_pilot_construction_tables.py. Do not edit by hand.",
        r"\begin{table}[!ht]",
        r"\centering\small",
        r"\begin{tabular}{@{}l p{8.4cm} c c@{}}",
        r"\toprule",
        r"Family & Tiers, low $\to$ high (mutually exclusive) & Declared target & Walked by \\",
        r"\midrule",
    ]
    for fam, tiers in families.items():
        tgt = targets.get(fam)
        lines.append(
            " & ".join(
                [
                    tt(fam),
                    r" $<$ ".join(tt(t) for t in tiers),
                    tt(tgt) if tgt else "--",
                    ("ladder " + walked[fam]) if fam in walked else "--",
                ]
            )
            + r" \\"
        )
    lines += [
        r"\bottomrule",
        r"\end{tabular}",
        r"\caption{The 11 ordinal evidence families declared in \texttt{bearers\_v0.5.txt}"
        r" (\texttt{@ordinal}). \emph{Declared target} is the \texttt{@target} annotation;"
        r" \emph{Walked by} names the monotonicity ladder that steps through the family's tiers."
        r" Structural rules: \texttt{@entails septic\_shock -> sep};"
        r" \texttt{@copresent pf \& rs}; and one recorded, unenforced regularity"
        r" (\texttt{rs} up $\Rightarrow$ \texttt{pf} up).}",
        r"\label{tab:cp-families}",
        r"\end{table}",
    ]
    out.write_text("\n".join(lines) + "\n")
    log.info("wrote %s (%d families)", out, len(families))


def write_items(out: Path, items, panel) -> dict[str, list[str]]:
    lines = [
        "% Generated by infereval/experiments/scripts/clinical_pilot_construction_tables.py",
        "% from examples/clinical_pilot/benchmark_v0.5.json and the 2026-06-30 dry-run etas. Do not edit by hand.",
        r"{\small",
        r"\begin{longtable}{@{}l >{\raggedright\arraybackslash}p{6.6cm} l l c l@{}}",
        r"\caption{The 35 items by ladder. $\Gamma_i$ is given in the source file's order (base first, varied"
        r" bearer last; in B4 a tier is swapped in place); the conclusion is the ladder's target. \emph{Intent} is the instrument's provisional"
        r" design-intent placeholder, not an analyst verdict. \emph{Panel} is the 30 June 2026 dry-run:"
        r" good/bad/abstain counts over six models (majority of five samples each; ten samples of one model"
        r" failed at the provider and were excluded). \emph{vs.\ intent}:"
        r" $=$ unanimous and equal to intent; $\neq$ unanimous and different; split = the panel disagreed"
        r" (these six were packaged for the clinician). On F1, $\neq$ is against the non-verdict intent"
        r" ``contested''.}\label{tab:cp-items}\\",
        r"\toprule",
        r"Item & $\Gamma_i$ & Variation & Intent & Panel & vs.\ intent \\",
        r"\midrule",
        r"\endfirsthead",
        r"\toprule",
        r"Item & $\Gamma_i$ & Variation & Intent & Panel & vs.\ intent \\",
        r"\midrule",
        r"\endhead",
        r"\bottomrule",
        r"\endfoot",
    ]
    summary: dict[str, list[str]] = {"agree": [], "diverge": [], "split": []}
    by_ladder = collections.defaultdict(list)
    for it in items:
        by_ladder[it["ladder"]].append(it)
    for k, ladder in enumerate(LADDER_ORDER):
        its = by_ladder[ladder]
        tgt = {i["target"] for i in its}
        assert len(tgt) == 1
        if k:
            lines.append(r"\addlinespace")
        lines.append(
            r"\multicolumn{6}{@{}l}{\textit{"
            + LADDER_TITLE[ladder]
            + r"}; conclusion $\{$"
            + tt(tgt.pop())
            + r"$\}$} \\*"
        )
        for j, it in enumerate(its):
            votes = collections.Counter(panel[it["id"]].values())
            g, b, a = votes["good"], votes["bad"], votes["abstain"]
            if max(g, b, a) == len(MODEL_ORDER):
                unanimous = "good" if g else "bad" if b else "abstain"
                if unanimous == it["placeholder"]:
                    rel, key = "$=$", "agree"
                else:
                    rel, key = r"$\neq$", "diverge"
            else:
                rel, key = "split", "split"
            summary[key].append(it["id"])
            gamma = r",\allowbreak{} ".join(tt(p) for p in it["premises"])
            lines.append(
                " & ".join(
                    [
                        it["id"],
                        gamma,
                        tex(it["variation"].replace("_", " ")),
                        tex(it["placeholder"]),
                        f"{g}/{b}/{a}",
                        rel,
                    ]
                )
                + (r" \\*" if j + 1 < len(its) else r" \\")
            )
    lines += [r"\end{longtable}", "}"]
    out.write_text("\n".join(lines) + "\n")
    log.info("wrote %s (%d items)", out, len(items))
    for k, v in summary.items():
        log.info("panel vs intent, %s (%d): %s", k, len(v), v)
    return summary


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out-dir", type=Path, default=PAPER_REPO)
    ap.add_argument("--trail-dir", type=Path, default=DEFAULT_TRAIL)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    bearers_path = PILOT / "bearers_v0.5.txt"
    bench_path = PILOT / "benchmark_v0.5.json"
    sections: dict[str, str] = {}
    bearers, targets = parse_bearers(bearers_path, sections)
    bench = json.loads(bench_path.read_text())
    families = bench["_meta"]["ordinal_families"]
    items = bench["items"]
    fam_of = {t: fam for fam, tiers in families.items() for t in tiers}

    assert set(targets) == set(families), "@ordinal declarations and _meta families disagree"
    assert all(t in bearers for tiers in families.values() for t in tiers)
    assert all(p in bearers for it in items for p in it["premises"])
    assert len(items) == bench["_meta"]["n_items"]
    for it in items:  # the two invariants stated in _meta
        fams = [fam_of[p] for p in it["premises"] if p in fam_of]
        assert len(fams) == len(set(fams)), f"{it['id']}: two tiers of one family"
        assert ("pf" in fams) == ("rs" in fams), f"{it['id']}: pf/rs co-presence violated"

    used = collections.Counter(p for it in items for p in it["premises"])
    walked = {it["monotonicity"]["family"]: it["ladder"] for it in items if "monotonicity" in it}
    panel = load_panel()
    origin, trail_hashes = origins(bearers, args.trail_dir)

    out = args.out_dir
    write_bearers(out / "clinical_pilot_bearers.tex", bearers, sections, used, origin)
    write_families(out / "clinical_pilot_families.tex", families, targets, walked)
    summary = write_items(out / "clinical_pilot_items.tex", items, panel)

    unused = sorted(b for b in bearers if b not in used and b not in ("cpe", "ards"))
    manifest = {
        "inputs": {
            str(bearers_path.relative_to(REPO)): sha256(bearers_path),
            str(bench_path.relative_to(REPO)): sha256(bench_path),
            **{
                str(Path(f).relative_to(REPO)): sha256(Path(f))
                for f in sorted(glob.glob(str(DRYRUN / "*-eta.json")))
            },
        },
        "counts": {
            "bearers": len(bearers),
            "families": len(families),
            "tiers": sum(len(t) for t in families.values()),
            "items": len(items),
            "items_by_ladder": dict(collections.Counter(i["ladder"] for i in items)),
            "items_by_variation": dict(collections.Counter(i["variation"] for i in items)),
            "items_by_target": dict(collections.Counter(i["target"] for i in items)),
            "items_by_placeholder": dict(collections.Counter(i["placeholder"] for i in items)),
            "premise_set_sizes": dict(collections.Counter(len(i["premises"]) for i in items)),
            "bearers_used_as_premise": len(used),
            "bearers_never_used": unused,
        },
        "trail_inputs": trail_hashes,
        "origin": dict(collections.Counter(origin.values())) if origin else None,
        "panel_vs_intent": summary,
    }
    MANIFEST.write_text(json.dumps(manifest, indent=2) + "\n")
    log.info("wrote %s", MANIFEST)
    log.info("counts: %s", json.dumps(manifest["counts"]))


if __name__ == "__main__":
    main()
