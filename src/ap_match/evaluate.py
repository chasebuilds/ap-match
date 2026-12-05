"""Precision and recall per exception type on generated data with known, planted faults.

Counting rules
- A finding of type T is a true positive when its keys overlap a planted fault of type T.
- It is "collateral" when it overlaps records touched by any planted fault but is not that
  fault's own type (a duplicate invoice also over-bills its PO line, so a qty_variance on
  that line is correct behaviour, not noise). Collateral is reported, not scored.
- Everything else is a false positive.
- Recall: planted faults of type T that at least one finding of type T points at.
- Precision is shown only for types that were planted; for the others every finding is
  counted in the FP column.
- The clean run has no planted faults, so every finding there is a false positive.
"""

from __future__ import annotations

import json
import tempfile
from collections import defaultdict
from contextlib import nullcontext
from pathlib import Path

from .config import load_config
from .generate import generate
from .loader import load_dataset
from .models import Finding
from .pipeline import analyze


def score_findings(findings: list[Finding], items: list[dict]) -> dict[str, dict[str, int]]:
    touched = set()
    for t in items:
        touched.update(t["touched"])
    types = {t["type"] for t in items} | {f.type for f in findings}
    out: dict[str, dict[str, int]] = {}
    for kind in sorted(types):
        truths = [set(t["keys"]) for t in items if t["type"] == kind]
        found = [set(f.keys) for f in findings if f.type == kind]
        tp = fp = coll = 0
        for keys in found:
            if any(keys & t for t in truths):
                tp += 1
            elif keys & touched:
                coll += 1
            else:
                fp += 1
        detected = sum(1 for t in truths if any(t & keys for keys in found))
        out[kind] = {"injected": len(truths), "detected": detected, "tp": tp, "fp": fp,
                     "collateral": coll}
    return out


def _run(data_dir: Path):
    cfg = load_config(data_dir / "ap-match.toml")
    return analyze(load_dataset(data_dir, cfg), cfg)


def evaluate(seeds: list[int], n_pos: int = 120, workdir: Path | None = None) -> dict:
    totals: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    clean_fp: dict[str, int] = defaultdict(int)
    runs = []
    holder = nullcontext(str(workdir)) if workdir else tempfile.TemporaryDirectory(
        prefix="ap-match-eval-")
    with holder as tmp:
        base = Path(tmp)
        for seed in seeds:
            data = base / f"seed{seed}"
            generate(data, seed=seed, inject=True, n_pos=n_pos)
            truth = json.loads((data / "truth.json").read_text(encoding="utf-8"))
            result = _run(data)
            scored = score_findings(result.findings, truth["items"])
            for kind, counts in scored.items():
                for k, v in counts.items():
                    totals[kind][k] += v
            clean_dir = base / f"clean{seed}"
            generate(clean_dir, seed=seed, inject=False, n_pos=n_pos)
            clean = _run(clean_dir)
            for f in clean.findings:
                clean_fp[f.type] += 1
            runs.append({"seed": seed, "invoices": result.summary["invoices"],
                         "findings": len(result.findings), "clean_invoices":
                         clean.summary["invoices"], "clean_findings": len(clean.findings),
                         "benford_mad": round(result.benford.mad, 5),
                         "benford_band": result.benford.band,
                         "benford_noise_mad": round(result.benford.noise_mad, 5),
                         "clean_benford_mad": round(clean.benford.mad, 5)})
    rows = []
    for kind in sorted(set(totals) | set(clean_fp)):
        t = totals.get(kind, {})
        tp, fp = t.get("tp", 0), t.get("fp", 0)
        inj, det = t.get("injected", 0), t.get("detected", 0)
        rows.append({
            "type": kind, "injected": inj, "detected": det, "tp_findings": tp, "fp": fp,
            "collateral": t.get("collateral", 0), "clean_fp": clean_fp.get(kind, 0),
            "precision": round(tp / (tp + fp), 3) if inj and tp + fp else None,
            "recall": round(det / inj, 3) if inj else None,
        })
    return {"seeds": seeds, "n_pos": n_pos, "runs": runs, "rows": rows}


def markdown_table(report: dict) -> str:
    def cell(v):
        return "-" if v is None else str(v)

    lines = [
        "| type | planted | found | precision | recall | FP | collateral | FP on clean |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in report["rows"]:
        lines.append(f"| {r['type']} | {r['injected']} | {r['detected']} | {cell(r['precision'])} "
                     f"| {cell(r['recall'])} | {r['fp']} | {r['collateral']} | {r['clean_fp']} |")
    lines.append("")
    lines.append("| seed | invoices | findings | clean invoices | clean findings | Benford MAD "
                 "(noise-only MAD) | clean MAD |")
    lines.append("|---:|---:|---:|---:|---:|---:|---:|")
    for run in report["runs"]:
        lines.append(f"| {run['seed']} | {run['invoices']} | {run['findings']} | "
                     f"{run['clean_invoices']} | {run['clean_findings']} | {run['benford_mad']} "
                     f"({run['benford_noise_mad']}) | {run['clean_benford_mad']} |")
    return "\n".join(lines)
