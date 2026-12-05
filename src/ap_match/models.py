"""Plain data records. Money and quantities are Decimal, dates are datetime.date."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

GOODS, SERVICE, FREIGHT, TAX = "goods", "service", "freight", "tax"
LINE_TYPES = (GOODS, SERVICE, FREIGHT, TAX)


@dataclass(frozen=True)
class Vendor:
    vendor_id: str
    name: str
    address: str = ""
    tax_id: str = ""
    bank_account: str = ""
    created_date: date | None = None
    bank_changed_date: date | None = None


@dataclass(frozen=True)
class POLine:
    po_number: str
    line: str
    vendor_id: str
    qty: Decimal
    unit_price: Decimal
    uom: str = "EA"
    item: str = ""
    description: str = ""
    po_date: date | None = None
    match_type: str = "3way"

    @property
    def key(self) -> str:
        return f"{self.po_number}/{self.line}"


@dataclass(frozen=True)
class Receipt:
    receipt_id: str
    po_number: str
    line: str
    qty: Decimal
    uom: str = ""
    receipt_date: date | None = None

    @property
    def po_key(self) -> str:
        return f"{self.po_number}/{self.line}"


@dataclass(frozen=True)
class InvoiceLine:
    invoice_id: str
    invoice_number: str
    vendor_id: str
    invoice_date: date
    amount: Decimal
    posting_date: date | None = None
    po_number: str = ""
    po_line: str = ""
    line_type: str = GOODS
    description: str = ""
    qty: Decimal | None = None
    uom: str = ""
    unit_price: Decimal | None = None

    @property
    def po_key(self) -> str:
        return f"{self.po_number}/{self.po_line or '1'}"


@dataclass(frozen=True)
class Invoice:
    invoice_id: str
    invoice_number: str
    vendor_id: str
    invoice_date: date
    posting_date: date
    total: Decimal
    lines: tuple[InvoiceLine, ...]

    @property
    def po_numbers(self) -> frozenset[str]:
        return frozenset(line.po_number for line in self.lines if line.po_number)


@dataclass(frozen=True)
class Payment:
    payment_id: str
    vendor_id: str
    amount: Decimal
    payment_date: date
    invoice_id: str = ""
    invoice_number: str = ""
    bank_account: str = ""


@dataclass
class Dataset:
    vendors: list[Vendor] = field(default_factory=list)
    po_lines: list[POLine] = field(default_factory=list)
    receipts: list[Receipt] = field(default_factory=list)
    invoice_lines: list[InvoiceLine] = field(default_factory=list)
    payments: list[Payment] = field(default_factory=list)
    sources: dict[str, str] = field(default_factory=dict)

    def invoices(self) -> list[Invoice]:
        grouped: dict[str, list[InvoiceLine]] = {}
        for line in self.invoice_lines:
            grouped.setdefault(line.invoice_id, []).append(line)
        out = []
        for invoice_id, lines in grouped.items():
            first = lines[0]
            out.append(
                Invoice(
                    invoice_id=invoice_id,
                    invoice_number=first.invoice_number,
                    vendor_id=first.vendor_id,
                    invoice_date=first.invoice_date,
                    posting_date=first.posting_date or first.invoice_date,
                    total=sum((line.amount for line in lines), Decimal(0)),
                    lines=tuple(lines),
                )
            )
        return out

    def all_dates(self) -> list[date]:
        found: list[date | None] = [p.po_date for p in self.po_lines]
        found += [r.receipt_date for r in self.receipts]
        found += [i.invoice_date for i in self.invoice_lines]
        found += [i.posting_date for i in self.invoice_lines]
        found += [p.payment_date for p in self.payments]
        return [d for d in found if d is not None]


SEVERITIES = ("high", "medium", "low")


@dataclass
class Finding:
    """One exception on the worklist.

    keys: the record ids involved (invoice ids, PO line keys "PO/line", vendor ids,
    payment ids). The first key is the record to look at first.
    """

    type: str
    severity: str
    score: int
    title: str
    explanation: str
    keys: tuple[str, ...]
    vendor_id: str = ""
    amount: Decimal | None = None
    reasons: list[str] = field(default_factory=list)
    id: str = ""

    @property
    def category(self) -> str:
        return CATEGORY.get(self.type, "other")


CATEGORY = {
    "price_variance": "match",
    "qty_variance": "match",
    "invoiced_not_received": "match",
    "received_not_invoiced": "match",
    "no_po": "match",
    "vendor_mismatch": "match",
    "orphan_receipt": "match",
    "unknown_uom": "match",
    "dup_exact": "duplicates",
    "dup_fuzzy_number": "duplicates",
    "dup_amount_window": "duplicates",
    "dup_cross_vendor": "duplicates",
    "vendor_duplicate": "vendors",
    "vendor_missing_tax_id": "vendors",
    "vendor_bank_change": "vendors",
    "vendor_po_box": "vendors",
    "vendor_same_day_paid": "vendors",
    "benford_nonconformity": "analytics",
    "round_amount": "analytics",
    "threshold_split": "analytics",
    "just_under_threshold": "analytics",
    "off_day_posting": "analytics",
}
