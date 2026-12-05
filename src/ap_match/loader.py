"""Read CSV (or xlsx with the optional openpyxl extra) into typed records.

Columns are found by, in order: an explicit mapping in the config, then a list of
common header spellings compared after lowercasing and dropping punctuation.
"""

from __future__ import annotations

import csv
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from .config import Config
from .models import LINE_TYPES, Dataset, InvoiceLine, Payment, POLine, Receipt, Vendor
from .money import cents, parse_date, parse_decimal
from .paths import display_name


class LoadError(ValueError):
    pass


@dataclass(frozen=True)
class Field:
    name: str
    required: bool
    synonyms: tuple[str, ...]


def _f(name: str, required: bool, *synonyms: str) -> Field:
    return Field(name, required, (name, *synonyms))


SCHEMA: dict[str, tuple[Field, ...]] = {
    "vendors": (
        _f("vendor_id", True, "vendor", "vendor_no", "vendor_number", "supplier_id", "vendor_code"),
        _f("name", True, "vendor_name", "supplier_name", "supplier", "payee"),
        _f("address", False, "address1", "street", "remit_address", "remit_to"),
        _f("tax_id", False, "tin", "ein", "vat_id", "taxid", "tax_number", "vat_number"),
        _f("bank_account", False, "bank", "iban", "account_number", "bank_acct", "remit_account"),
        _f("created_date", False, "created", "date_created", "created_on", "setup_date"),
        _f("bank_changed_date", False, "bank_change_date", "bank_updated", "bank_changed"),
    ),
    "purchase_orders": (
        _f("po_number", True, "po", "po_no", "purchase_order", "po_num"),
        _f("line", False, "po_line", "line_no", "line_number"),
        _f("vendor_id", True, "vendor", "vendor_no", "supplier_id", "vendor_code"),
        _f("item", False, "sku", "item_code", "part_number", "item_no"),
        _f("description", False, "desc", "item_description"),
        _f("qty", True, "quantity", "qty_ordered", "ordered_qty", "order_qty"),
        _f("uom", False, "unit", "unit_of_measure", "units"),
        _f("unit_price", True, "price", "unit_cost", "cost"),
        _f("po_date", False, "date", "order_date"),
        _f("match_type", False, "match", "matching"),
    ),
    "receipts": (
        _f("receipt_id", False, "receipt", "grn", "receipt_no", "receiver"),
        _f("po_number", True, "po", "po_no", "purchase_order", "po_num"),
        _f("line", False, "po_line", "line_no", "line_number"),
        _f("qty", True, "quantity", "qty_received", "received_qty"),
        _f("uom", False, "unit", "unit_of_measure"),
        _f("receipt_date", False, "date", "received_date", "received_on"),
    ),
    "invoices": (
        _f("invoice_id", False, "doc_id", "document_id", "internal_id", "voucher", "voucher_id"),
        _f("invoice_number", True, "invoice_no", "inv_no", "invoice_num", "invoice", "inv_number"),
        _f("vendor_id", True, "vendor", "vendor_no", "supplier_id", "vendor_code"),
        _f("invoice_date", True, "inv_date", "date", "document_date"),
        _f("posting_date", False, "posted", "gl_date", "posted_date", "entry_date"),
        _f("po_number", False, "po", "po_no", "purchase_order", "po_num"),
        _f("po_line", False, "po_line_no", "po_line_number"),
        _f("line_type", False, "type", "category", "charge_type"),
        _f("description", False, "desc", "memo"),
        _f("qty", False, "quantity", "qty_invoiced", "invoiced_qty"),
        _f("uom", False, "unit", "unit_of_measure"),
        _f("unit_price", False, "price", "unit_cost"),
        _f("amount", False, "line_amount", "extended_amount", "line_total", "net_amount"),
    ),
    "payments": (
        _f("payment_id", True, "payment", "check_no", "check_number", "payment_no"),
        _f("vendor_id", True, "vendor", "vendor_no", "supplier_id", "vendor_code"),
        _f("amount", True, "paid_amount", "payment_amount"),
        _f("payment_date", True, "date", "paid_date", "check_date"),
        _f("invoice_id", False, "doc_id", "voucher", "voucher_id"),
        _f("invoice_number", False, "invoice_no", "inv_no", "invoice"),
        _f("bank_account", False, "bank", "iban", "account_number", "paid_to_account"),
    ),
}

FILE_STEMS = {
    "vendors": ("vendors", "vendor_master", "suppliers"),
    "purchase_orders": ("purchase_orders", "pos", "po_lines", "purchase_order_lines"),
    "receipts": ("receipts", "receiving", "goods_receipts"),
    "invoices": ("invoices", "invoice_lines", "ap_invoices"),
    "payments": ("payments", "disbursements", "checks"),
}


def norm_header(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text).lower())


def map_columns(table: str, headers: list[str], explicit: dict[str, str]) -> dict[str, str]:
    """Return {canonical field: header in file}. Raises LoadError for missing required fields."""
    by_norm = {norm_header(h): h for h in headers if h is not None}
    mapping: dict[str, str] = {}
    for fld in SCHEMA[table]:
        if fld.name in explicit:
            wanted = explicit[fld.name]
            if wanted not in headers:
                raise LoadError(f"{table}: configured column {wanted!r} for {fld.name} not found")
            mapping[fld.name] = wanted
            continue
        for syn in fld.synonyms:
            hit = by_norm.get(norm_header(syn))
            if hit is not None and hit not in mapping.values():
                mapping[fld.name] = hit
                break
    missing = [f.name for f in SCHEMA[table] if f.required and f.name not in mapping]
    derivable = {"qty", "unit_price"} <= set(mapping)
    if table == "invoices" and "amount" not in mapping and not derivable:
        missing.append("amount (or qty and unit_price)")
    if missing:
        raise LoadError(f"{table}: missing columns {missing}; found {headers}")
    return mapping


def _cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float):
        # openpyxl yields floats for numeric cells; repr is the shortest exact round-trip text.
        return repr(value)
    return str(value).strip()


def read_rows(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    if path.suffix.lower() == ".xlsx":
        try:
            import openpyxl
        except ImportError:
            raise LoadError(
                "xlsx input needs the optional extra: pip install ap-match[xlsx]") from None
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            rows = list(wb.worksheets[0].iter_rows(values_only=True))
        finally:
            wb.close()
        if not rows:
            return [], []
        headers = [_cell(h) for h in rows[0]]
        body = [
            {h: _cell(v) for h, v in zip(headers, row, strict=False)}
            for row in rows[1:]
            if any(v not in (None, "") for v in row)
        ]
        return headers, body
    with path.open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        headers = list(reader.fieldnames or [])
        body = [
            {k: (v or "").strip() for k, v in row.items() if k is not None}
            for row in reader
            if any((v or "").strip() for k, v in row.items() if k is not None)
        ]
    return headers, body


def find_file(data_dir: Path, table: str, cfg: Config) -> Path | None:
    if table in cfg.files:
        path = data_dir / cfg.files[table]
        if not path.is_file():
            raise LoadError(f"{table}: configured file {cfg.files[table]!r} not found")
        return path
    for stem in FILE_STEMS[table]:
        for ext in (".csv", ".xlsx"):
            path = data_dir / f"{stem}{ext}"
            if path.is_file():
                return path
    return None


class _Row:
    def __init__(self, table: str, number: int, row: dict[str, str], mapping: dict[str, str],
                 cfg: Config):
        self.where = f"{table} row {number}"
        self.row, self.mapping, self.cfg = row, mapping, cfg

    def s(self, name: str, default: str = "") -> str:
        header = self.mapping.get(name)
        return (self.row.get(header, "") if header else "") or default

    def _conv(self, name: str, fn: Callable[[str], object], required: bool):
        text = self.s(name)
        if not text:
            if required:
                raise LoadError(f"{self.where}: {name} is empty")
            return None
        try:
            return fn(text)
        except (TypeError, ValueError) as exc:
            raise LoadError(f"{self.where}: {name}: {exc}") from None

    def dec(self, name: str, required: bool = False) -> Decimal | None:
        return self._conv(name, parse_decimal, required)

    def day(self, name: str, required: bool = False) -> date | None:
        return self._conv(name, lambda t: parse_date(t, self.cfg.date_format), required)


def _rows(table: str, body: Iterable[dict[str, str]], mapping, cfg) -> Iterable[_Row]:
    for i, row in enumerate(body, start=2):
        yield _Row(table, i, row, mapping, cfg)


def _vendor(r: _Row) -> Vendor:
    return Vendor(r.s("vendor_id"), r.s("name"), r.s("address"), r.s("tax_id"),
                  r.s("bank_account"), r.day("created_date"), r.day("bank_changed_date"))


def _po(r: _Row) -> POLine:
    match_type = r.s("match_type", "3way").lower().replace("-", "").replace(" ", "")
    if match_type not in ("3way", "2way", "threeway", "twoway"):
        raise LoadError(f"{r.where}: match_type must be 3way or 2way")
    return POLine(
        po_number=r.s("po_number"), line=r.s("line", "1"), vendor_id=r.s("vendor_id"),
        qty=r.dec("qty", True), unit_price=r.dec("unit_price", True),
        uom=r.s("uom", "EA").upper(), item=r.s("item"), description=r.s("description"),
        po_date=r.day("po_date"), match_type="2way" if "2" in match_type or "two" in match_type
        else "3way",
    )


def _receipt(r: _Row, n: int) -> Receipt:
    return Receipt(r.s("receipt_id", f"RCV-AUTO-{n}"), r.s("po_number"), r.s("line", "1"),
                   r.dec("qty", True), r.s("uom").upper(), r.day("receipt_date"))


def _invoice_line(r: _Row) -> InvoiceLine:
    qty, price, amount = r.dec("qty"), r.dec("unit_price"), r.dec("amount")
    if amount is None:
        if qty is None or price is None:
            raise LoadError(f"{r.where}: needs amount, or qty and unit_price")
        amount = cents(qty * price)
    line_type = r.s("line_type", "goods").lower()
    if line_type not in LINE_TYPES:
        raise LoadError(f"{r.where}: line_type {line_type!r} not one of {list(LINE_TYPES)}")
    inv_date = r.day("invoice_date", True)
    number, vendor = r.s("invoice_number"), r.s("vendor_id")
    return InvoiceLine(
        invoice_id=r.s("invoice_id", f"{vendor}|{number}|{inv_date.isoformat()}"),
        invoice_number=number, vendor_id=vendor, invoice_date=inv_date, amount=amount,
        posting_date=r.day("posting_date") or inv_date, po_number=r.s("po_number"),
        po_line=r.s("po_line"), line_type=line_type, description=r.s("description"),
        qty=qty, uom=r.s("uom").upper(), unit_price=price,
    )


def _payment(r: _Row) -> Payment:
    return Payment(r.s("payment_id"), r.s("vendor_id"), r.dec("amount", True),
                   r.day("payment_date", True), r.s("invoice_id"), r.s("invoice_number"),
                   r.s("bank_account"))


def load_dataset(data_dir: Path, cfg: Config) -> Dataset:
    ds = Dataset()
    for table in ("vendors", "purchase_orders", "receipts", "invoices", "payments"):
        path = find_file(data_dir, table, cfg)
        if path is None:
            if table == "invoices":
                raise LoadError("no invoices file found (expected invoices.csv or invoices.xlsx)")
            continue
        ds.sources[table] = display_name(path)
        headers, body = read_rows(path)
        mapping = map_columns(table, headers, cfg.columns.get(table, {}))
        rows = list(_rows(table, body, mapping, cfg))
        if table == "vendors":
            ds.vendors = [_vendor(r) for r in rows]
        elif table == "purchase_orders":
            ds.po_lines = [_po(r) for r in rows]
        elif table == "receipts":
            ds.receipts = [_receipt(r, n) for n, r in enumerate(rows, 1)]
        elif table == "invoices":
            ds.invoice_lines = [_invoice_line(r) for r in rows]
        else:
            ds.payments = [_payment(r) for r in rows]
    return ds
