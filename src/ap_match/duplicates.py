"""Duplicate invoice detection: exact, normalized-number, same-amount-in-window, cross-vendor."""

from __future__ import annotations

import re
from collections import defaultdict
from itertools import combinations

from .config import Config
from .match import amount_points
from .models import Dataset, Finding, Invoice
from .money import fmt_money

# Characters OCR and typists confuse with digits, applied only to the numeric part.
_OCR = str.maketrans({"O": "0", "I": "1", "L": "1", "|": "1"})
_MAX_BUCKET = 200


def canonical_number(raw: str) -> str:
    """Exact comparison form: upper case, whitespace removed."""
    return re.sub(r"\s+", "", raw.upper())


def normalize_number(raw: str) -> str:
    """Loose form: drop punctuation and a leading letter prefix, fix O/0 and I/1, drop
    leading zeros.

    INV-0012, inv 12, #0012 and 12 all become "12"; INV-OO12 also becomes "12".
    """
    text = re.sub(r"[^A-Z0-9|]", "", raw.upper())
    match = re.match(r"^([A-Z]*)(.*)$", text)
    prefix, rest = match.group(1), match.group(2)
    if not rest:
        # all letters: keep it, but still fold OCR look-alikes
        rest = prefix
    rest = rest.translate(_OCR)
    stripped = rest.lstrip("0")
    return stripped or ("0" if rest else "")


def number_keys(raw: str) -> set[str]:
    """Every loose form of an invoice number used for matching.

    The prefix strip in normalize_number is greedy, so an OCR'd "I" or "O" right after a
    letter prefix ("AI799" for "A1799") ends up in the prefix. The second form moves
    trailing O/I/L characters of the prefix back into the number.
    """
    keys = {normalize_number(raw)}
    text = re.sub(r"[^A-Z0-9|]", "", raw.upper())
    match = re.match(r"^([A-Z]*?)([OIL|]+)([0-9].*)$", text)
    if match:
        keys.add(normalize_number(match.group(1) + "-" + "0" + match.group(2) + match.group(3)))
    keys.discard("")
    return keys


def one_edit_apart(a: str, b: str) -> bool:
    """True for one substitution, insertion, deletion or adjacent transposition."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diffs = [k for k in range(len(a)) if a[k] != b[k]]
        if len(diffs) == 1:
            return True
        return (len(diffs) == 2 and diffs[1] == diffs[0] + 1
                and a[diffs[0]] == b[diffs[1]] and a[diffs[1]] == b[diffs[0]])
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    return any(long_[:k] + long_[k + 1:] == short for k in range(len(long_)))


def _vendor_banks(ds: Dataset) -> dict[str, str]:
    return {v.vendor_id: v.bank_account for v in ds.vendors}


def _paid_banks(ds: Dataset) -> dict[str, set[str]]:
    out: dict[str, set[str]] = defaultdict(set)
    for p in ds.payments:
        if p.invoice_id and p.bank_account:
            out[p.invoice_id].add(p.bank_account)
    return out


def score_pair(a: Invoice, b: Invoice, cfg: Config, banks: dict[str, str],
               paid: dict[str, set[str]]) -> tuple[str, int, list[str]] | None:
    """Return (type, score, reasons) for a suspicious pair, or None."""
    same_vendor = a.vendor_id == b.vendor_id
    raw_eq = canonical_number(a.invoice_number) == canonical_number(b.invoice_number)
    na, nb = normalize_number(a.invoice_number), normalize_number(b.invoice_number)
    shared = number_keys(a.invoice_number) & number_keys(b.invoice_number)
    norm_eq = bool(shared)
    if shared and na not in shared:
        na = min(shared)
    near_number = len(na) >= 3 and one_edit_apart(na, nb)
    amt_eq = a.total == b.total
    big = max(abs(a.total), abs(b.total))
    amt_close = not amt_eq and big > 0 and abs(a.total - b.total) <= big / 50
    days = abs((a.invoice_date - b.invoice_date).days)
    in_window = days <= cfg.dup_window_days
    reasons: list[str] = []

    def money_reasons() -> int:
        pts = 0
        if amt_eq:
            reasons.append(f"same total {fmt_money(a.total)}")
            pts += 25
        elif amt_close:
            reasons.append(f"totals within 2% ({fmt_money(a.total)} vs {fmt_money(b.total)})")
            pts += 10
        if in_window:
            reasons.append(f"dated {days} day(s) apart")
            pts += 10
        if a.po_numbers and a.po_numbers == b.po_numbers:
            reasons.append(f"same PO {', '.join(sorted(a.po_numbers))}")
            pts += 5
        bank_sets = paid.get(a.invoice_id, set()) | paid.get(b.invoice_id, set())
        if len(bank_sets) > 1:
            reasons.append("paid to different bank accounts")
            pts += 10
        return pts

    if same_vendor and raw_eq:
        reasons.append(f"same vendor and identical invoice number {a.invoice_number!r}")
        return "dup_exact", min(100, 70 + money_reasons()), reasons
    if same_vendor and norm_eq:
        reasons.append(f"invoice numbers {a.invoice_number!r} and {b.invoice_number!r} "
                       f"both normalize to {na!r}")
        return "dup_fuzzy_number", min(100, 40 + money_reasons()), reasons
    if same_vendor and near_number and amt_eq:
        reasons.append(f"invoice numbers {a.invoice_number!r} and {b.invoice_number!r} differ "
                       "by one character")
        return "dup_fuzzy_number", min(100, 35 + money_reasons()), reasons
    if not same_vendor and norm_eq and (amt_eq or amt_close):
        reasons.append(f"different vendors {a.vendor_id} and {b.vendor_id} with matching "
                       f"invoice number {na!r}")
        score = 35 + money_reasons()
        ba, bb = banks.get(a.vendor_id, ""), banks.get(b.vendor_id, "")
        if ba and bb and ba != bb:
            reasons.append("vendor master bank accounts differ")
            score += 10
        return "dup_cross_vendor", min(100, score), reasons
    if same_vendor and amt_eq and in_window:
        reasons.insert(0, "same vendor, different invoice numbers")
        return "dup_amount_window", min(100, 25 + money_reasons()), reasons
    return None


def find_duplicates(ds: Dataset, cfg: Config, invoices: list[Invoice] | None = None
                    ) -> list[Finding]:
    invoices = invoices if invoices is not None else ds.invoices()
    banks, paid = _vendor_banks(ds), _paid_banks(ds)
    by_number: dict[str, list[Invoice]] = defaultdict(list)
    by_vendor_amount: dict[tuple, list[Invoice]] = defaultdict(list)
    for inv in invoices:
        for key in number_keys(inv.invoice_number):
            by_number[key].append(inv)
        by_vendor_amount[(inv.vendor_id, inv.total)].append(inv)

    seen: set[tuple[str, str]] = set()
    findings: list[Finding] = []
    for bucket in [*by_number.values(), *by_vendor_amount.values()]:
        if len(bucket) < 2 or len(bucket) > _MAX_BUCKET:
            continue
        for a, b in combinations(bucket, 2):
            pair = tuple(sorted((a.invoice_id, b.invoice_id)))
            if pair in seen:
                continue
            seen.add(pair)
            hit = score_pair(a, b, cfg, banks, paid)
            if hit is None:
                continue
            kind, score, reasons = hit
            if score < cfg.dup_min_score:
                continue
            first, later = sorted((a, b), key=lambda x: (x.invoice_date, x.invoice_id))
            findings.append(Finding(
                type=kind,
                severity="high" if score >= 80 else "medium",
                score=min(100, score + amount_points(later.total, 5)),
                title={"dup_exact": "Exact duplicate invoice",
                       "dup_fuzzy_number": "Likely duplicate (number variant)",
                       "dup_amount_window": "Possible duplicate (same amount, close dates)",
                       "dup_cross_vendor": "Same invoice under two vendors"}[kind],
                explanation=f"{later.invoice_id} ({later.invoice_number}, "
                            f"{later.invoice_date.isoformat()}) looks like a copy of "
                            f"{first.invoice_id} ({first.invoice_number}, "
                            f"{first.invoice_date.isoformat()}): " + "; ".join(reasons) + ".",
                keys=(later.invoice_id, first.invoice_id),
                vendor_id=later.vendor_id,
                amount=later.total,
                reasons=reasons,
            ))
    return findings
