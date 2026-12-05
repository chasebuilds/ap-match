"""Run every check over a dataset and collect one result."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from .analytics import (
    BenfordResult,
    benford_finding,
    benford_first_two,
    off_day_postings,
    round_amounts,
    threshold_tests,
)
from .config import Config
from .duplicates import find_duplicates
from .match import LineResult, run_match
from .models import SEVERITIES, Dataset, Finding
from .vendors import check_vendors


@dataclass
class Result:
    as_of: date
    lines: list[LineResult]
    findings: list[Finding]
    benford: BenfordResult
    summary: dict
    sources: dict[str, str]
    config: Config


def analyze(ds: Dataset, cfg: Config) -> Result:
    dates = ds.all_dates()
    as_of = cfg.as_of or (max(dates) if dates else date.today())
    invoices = ds.invoices()
    lines, findings = run_match(ds, cfg, as_of)
    findings += find_duplicates(ds, cfg, invoices)
    findings += check_vendors(ds, cfg)
    benford = benford_first_two([i.total for i in invoices], cfg.benford_min_amount)
    findings += round_amounts(invoices, cfg)
    findings += threshold_tests(invoices, cfg)
    findings += off_day_postings(ds, invoices, cfg)
    population = benford_finding(benford)
    if population:
        findings.append(population)

    rank = {s: i for i, s in enumerate(SEVERITIES)}
    findings.sort(key=lambda f: (-f.score, rank.get(f.severity, 9), f.type, f.keys))
    for n, f in enumerate(findings, 1):
        f.id = f"EX-{n:04d}"

    flagged = sum((f.amount for f in findings
                   if f.amount is not None and f.severity in ("high", "medium")
                   and f.type != "received_not_invoiced"), Decimal(0))
    summary = {
        "invoices": len(invoices),
        "invoice_total": sum((i.total for i in invoices), Decimal(0)),
        "po_lines": len(lines),
        "vendors": len(ds.vendors),
        "payments": len(ds.payments),
        "findings": len(findings),
        "by_severity": dict(Counter(f.severity for f in findings)),
        "by_type": dict(Counter(f.type for f in findings).most_common()),
        "by_category": dict(Counter(f.category for f in findings)),
        "line_status": dict(Counter(r.status for r in lines).most_common()),
        "flagged_amount": abs(flagged),
    }
    return Result(as_of, lines, findings, benford, summary, dict(ds.sources), cfg)
