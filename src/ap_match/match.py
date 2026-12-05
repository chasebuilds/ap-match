"""Line-level three-way (PO, receipt, invoice) and two-way (PO, invoice) matching."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from .config import Config
from .models import FREIGHT, TAX, Dataset, Finding, InvoiceLine, POLine
from .money import cents, fmt_money, plain

ZERO = Decimal(0)

STATUS_ORDER = (
    "invoiced_not_received",
    "qty_variance",
    "price_variance",
    "received_not_invoiced",
    "matched",
    "open",
)


def amount_points(amount: Decimal | None, cap: int = 25) -> int:
    """Up to `cap` extra score points that grow with the log of the amount."""
    if not amount:
        return 0
    return min(cap, int(5 * (abs(amount) + 1).log10()))


@dataclass
class LineResult:
    key: str
    po_number: str
    line: str
    vendor_id: str
    item: str
    match_type: str
    uom: str
    ordered: Decimal
    received: Decimal
    invoiced: Decimal
    po_price: Decimal
    invoiced_amount: Decimal = ZERO
    invoice_ids: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    status: str = "open"
    note: str = ""

    def to_dict(self) -> dict:
        return {
            "key": self.key, "po_number": self.po_number, "line": self.line,
            "vendor_id": self.vendor_id, "item": self.item, "match_type": self.match_type,
            "uom": self.uom, "ordered": plain(self.ordered), "received": plain(self.received),
            "invoiced": plain(self.invoiced), "po_price": plain(self.po_price),
            "invoiced_amount": plain(cents(self.invoiced_amount)),
            "open_qty": plain(max(ZERO, self.ordered - max(self.received, self.invoiced))),
            "invoice_ids": self.invoice_ids, "flags": self.flags, "status": self.status,
            "note": self.note,
        }


def _finding(type_: str, severity: str, base: int, title: str, why: str, keys, vendor: str,
             amount: Decimal | None) -> Finding:
    return Finding(type_, severity, min(100, base + amount_points(amount)), title, why,
                   tuple(keys), vendor, None if amount is None else cents(amount))


def run_match(ds: Dataset, cfg: Config, as_of: date) -> tuple[list[LineResult], list[Finding]]:
    findings: list[Finding] = []
    po_by_key: dict[str, POLine] = {}
    po_numbers: set[str] = set()
    for po in ds.po_lines:
        po_by_key[po.key] = po
        po_numbers.add(po.po_number)

    results = {
        key: LineResult(key, po.po_number, po.line, po.vendor_id, po.item, po.match_type,
                        po.uom, po.qty, ZERO, ZERO, po.unit_price)
        for key, po in po_by_key.items()
    }
    receipts_by_key: dict[str, list[tuple[date | None, Decimal]]] = defaultdict(list)

    for rc in ds.receipts:
        po = po_by_key.get(rc.po_key)
        if po is None:
            findings.append(_finding(
                "orphan_receipt", "low", 20, "Receipt for unknown PO line",
                f"Receipt {rc.receipt_id} points at {rc.po_key}, which is not in the PO file.",
                (rc.receipt_id, rc.po_key), "", None))
            continue
        factor = cfg.uom_factor(po.item, rc.uom or po.uom, po.uom)
        if factor is None:
            findings.append(_finding(
                "unknown_uom", "medium", 40, "Receipt unit cannot be converted",
                f"Receipt {rc.receipt_id} is in {rc.uom}, PO line {po.key} is in {po.uom}; "
                "add a [[uom]] rule.", (rc.receipt_id, po.key), po.vendor_id, None))
            continue
        qty = rc.qty * factor
        results[po.key].received += qty
        receipts_by_key[po.key].append((rc.receipt_date, qty))

    charges: dict[str, list[InvoiceLine]] = defaultdict(list)
    base_amount: dict[str, Decimal] = defaultdict(Decimal)
    invoice_vendor: dict[str, str] = {}

    for il in ds.invoice_lines:
        invoice_vendor[il.invoice_id] = il.vendor_id
        if il.line_type in (FREIGHT, TAX):
            if il.po_number and il.po_key in po_by_key:
                _apply_po_line(il, po_by_key[il.po_key], results, cfg, findings)
            else:
                charges[il.invoice_id].append(il)
            continue
        base_amount[il.invoice_id] += il.amount
        if not il.po_number:
            findings.append(_finding(
                "no_po", "medium", 45, "Invoice line without a PO",
                f"Invoice {il.invoice_number} ({il.invoice_id}) has a {il.line_type} line of "
                f"{fmt_money(il.amount)} with no PO reference.",
                (il.invoice_id,), il.vendor_id, il.amount))
            continue
        po = po_by_key.get(il.po_key)
        if po is None:
            what = "PO" if il.po_number not in po_numbers else "PO line"
            findings.append(_finding(
                "no_po", "high", 55, f"Invoice cites a {what} that does not exist",
                f"Invoice {il.invoice_number} ({il.invoice_id}) cites {il.po_key}; "
                f"that {what} is not in the PO file.",
                (il.invoice_id, il.po_key), il.vendor_id, il.amount))
            continue
        if po.vendor_id != il.vendor_id:
            findings.append(_finding(
                "vendor_mismatch", "high", 60, "Invoice vendor differs from PO vendor",
                f"Invoice {il.invoice_number} is from {il.vendor_id} but {po.key} was issued to "
                f"{po.vendor_id}.", (il.invoice_id, po.key), il.vendor_id, il.amount))
        _apply_po_line(il, po, results, cfg, findings)

    for invoice_id, lines in charges.items():
        _check_charges(invoice_id, invoice_vendor[invoice_id], lines, base_amount[invoice_id],
                       cfg, findings)

    for key, res in results.items():
        _status(res, receipts_by_key.get(key, []), cfg, as_of, findings)

    order = {s: i for i, s in enumerate(STATUS_ORDER)}
    lines = sorted(results.values(), key=lambda r: (order[r.status], r.key))
    return lines, findings


def _apply_po_line(il: InvoiceLine, po: POLine, results: dict[str, LineResult], cfg: Config,
                   findings: list[Finding]) -> None:
    res = results[po.key]
    res.invoice_ids.append(il.invoice_id)
    res.invoiced_amount += il.amount
    tol = cfg.tolerance_for(po.vendor_id)
    if po.match_type == "2way" or il.qty is None:
        # Two-way: compare money only; quantity follows from amount / PO price.
        if po.unit_price:
            res.invoiced += il.amount / po.unit_price
        return
    factor = cfg.uom_factor(po.item, il.uom or po.uom, po.uom)
    if factor is None:
        findings.append(_finding(
            "unknown_uom", "medium", 40, "Invoice unit cannot be converted",
            f"Invoice {il.invoice_number} bills {il.uom}, {po.key} is in {po.uom}; add a [[uom]] "
            "rule.", (il.invoice_id, po.key), il.vendor_id, il.amount))
        return
    qty = il.qty * factor
    res.invoiced += qty
    price = il.unit_price if il.unit_price is not None else (il.amount / il.qty if il.qty else ZERO)
    price_in_po_uom = price / factor
    diff = price_in_po_uom - po.unit_price
    allowed = tol.price_allowed(po.unit_price)
    if abs(diff) > allowed:
        if "price_variance" not in res.flags:
            res.flags.append("price_variance")
        impact = diff * qty
        unit_note = f" ({plain(price)} per {il.uom})" if factor != 1 else ""
        findings.append(_finding(
            "price_variance", "high" if abs(impact) >= 500 else "medium", 50,
            "Unit price differs from PO",
            f"Invoice {il.invoice_number} bills {plain(cents(price_in_po_uom))} per {po.uom}"
            f"{unit_note} on {po.key}; PO price is {plain(po.unit_price)}. Difference "
            f"{plain(cents(diff))} per {po.uom} exceeds the allowed {plain(cents(allowed))} "
            f"(larger of {plain(tol.price_pct)}% and {plain(tol.price_abs)}). "
            f"Impact {fmt_money(impact)}.",
            (il.invoice_id, po.key), po.vendor_id, impact))


def _check_charges(invoice_id: str, vendor_id: str, lines: list[InvoiceLine], base: Decimal,
                   cfg: Config, findings: list[Finding]) -> None:
    number = lines[0].invoice_number
    freight = sum((x.amount for x in lines if x.line_type == FREIGHT), ZERO)
    tax = [x for x in lines if x.line_type == TAX]
    cap = cents(base * cfg.freight_max_pct / 100)
    if freight > cap:
        findings.append(_finding(
            "price_variance", "medium", 45, "Freight above allowance",
            f"Invoice {number} charges freight {fmt_money(freight)}, above "
            f"{plain(cfg.freight_max_pct)}% of the goods and services subtotal "
            f"({fmt_money(cap)}).", (invoice_id,), vendor_id, freight - cap))
    if tax and cfg.tax_rate_pct is not None:
        billed = sum((x.amount for x in tax), ZERO)
        expected = cents(base * cfg.tax_rate_pct / 100)
        if abs(billed - expected) > cfg.tax_tolerance_abs:
            findings.append(_finding(
                "price_variance", "medium", 45, "Tax does not match the configured rate",
                f"Invoice {number} bills tax {fmt_money(billed)}; {plain(cfg.tax_rate_pct)}% of "
                f"the taxable subtotal {fmt_money(base)} is {fmt_money(expected)}.",
                (invoice_id,), vendor_id, billed - expected))


def _status(res: LineResult, receipts: list[tuple[date | None, Decimal]], cfg: Config,
            as_of: date, findings: list[Finding]) -> None:
    tol = cfg.tolerance_for(res.vendor_id)
    ids = tuple(dict.fromkeys(res.invoice_ids))
    keys = (res.key, *ids)
    o, r, i = res.ordered, res.received, res.invoiced
    u = res.uom

    if res.match_type == "2way":
        po_amount = res.ordered * res.po_price
        allowed = tol.price_allowed(po_amount)
        if res.invoiced_amount - po_amount > allowed:
            res.flags.append("price_variance")
            over = res.invoiced_amount - po_amount
            findings.append(_finding(
                "price_variance", "high" if over >= 500 else "medium", 50,
                "Billed more than the PO amount (two-way)",
                f"{res.key} is a two-way (no receipt) line for {fmt_money(po_amount)}; invoices "
                f"{', '.join(ids)} bill {fmt_money(res.invoiced_amount)}, over by "
                f"{fmt_money(over)} (allowed {fmt_money(allowed)}).",
                keys, res.vendor_id, over))
        res.status = res.flags[0] if res.flags else ("matched" if i > 0 else "open")
        return

    if i > 0 and r == 0:
        res.flags.insert(0, "invoiced_not_received")
        findings.append(_finding(
            "invoiced_not_received", "high", 60, "Invoiced but nothing received",
            f"{res.key}: {plain(i)} {u} invoiced on {', '.join(ids)} with no receipt on file.",
            keys, res.vendor_id, res.invoiced_amount))
    else:
        problems = []
        if i - r > tol.qty_allowed(r):
            problems.append(f"invoiced {plain(i)} {u} but received {plain(r)}")
        if i - o > tol.qty_allowed(o):
            problems.append(f"invoiced {plain(i)} {u} against {plain(o)} ordered")
        if r - o > tol.qty_allowed(o):
            problems.append(f"received {plain(r)} {u} against {plain(o)} ordered")
        if problems:
            res.flags.insert(0, "qty_variance")
            over = max(i - r, i - o, r - o)
            findings.append(_finding(
                "qty_variance", "high", 55, "Quantity mismatch",
                f"{res.key}: " + "; ".join(problems) + f" (allowed {plain(tol.qty_pct)}% or "
                f"{plain(tol.qty_abs)} {u}).", keys, res.vendor_id, over * res.po_price))

    uninvoiced = r - i
    if uninvoiced > tol.qty_allowed(r) and receipts:
        # FIFO: invoices cover the earliest receipts; the rest has been waiting since `since`.
        covered, since = i, None
        for when, qty in sorted(receipts, key=lambda x: x[0] or date.min):
            if covered >= qty:
                covered -= qty
                continue
            since = when
            break
        if since is not None and as_of - since > timedelta(days=cfg.rni_days):
            res.flags.append("received_not_invoiced")
            findings.append(_finding(
                "received_not_invoiced", "low", 30, "Received but not invoiced",
                f"{res.key}: {plain(uninvoiced)} {u} received (oldest uninvoiced receipt "
                f"{since.isoformat()}, {(as_of - since).days} days before {as_of.isoformat()}) "
                f"with no invoice. Accrue or chase the vendor.",
                keys, res.vendor_id, uninvoiced * res.po_price))

    if res.flags:
        res.status = res.flags[0]
    elif i > 0:
        res.status = "matched"
        notes = []
        if r - i > 0:
            notes.append(f"{plain(r - i)} {u} received, awaiting invoice")
        if max(r, i) < o:
            notes.append(f"{plain(o - max(r, i))} {u} not yet received")
        res.note = "; ".join(notes)
    else:
        res.status = "open"
        if r > 0:
            res.note = f"{plain(r)} {u} received, awaiting invoice"
