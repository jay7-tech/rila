"""Fill the Results section of README.md from measured files. Run from the repository root:

    python scripts/update_readme_results.py [--cases eval/cases]

Reads the newest eval/runs/*.json (written by `python -m app.cli eval --save`) and docs/bench.json (written by
scripts/bench.py). A number that was never measured is written "not measured": nothing is filled in by hand.
"""
from __future__ import annotations

import argparse
import glob
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NM = "not measured"


def case_counts(path):
    labelled = unlabelled = synthetic = 0
    for f in glob.glob(os.path.join(path, "*.json")):
        with open(f, encoding="utf-8") as fh:
            d = json.load(fh)
        if d.get("synthetic"):
            synthetic += 1
        elif d.get("labeled"):
            labelled += 1
        else:
            unlabelled += 1
    return labelled, unlabelled, synthetic


def eval_block(cases_dir):
    labelled, unlabelled, synthetic = case_counts(cases_dir)
    runs = sorted(glob.glob(os.path.join(ROOT, "eval", "runs", "*.json")))
    lines = ["### Extraction accuracy", "",
             f"Cases in `eval/cases/`: {labelled} hand-labelled, {unlabelled} captured but not labelled yet, {synthetic} synthetic (never counted)."]
    if not runs:
        lines += ["", "| Metric | Value |", "|---|---|"]
        for m in ("Labelled cases scored", "Precision", "Recall", "F1", "Kind accuracy", "Grounded rate", "Brier score", "ECE (5 bins)"):
            lines.append(f"| {m} | {NM} |")
        lines += ["", "No evaluation run has been saved yet (`.\\rila label`, then `.\\rila eval --save`)."]
        return "\n".join(lines)
    with open(runs[-1], encoding="utf-8") as f:
        r = json.load(f)
    m = r["summary"]
    lines += ["", f"Run `{os.path.basename(runs[-1])}`, prompt v{r['prompt_version']}, models {', '.join(r['models'])}.", "",
              "| Metric | Value |", "|---|---|",
              f"| Labelled cases scored | {m['cases']} |",
              f"| Items: true / false positives / missed | {m['tp']} / {m['fp']} / {m['fn']} |",
              f"| Precision | {m['precision']:.3f} |", f"| Recall | {m['recall']:.3f} |", f"| F1 | {m['f1']:.3f} |",
              f"| Kind accuracy (place / offer / info) | {m['kind_accuracy']:.3f} |",
              f"| Grounded rate (items whose quote was found) | {m['grounded_rate']:.3f} |",
              f"| Proposed items thrown away by the quote check | {m['ungrounded_rate']:.3f} |",
              f"| Brier score (lower is better) | {m['brier']:.3f} |", f"| ECE, 5 bins (lower is better) | {m['ece']:.3f} |"]
    return "\n".join(lines)


def perf_block():
    path = os.path.join(ROOT, "docs", "bench.json")
    lines = ["### Latency and job time", ""]
    if not os.path.exists(path):
        return "\n".join(lines + [f"p50 / p95 of `/api/near` and `/api/search`: {NM}. Average job time: {NM}."])
    runs = json.load(open(path, encoding="utf-8"))["runs"]
    first = runs[0]
    lines += [f"Measured by `scripts/bench.py` on {first['when'][:10]}: {first['mode']}, database {first['database']}, {first['platform'].split('-')[0]}, "
              f"Python {first['python']}, {first['cpus']} CPUs, {runs[0]['endpoints']['/api/near']['calls']} timed calls per endpoint after one warm-up call "
              f"(p50/p95 are nearest-rank). Semantic (dense vector) search leg used: "
              f"{'yes' if first['semantic_search_leg_used'] else 'no, the embedding model was not available, so search ran BM25F only'}.", "",
              "| Saved items | `/api/near` p50 | `/api/near` p95 | `/api/search` p50 | `/api/search` p95 |", "|---|---|---|---|---|"]
    for r in runs:
        n, s = r["endpoints"]["/api/near"], r["endpoints"]["/api/search"]
        lines.append(f"| {r['items_in_database']} | {n['p50_ms']} ms | {n['p95_ms']} ms | {s['p50_ms']} ms | {s['p95_ms']} ms |")
    lines += ["", "The 10-item row is the demo data; larger rows add synthetic items around the same centre.",
              f"Docker + PostGIS + pgvector (the production stack): {NM}. Run `python scripts/bench.py --url http://localhost:8000 --token <token> --save docs/bench.json`.", ""]
    done = [r["metrics"] for r in runs if r["metrics"]["jobs_done"]]
    if done:
        lines.append(f"Average job time (`/api/metrics`, {done[-1]['jobs_done']} finished jobs): {done[-1]['avg_job_seconds']:.1f} s.")
    else:
        lines.append(f"Average job time from `/api/metrics`: {NM} (no job had finished in the measured database).")
    return "\n".join(lines)


def replace(text, tag, body):
    start, end = f"<!-- {tag}:START -->", f"<!-- {tag}:END -->"
    i, j = text.index(start) + len(start), text.index(end)
    return text[:i] + "\n" + body + "\n" + text[j:]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", default=os.path.join(ROOT, "eval", "cases"))
    args = ap.parse_args()
    path = os.path.join(ROOT, "README.md")
    text = open(path, encoding="utf-8").read()
    text = replace(text, "RESULTS", eval_block(args.cases))
    text = replace(text, "PERF", perf_block())
    open(path, "w", encoding="utf-8").write(text)
    print("README.md results updated")


if __name__ == "__main__":
    main()
