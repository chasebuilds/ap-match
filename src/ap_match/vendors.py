"""Vendor master checks."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import timedelta
from difflib import SequenceMatcher
from itertools import combinations

from .config import Config
from .match import amount_points
from .models import Dataset, Finding, Vendor
from .money import fmt_money

_SUFFIXES = {
    "inc", "incorporated", "llc", "ltd", "limited", "co", "corp", "corporation", "company",
    "the", "plc", "lp", "llp", "pllc", "gmbh",
}
_ADDR_ABBR = {
    "street": "st", "avenue": "ave", "road": "rd", "boulevard": "blvd", "drive": "dr",
    "suite": "ste", "lane": "ln", "court": "ct", "place": "pl", "highway": "hwy",
    "north": "n", "south": "s", "east": "e", "west": "w", "apartment": "apt", "number": "",
}
_PO_BOX = re.compile(r"^\s*(p\.?\s*o\.?\s*box|post\s+office\s+box|pob)\b", re.IGNORECASE)
_PLACEHOLDER_TAX = re.compile(r"^(n/?a|none|null|unknown|tbd|pending|-+|0+|9+)$", re.IGNORECASE)


def normalize_name(name: str) -> str:
    text = name.lower().replace("&", " and ")
    text = re.sub("[.'" + chr(0x2019) + "]", "", text)  # periods, straight and curly apostrophes
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(t for t in text.split() if t not in _SUFFIXES)


def normalize_address(address: str) -> str:
    text = re.sub(r"[^a-z0-9]+", " ", address.lower())
    return " ".join(_ADDR_ABBR.get(t, t) for t in text.split() if _ADDR_ABBR.get(t, t))


def _alnum(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", text).upper()


def names_similar(a: str, b: str) -> bool:
    na, nb = normalize_name(a), normalize_name(b)
    if not na or not nb:
        return False
    if na == nb or na.replace(" ", "") == nb.replace(" ", ""):
        return True
    return min(len(na), len(nb)) >= 6 and SequenceMatcher(None, na, nb).ratio() >= 0.9


def is_po_box(address: str) -> bool:
    return bool(_PO_BOX.match(address or ""))


def tax_id_missing(tax_id: str) -> bool:
    cleaned = _alnum(tax_id)
    return not cleaned or bool(_PLACEHOLDER_TAX.match(tax_id.strip())) or bool(
        _PLACEHOLDER_TAX.match(cleaned))


def _dup_findings(vendors: list[Vendor]) -> list[Finding]:
    pairs: dict[tuple[str, str], list[tuple[int, str]]] = defaultdict(list)
    by_id = {v.vendor_id: v for v in vendors}

    def bucket(key_fn, label: str, points: int) -> None:
        groups: dict[str, list[Vendor]] = defaultdict(list)
        for v in vendors:
            key = key_fn(v)
            if key:
                groups[key].append(v)
        for group in groups.values():
            for a, b in combinations(group, 2):
                pair = tuple(sorted((a.vendor_id, b.vendor_id)))
                pairs[pair].append((points, label.format(a=a, b=b)))

    bucket(lambda v: _alnum(v.tax_id) if not tax_id_missing(v.tax_id) else "", "same tax id", 45)
    bucket(lambda v: _alnum(v.bank_account), "same bank account", 45)
    bucket(lambda v: normalize_address(v.address) if not is_po_box(v.address) else "",
           "same address", 30)
    bucket(lambda v: normalize_address(v.address) if is_po_box(v.address) else "",
           "same PO box", 30)
    for a, b in combinations(vendors, 2):
        if names_similar(a.name, b.name):
            pair = tuple(sorted((a.vendor_id, b.vendor_id)))
            pairs[pair].append((40, f"similar names {a.name!r} and {b.name!r}"))

    out = []
    for (ia, ib), hits in pairs.items():
        score = min(100, sum(p for p, _ in hits))
        reasons = [r for _, r in hits]
        a, b = by_id[ia], by_id[ib]
        newer, older = sorted((a, b), key=lambda v: (v.created_date is not None,
                                                     v.created_date, v.vendor_id), reverse=True)
        out.append(Finding(
            "vendor_duplicate", "high" if score >= 60 else ("medium" if score >= 40 else "low"),
            score, "Possible duplicate vendor",
            f"{newer.vendor_id} ({newer.name}) and {older.vendor_id} ({older.name}): "
            + "; ".join(reasons) + ".",
            (newer.vendor_id, older.vendor_id), newer.vendor_id, None, reasons))
    return out


def check_vendors(ds: Dataset, cfg: Config) -> list[Finding]:
    findings = _dup_findings(ds.vendors)
    by_id = {v.vendor_id: v for v in ds.vendors}
    for v in ds.vendors:
        if tax_id_missing(v.tax_id):
            findings.append(Finding(
                "vendor_missing_tax_id", "medium", 40, "Vendor has no tax id",
                f"{v.vendor_id} ({v.name}) has no usable tax id ({v.tax_id!r}). Collect a W-9 "
                "or equivalent before paying.", (v.vendor_id,), v.vendor_id))
        if is_po_box(v.address):
            findings.append(Finding(
                "vendor_po_box", "low", 30, "Vendor address is a PO box only",
                f"{v.vendor_id} ({v.name}) lists only {v.address!r}; there is no street "
                "address to verify.", (v.vendor_id,), v.vendor_id))

    window = timedelta(days=cfg.bank_change_days)
    same_day_seen: set[str] = set()
    for p in sorted(ds.payments, key=lambda x: (x.payment_date, x.payment_id)):
        v = by_id.get(p.vendor_id)
        if v is None:
            continue
        changed = v.bank_changed_date
        if (changed and p.amount >= cfg.large_payment
                and timedelta(0) <= p.payment_date - changed <= window):
            days = (p.payment_date - changed).days
            findings.append(Finding(
                "vendor_bank_change", "high", min(100, 65 + amount_points(p.amount, 20)),
                "Bank details changed shortly before a large payment",
                f"{v.vendor_id} ({v.name}) changed bank details on {changed.isoformat()}, "
                f"{days} day(s) before payment {p.payment_id} of {fmt_money(p.amount)} on "
                f"{p.payment_date.isoformat()}. Confirm the change by phone using a number "
                "already on file.", (v.vendor_id, p.payment_id), v.vendor_id, p.amount))
        if (v.created_date and p.payment_date == v.created_date
                and v.vendor_id not in same_day_seen):
            same_day_seen.add(v.vendor_id)
            findings.append(Finding(
                "vendor_same_day_paid", "high", min(100, 60 + amount_points(p.amount, 20)),
                "Vendor created and paid the same day",
                f"{v.vendor_id} ({v.name}) was created on {v.created_date.isoformat()} and "
                f"payment {p.payment_id} of {fmt_money(p.amount)} went out the same day.",
                (v.vendor_id, p.payment_id), v.vendor_id, p.amount))
    return findings
