from __future__ import annotations

from datetime import date
from decimal import Decimal

from ap_match.models import Dataset, InvoiceLine, Payment, POLine, Receipt, Vendor

D = Decimal
DAY = date(2026, 3, 2)  # a Monday


def po(number: str, line: str = "1", qty="10", price="100", uom="EA", item="ITEM",
       vendor="V1", match_type="3way") -> POLine:
    return POLine(number, line, vendor, D(qty), D(price), uom, item, "", DAY, match_type)


def rc(number: str, line: str = "1", qty="10", uom="", day: date = DAY, rid: str = "") -> Receipt:
    return Receipt(rid or f"R-{number}-{line}-{qty}-{day}", number, line, D(qty), uom, day)


def il(invoice_id: str, po_number: str = "", po_line: str = "1", qty="10", price="100", uom="",
       amount=None, line_type="goods", vendor="V1", number: str | None = None,
       day: date = DAY, posting: date | None = None) -> InvoiceLine:
    q = None if qty is None else D(qty)
    p = None if price is None else D(price)
    amt = D(amount) if amount is not None else (q * p).quantize(D("0.01"))
    return InvoiceLine(invoice_id, number or invoice_id, vendor, day, amt, posting or day,
                       po_number, po_line if po_number else "", line_type, "", q, uom, p)


def vendor(vid: str, name: str = "", address: str = "", tax_id: str = "11-1111111",
           bank: str = "", created: date | None = None, bank_changed: date | None = None) -> Vendor:
    return Vendor(vid, name or f"Vendor {vid}", address or f"{vid[-1]}1 Example Street",
                  tax_id, bank or f"BANK-{vid}", created, bank_changed)


def pay(pid: str, vid: str, amount: str, day: date, invoice_id: str = "",
        bank: str = "") -> Payment:
    return Payment(pid, vid, D(amount), day, invoice_id, "", bank)


def dataset(**kw) -> Dataset:
    return Dataset(**kw)
