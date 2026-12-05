"""Outputs: exception worklist CSV, JSON, self-contained HTML report."""

from __future__ import annotations

import csv
import json
from datetime import date
from decimal import Decimal
from importlib import resources
from pathlib import Path

from . import __version__
from .models import Finding
from .money import cents, plain
from .pipeline import Result

WORKLIST_COLUMNS = ("id", "severity", "score", "category", "type", "title", "vendor_id",
                    "amount", "keys", "explanation")
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(text: str) -> str:
    """Stop spreadsheet apps from treating a text cell as a formula."""
    return "'" + text if text.startswith(_FORMULA_START) else text


def finding_dict(f: Finding) -> dict:
    return {
        "id": f.id, "severity": f.severity, "score": f.score, "category": f.category,
        "type": f.type, "title": f.title, "vendor_id": f.vendor_id,
        "amount": plain(cents(f.amount)) if f.amount is not None else None,
        "keys": list(f.keys), "explanation": f.explanation, "reasons": f.reasons,
    }


def _jsonable(value):
    if isinstance(value, Decimal):
        return plain(cents(value))
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_jsonable(v) for v in value]
    return value


def result_dict(result: Result) -> dict:
    cfg = result.config
    tol = cfg.tolerance
    return {
        "tool": "ap-match",
        "version": __version__,
        "as_of": result.as_of.isoformat(),
        "inputs": dict(result.sources),
        "settings": _jsonable({
            "qty_pct": tol.qty_pct, "qty_abs": tol.qty_abs, "price_pct": tol.price_pct,
            "price_abs": tol.price_abs, "vendor_overrides": sorted(cfg.vendor_tolerance),
            "freight_max_pct": cfg.freight_max_pct, "tax_rate_pct": cfg.tax_rate_pct,
            "rni_days": cfg.rni_days, "dup_window_days": cfg.dup_window_days,
            "dup_min_score": cfg.dup_min_score, "bank_change_days": cfg.bank_change_days,
            "large_payment": cfg.large_payment, "approval_threshold": cfg.approval_threshold,
            "split_window_days": cfg.split_window_days, "round_multiple": cfg.round_multiple,
            "holiday_calendar": cfg.holiday_calendar,
        }),
        "summary": _jsonable(result.summary),
        "findings": [finding_dict(f) for f in result.findings],
        "lines": [r.to_dict() for r in result.lines],
        "benford": result.benford.to_dict(),
    }


def write_csv(result: Result, path: Path) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(WORKLIST_COLUMNS)
        for f in result.findings:
            d = finding_dict(f)
            writer.writerow([
                d["id"], d["severity"], d["score"], d["category"], d["type"],
                safe_cell(d["title"]), safe_cell(d["vendor_id"]), d["amount"] or "",
                safe_cell(" ".join(d["keys"])), safe_cell(d["explanation"]),
            ])


def write_json(result: Result, path: Path) -> None:
    path.write_text(json.dumps(result_dict(result), indent=2) + "\n", encoding="utf-8")


def render_html(result: Result) -> str:
    template = resources.files("ap_match").joinpath("templates/report.html").read_text("utf-8")
    payload = json.dumps(result_dict(result), separators=(",", ":"))
    # Keep the JSON inert inside <script>: no "</script>", no HTML comment openers.
    payload = payload.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return template.replace("__AP_MATCH_DATA__", payload)


def write_html(result: Result, path: Path) -> None:
    path.write_text(render_html(result), encoding="utf-8")


def write_all(result: Result, out_dir: Path) -> dict[str, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = {
        "csv": out_dir / "exceptions.csv",
        "json": out_dir / "results.json",
        "html": out_dir / "report.html",
    }
    write_csv(result, paths["csv"])
    write_json(result, paths["json"])
    write_html(result, paths["html"])
    return paths
