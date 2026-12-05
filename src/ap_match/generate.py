"""Synthetic AP data with labelled, injected exceptions.

Every vendor, address, tax id and bank account is invented. Ground truth goes to
truth.json so the evaluator can score the detectors. The same author wrote this
generator and the detectors, so scores only show that the checks fire on the faults
planted here; they say nothing about real-world accuracy.
"""

from __future__ import annotations

import copy
import csv
import json
import math
import random
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from .analytics import us_federal_holidays
from .duplicates import normalize_number, one_edit_apart
from .money import cents, plain

START = date(2026, 1, 5)
AS_OF = date(2026, 6, 30)
TAX_PCT = Decimal(6)
THRESHOLD = Decimal(5000)

VENDOR_NAMES = [
    "Pinecone Office Goods LLC", "Copperkettle Janitorial Inc", "Gloamfield Freight Co",
    "Bramblebolt Fasteners Ltd", "Inkwhistle Printing", "Glimmerstone Electric Inc",
    "Fernhollow Lab Supply", "Quillfeather Stationers", "Marrowbend Plumbing LLC",
    "Bytebarrow IT Services", "Owlbrook Catering Co", "Thimblethorn Uniforms",
    "Boxwhistle Packaging Inc", "Mopsley Cleaning Co",
]
SHADOW_NAMES = ["Quibblestone Holdings", "Mossgate Trading", "Wobblefern Sundries"]
STREETS = ["Example Street", "Sample Avenue", "Fixture Road", "Synthetic Lane",
           "Demo Boulevard", "Mock Drive", "Stub Court", "Placeholder Place"]
TOWNS = ["Fictionville", "Sampleton", "Mockford", "Testburgh"]

# code, description, low price, high price, (alt uom, factor) or None
ITEMS = [
    ("PAPER-RM", "Copy paper, ream", 3.5, 9, ("BOX", 10)),
    ("TONER-BK", "Toner cartridge, black", 45, 180, None),
    ("FAST-M8", "Hex bolts M8", 0.4, 2.5, ("BOX", 50)),
    ("CABLE-C6", "Network cable 3m", 4, 15, None),
    ("PEN-BLU", "Ballpoint pen, blue", 0.4, 1.5, ("DZ", 12)),
    ("CHAIR-T", "Task chair", 120, 480, None),
    ("LAMP-LED", "LED panel light", 35, 140, None),
    ("PIPE-CU", "Copper pipe 3m", 18, 60, None),
    ("CLEAN-KIT", "Janitorial supply kit", 25, 90, ("CS", 4)),
    ("LAPTOP-S", "Laptop, standard build", 650, 1400, None),
    ("MON-24", "Monitor, 24 inch", 110, 260, None),
    ("GLOVE-NI", "Nitrile gloves, box of 100", 6, 18, None),
]
SERVICES = [("SVC-CLEAN", "Cleaning service, monthly"), ("SVC-IT", "IT support block"),
            ("SVC-CATER", "Catering, staff event"), ("SVC-PRINT", "Print run, brochures")]
NUMBER_FORMATS = ["INV-{n:05d}", "{n}", "A{n:04d}", "26-{n:04d}", "SI{n:06d}"]


@dataclass
class Inv:
    invoice_id: str
    invoice_number: str
    vendor_id: str
    invoice_date: date
    posting_date: date
    lines: list[dict]
    freight_pct: Decimal | None = None
    taxed: bool = False
    paid_on: date | None = None


@dataclass
class World:
    vendors: list[dict] = field(default_factory=list)
    pos: list[dict] = field(default_factory=list)
    receipts: list[dict] = field(default_factory=list)
    invoices: list[Inv] = field(default_factory=list)
    payments: list[dict] = field(default_factory=list)
    truth: list[dict] = field(default_factory=list)


class Generator:
    def __init__(self, seed: int, inject: bool = True, n_pos: int = 120):
        self.rng = random.Random(seed)
        self.seed, self.inject, self.n_pos = seed, inject, n_pos
        self.w = World()
        self.holidays = {**us_federal_holidays(2025), **us_federal_holidays(2026)}
        self.counters = {"inv": 0, "rcv": 0, "po": 4000, "pay": 0, "vendor": 0}
        self.seq: dict[str, int] = {}
        self.fmt: dict[str, str] = {}
        self.used_invoices: set[str] = set()
        self.used_vendors: set[str] = set()
        self.flow: dict[str, dict] = {}  # po key -> {"receipts": [...], "lines": [(inv, line)]}
        self.scenario: dict[str, str] = {}

    # ---- helpers ----------------------------------------------------------------------------
    def business(self, day: date) -> date:
        while day.weekday() >= 5 or day in self.holidays:
            day += timedelta(days=1)
        return day

    def money(self, lo: float, hi: float) -> Decimal:
        value = math.exp(self.rng.uniform(math.log(lo), math.log(hi)))
        return Decimal(f"{value:.2f}")

    def odd_money(self, lo: float, hi: float) -> Decimal:
        value = self.money(lo, hi)
        if value % 1 == 0:
            value += Decimal("0.37")
        return value

    def next_id(self, kind: str, prefix: str, width: int = 5) -> str:
        self.counters[kind] += 1
        return f"{prefix}{self.counters[kind]:0{width}d}"

    def next_number(self, vendor_id: str) -> str:
        self.seq[vendor_id] += self.rng.randint(1, 7)
        return self.fmt[vendor_id].format(n=self.seq[vendor_id])

    def add_vendor(self, name: str, created: date, **extra) -> dict:
        vid = self.next_id("vendor", "V", 3)
        town = self.rng.choice(TOWNS)
        vendor = {
            "vendor_id": vid, "name": name,
            "address": f"{self.rng.randint(10, 9999)} {self.rng.choice(STREETS)}, {town}, "
                       f"ZZ 00{self.rng.randint(100, 999)}",
            "tax_id": f"99-{self.rng.randint(1000000, 9999999)}",
            "bank_account": f"SYNBANK-{self.rng.randint(10**9, 10**10 - 1)}",
            "created_date": created.isoformat(), "bank_changed_date": "",
        }
        vendor.update(extra)
        self.w.vendors.append(vendor)
        self.seq[vid] = self.rng.randint(100, 9000)
        self.fmt[vid] = self.rng.choice(NUMBER_FORMATS)
        return vendor

    def new_invoice(self, vendor_id: str, inv_date: date, lines: list[dict],
                    number: str | None = None) -> Inv:
        inv = Inv(self.next_id("inv", "VCH-"), number or self.next_number(vendor_id), vendor_id,
                  inv_date, self.business(inv_date + timedelta(days=self.rng.randint(0, 2))),
                  lines)
        self.w.invoices.append(inv)
        return inv

    def add_po(self, vendor_id: str, po_date: date, lines: list[dict]) -> str:
        self.counters["po"] += 1
        po = f"PO-{self.counters['po']}"
        for n, line in enumerate(lines, 1):
            line.update(po_number=po, line=str(n), vendor_id=vendor_id, po_date=po_date.isoformat())
            self.w.pos.append(line)
        return po

    def add_receipt(self, po: str, line: str, qty: Decimal, day: date) -> dict:
        rc = {"receipt_id": self.next_id("rcv", "RCV-"), "po_number": po, "line": line,
              "qty": qty, "uom": "", "receipt_date": day.isoformat()}
        self.w.receipts.append(rc)
        self.flow[f"{po}/{line}"]["receipts"].append(rc)
        return rc

    def truth(self, kind: str, keys: list[str], touched: list[str] | None = None,
              note: str = "") -> None:
        self.w.truth.append({"type": kind, "keys": keys,
                             "touched": sorted(set(keys) | set(touched or [])), "note": note})

    # ---- clean world ------------------------------------------------------------------------
    def build_clean(self) -> None:
        names = VENDOR_NAMES[:]
        self.rng.shuffle(names)
        goods, services = [], []
        for k, name in enumerate(names[:12]):
            created = date(2024, 1, 1) + timedelta(days=self.rng.randint(0, 600))
            v = self.add_vendor(name, created)
            (services if k >= 9 else goods).append(v["vendor_id"])
        # One clean vendor changed bank long ago; must not be flagged.
        self.w.vendors[0]["bank_changed_date"] = "2025-03-14"
        self.goods_vendors, self.service_vendors = goods, services

        for _ in range(self.n_pos):
            po_date = self.business(START + timedelta(days=self.rng.randint(0, 125)))
            if self.rng.random() < 0.25:
                self.service_po(self.rng.choice(services), po_date)
            else:
                self.goods_po(self.rng.choice(goods), po_date)

    def goods_po(self, vendor_id: str, po_date: date) -> None:
        picks = self.rng.sample(ITEMS, self.rng.randint(1, 3))
        lines = []
        for code, desc, lo, hi, alt in picks:
            qty = self.rng.randint(1, 40)
            if alt and self.rng.random() < 0.5:
                qty = alt[1] * self.rng.randint(1, 5)
            lines.append({"item": code, "description": desc, "qty": Decimal(qty), "uom": "EA",
                          "unit_price": self.money(lo, hi), "match_type": "3way", "_alt": alt})
        po = self.add_po(vendor_id, po_date, lines)
        for ln in lines:
            self.flow[f"{po}/{ln['line']}"] = {"receipts": [], "lines": []}
        r = self.rng.random()
        scenario = "full" if r < 0.7 else ("split" if r < 0.85 else "open")
        r0 = self.business(po_date + timedelta(days=self.rng.randint(3, 12)))
        parts: list[tuple[date, list[tuple[dict, Decimal]]]] = []
        if scenario == "full":
            parts.append((r0, [(ln, ln["qty"]) for ln in lines]))
        elif scenario == "open":
            parts.append((r0, [(ln, max(Decimal(1), (ln["qty"] * 6 // 10))) for ln in lines]))
        else:
            r1 = self.business(r0 + timedelta(days=self.rng.randint(14, 30)))
            first = [(ln, max(Decimal(1), ln["qty"] * self.rng.choice([3, 4, 6, 7]) // 10))
                     for ln in lines]
            parts.append((r0, first))
            rest = [(ln, ln["qty"] - q) for ln, q in first if ln["qty"] - q > 0]
            if rest:
                parts.append((r1, rest))
        for when, items in parts:
            if when > AS_OF:
                continue
            inv_date = when + timedelta(days=self.rng.randint(0, 4))
            inv_lines = []
            for ln, qty in items:
                self.add_receipt(po, ln["line"], qty, when)
                if inv_date > AS_OF:
                    continue
                alt = ln["_alt"]
                if (alt and scenario == "full" and qty % alt[1] == 0
                        and self.rng.random() < 0.6):
                    inv_qty, uom, price = qty / alt[1], alt[0], ln["unit_price"] * alt[1]
                else:
                    inv_qty, uom, price = qty, "EA", ln["unit_price"]
                inv_lines.append({"po_number": po, "po_line": ln["line"], "line_type": "goods",
                                  "description": ln["description"], "qty": inv_qty, "uom": uom,
                                  "unit_price": price, "amount": cents(inv_qty * price)})
            if inv_lines:
                inv = self.new_invoice(vendor_id, inv_date, inv_lines)
                if self.rng.random() < 0.3:
                    inv.freight_pct = Decimal(self.rng.randint(10, 60)) / 10
                inv.taxed = self.rng.random() < 0.35
                for il in inv_lines:
                    self.flow[f"{po}/{il['po_line']}"]["lines"].append((inv, il))
                    self.scenario[inv.invoice_id] = scenario

    def service_po(self, vendor_id: str, po_date: date, amount: Decimal | None = None,
                   shares: list[Decimal] | None = None, gap: int | None = None) -> list[Inv]:
        code, desc = self.rng.choice(SERVICES)
        amount = amount if amount is not None else self.odd_money(300, 9000)
        po = self.add_po(vendor_id, po_date, [{
            "item": code, "description": desc, "qty": Decimal(1), "uom": "EA",
            "unit_price": amount, "match_type": "2way", "_alt": None}])
        self.flow[f"{po}/1"] = {"receipts": [], "lines": []}
        if shares is None:
            shares = [Decimal(1)] if self.rng.random() < 0.7 else [Decimal("0.4"), Decimal("0.6")]
        out = []
        when = po_date + timedelta(days=self.rng.randint(5, 20))
        remaining = amount
        for k, share in enumerate(shares):
            part = remaining if k == len(shares) - 1 else cents(amount * share)
            remaining -= part
            if when > AS_OF:
                break
            line = {"po_number": po, "po_line": "1", "line_type": "service", "description": desc,
                    "qty": None, "uom": "", "unit_price": None, "amount": part}
            inv = self.new_invoice(vendor_id, when, [line])
            self.flow[f"{po}/1"]["lines"].append((inv, line))
            out.append(inv)
            when = when + timedelta(days=gap if gap is not None else self.rng.randint(20, 35))
        return out

    # ---- injections -------------------------------------------------------------------------
    def pick_line(self, ok) -> tuple[str, Inv, dict] | None:
        keys = sorted(self.flow)
        self.rng.shuffle(keys)
        for key in keys:
            f = self.flow[key]
            if len(f["lines"]) != 1 or len(f["receipts"]) != 1:
                continue
            inv, line = f["lines"][0]
            if inv.invoice_id in self.used_invoices or line["line_type"] != "goods":
                continue
            if self.scenario.get(inv.invoice_id) != "full" or not ok(key, inv, line):
                continue
            self.used_invoices.add(inv.invoice_id)
            return key, inv, line
        return None

    def pick_invoice(self, ok=lambda inv: True) -> Inv | None:
        pool = [i for i in self.w.invoices if i.invoice_id not in self.used_invoices and ok(i)]
        if not pool:
            return None
        inv = self.rng.choice(pool)
        self.used_invoices.add(inv.invoice_id)
        return inv

    def copy_invoice(self, inv: Inv, number: str, days: int, vendor_id: str | None = None) -> Inv:
        new_date = min(AS_OF, inv.invoice_date + timedelta(days=days))
        dup = self.new_invoice(vendor_id or inv.vendor_id, new_date, copy.deepcopy(inv.lines),
                               number)
        dup.freight_pct, dup.taxed = inv.freight_pct, inv.taxed
        self.used_invoices.add(dup.invoice_id)
        return dup

    @staticmethod
    def po_keys(inv: Inv) -> list[str]:
        return [f"{ln['po_number']}/{ln['po_line']}" for ln in inv.lines if ln.get("po_number")]

    def inject_match(self) -> None:
        for bump in self.rng.sample([Decimal("0.08"), Decimal("0.12"), Decimal("0.2")], 3):
            hit = self.pick_line(lambda k, i, ln: True)
            if hit:
                key, inv, line = hit
                line["unit_price"] = cents(line["unit_price"] * (1 + bump))
                line["amount"] = cents(line["qty"] * line["unit_price"])
                self.truth("price_variance", [key, inv.invoice_id], note=f"+{plain(bump * 100)}%")
        for _ in range(2):
            hit = self.pick_line(lambda k, i, ln: True)
            if hit:
                key, inv, line = hit
                line["qty"] += self.rng.randint(1, 3)
                line["amount"] = cents(line["qty"] * line["unit_price"])
                self.truth("qty_variance", [key], [inv.invoice_id], "invoiced more than received")
        for _ in range(2):
            hit = self.pick_line(lambda k, i, ln: True)
            if hit:
                key, inv, _ = hit
                for rc in self.flow[key]["receipts"]:
                    self.w.receipts.remove(rc)
                self.flow[key]["receipts"] = []
                self.truth("invoiced_not_received", [key], [inv.invoice_id], "receipt removed")
        for _ in range(2):
            hit = self.pick_line(lambda k, i, ln: date.fromisoformat(
                self.flow[k]["receipts"][0]["receipt_date"]) <= AS_OF - timedelta(days=45))
            if hit:
                key, inv, line = hit
                inv.lines.remove(line)
                if not inv.lines:
                    self.w.invoices.remove(inv)
                self.truth("received_not_invoiced", [key], [inv.invoice_id], "invoice line removed")
        # no PO: one blank reference, one PO number that does not exist
        for bogus in (False, True):
            vid = self.rng.choice(self.goods_vendors)
            _code, desc, lo, hi, _ = self.rng.choice(ITEMS)
            qty, price = Decimal(self.rng.randint(2, 30)), self.money(lo, hi)
            day = self.business(START + timedelta(days=self.rng.randint(20, 150)))
            inv = self.new_invoice(vid, day, [{
                "po_number": f"PO-9{self.rng.randint(100, 999)}" if bogus else "",
                "po_line": "1" if bogus else "", "line_type": "goods", "description": desc,
                "qty": qty, "uom": "EA", "unit_price": price, "amount": cents(qty * price)}])
            self.used_invoices.add(inv.invoice_id)
            self.truth("no_po", [inv.invoice_id], note="bogus PO" if bogus else "no PO")

    def inject_duplicates(self, shadow_vendor: str | None, shadow_of: str | None) -> None:
        def early(i: Inv) -> bool:
            return i.invoice_date <= AS_OF - timedelta(days=45)

        for _ in range(2):
            inv = self.pick_invoice(early)
            if inv:
                dup = self.copy_invoice(inv, inv.invoice_number, self.rng.randint(3, 9))
                self.truth("dup_exact", [dup.invoice_id, inv.invoice_id],
                           [*self.po_keys(inv), inv.vendor_id], "resubmitted")
        # number variant
        inv = self.pick_invoice(early)
        if inv:
            core = normalize_number(inv.invoice_number)
            options = [core, f"#{core}", f"INV {core.zfill(6)}", f"0{core}"]
            options = [o for o in options if o.replace(" ", "").upper()
                       != inv.invoice_number.replace(" ", "").upper()]
            dup = self.copy_invoice(inv, self.rng.choice(options), self.rng.randint(15, 40))
            self.truth("dup_fuzzy_number", [dup.invoice_id, inv.invoice_id],
                       [*self.po_keys(inv), inv.vendor_id], f"{inv.invoice_number} -> "
                       f"{dup.invoice_number}")
        # OCR swap
        inv = self.pick_invoice(lambda i: early(i) and any(
            c in "01" for c in normalize_number(i.invoice_number)))
        if inv:
            num = inv.invoice_number
            digits_at = [k for k, c in enumerate(num) if c in "01"
                         and any(ch.isdigit() for ch in num[:k + 1])]
            k = digits_at[-1] if digits_at else num.index("0" if "0" in num else "1")
            swapped = num[:k] + ("O" if num[k] == "0" else "I") + num[k + 1:]
            dup = self.copy_invoice(inv, swapped, self.rng.randint(15, 40))
            self.truth("dup_fuzzy_number", [dup.invoice_id, inv.invoice_id],
                       [*self.po_keys(inv), inv.vendor_id], f"OCR {num} -> {swapped}")
        for _ in range(2):
            inv = self.pick_invoice(early)
            if inv:
                core = normalize_number(inv.invoice_number)
                number = None
                for bump in (731, 1913, 4057):
                    candidate = self.fmt[inv.vendor_id].format(n=self.seq[inv.vendor_id] + bump)
                    nc = normalize_number(candidate)
                    if nc != core and not one_edit_apart(nc, core):
                        number = candidate
                        break
                dup = self.copy_invoice(inv, number or f"X{core}9", self.rng.randint(1, 7))
                self.truth("dup_amount_window", [dup.invoice_id, inv.invoice_id],
                           [*self.po_keys(inv), inv.vendor_id], "new number, same amount")
        if shadow_vendor and shadow_of:
            inv = self.pick_invoice(lambda i: early(i) and i.vendor_id == shadow_of)
            if inv:
                dup = self.copy_invoice(inv, inv.invoice_number, self.rng.randint(2, 20),
                                        vendor_id=shadow_vendor)
                self.truth("dup_cross_vendor", [dup.invoice_id, inv.invoice_id],
                           [*self.po_keys(inv), shadow_vendor, inv.vendor_id],
                           "same invoice billed by the cloned vendor")

    def inject_vendors(self) -> tuple[str | None, str | None]:
        clean = [v for v in self.w.vendors if v["vendor_id"] in self.goods_vendors
                 and v["bank_changed_date"] == ""]
        self.rng.shuffle(clean)
        orig = clean.pop()
        variant = orig["name"].replace(" LLC", ", L.L.C.").replace(" Inc", ", Inc.")
        if variant == orig["name"]:
            variant = orig["name"].upper() + " INC"
        addr = orig["address"].replace("Street", "St.").replace("Avenue", "Ave").replace(
            "Road", "Rd")
        clone = self.add_vendor(variant, date(2026, 2, 2) + timedelta(days=self.rng.randint(0, 40)))
        clone["address"] = addr
        self.used_vendors.update({orig["vendor_id"], clone["vendor_id"]})
        self.truth("vendor_duplicate", [clone["vendor_id"], orig["vendor_id"]],
                   note="name variant at the same address")
        orig2 = clean.pop()
        clone2 = self.add_vendor(self.rng.choice(SHADOW_NAMES),
                                 date(2026, 1, 20) + timedelta(days=self.rng.randint(0, 40)))
        clone2["bank_account"] = orig2["bank_account"]
        self.used_vendors.update({orig2["vendor_id"], clone2["vendor_id"]})
        self.truth("vendor_duplicate", [clone2["vendor_id"], orig2["vendor_id"]],
                   note="different name, same bank account")

        v = clean.pop()
        v["tax_id"] = self.rng.choice(["", "N/A"])
        self.truth("vendor_missing_tax_id", [v["vendor_id"]])
        v = clean.pop()
        v["address"] = f"PO Box {self.rng.randint(100, 9999)}, {self.rng.choice(TOWNS)}, ZZ 00321"
        self.truth("vendor_po_box", [v["vendor_id"]])

        # bank change days before a large two-way service payment
        sv = self.rng.choice(self.service_vendors)
        vendor = next(x for x in self.w.vendors if x["vendor_id"] == sv)
        po_date = self.business(START + timedelta(days=self.rng.randint(30, 90)))
        invs = self.service_po(sv, po_date, self.odd_money(11000, 24000), [Decimal(1)])
        for inv in invs:
            self.used_invoices.add(inv.invoice_id)
            pay = self.business(inv.invoice_date + timedelta(days=30))
            changed = pay - timedelta(days=self.rng.randint(2, 10))
            vendor["bank_changed_date"] = changed.isoformat()
            vendor["bank_account"] = f"SYNBANK-{self.rng.randint(10**9, 10**10 - 1)}"
            self.truth("vendor_bank_change", [sv], [inv.invoice_id])
        self.used_vendors.add(sv)

        day = self.business(START + timedelta(days=self.rng.randint(40, 150)))
        fresh = self.add_vendor("Puddlewick Consulting", day)
        invs = self.service_po(fresh["vendor_id"], day, self.odd_money(800, 4500), [Decimal(1)],
                               gap=0)
        for inv in invs:
            inv.invoice_date = inv.posting_date = inv.paid_on = day
            self.used_invoices.add(inv.invoice_id)
            self.truth("vendor_same_day_paid", [fresh["vendor_id"]], [inv.invoice_id])
        return clone["vendor_id"], orig["vendor_id"]

    def inject_analytics(self) -> None:
        for amount in self.rng.sample([2000, 3000, 4000, 7000, 8000], 2):
            vid = self.rng.choice(self.service_vendors)
            day = self.business(START + timedelta(days=self.rng.randint(10, 140)))
            for inv in self.service_po(vid, day, Decimal(amount), [Decimal(1)]):
                self.used_invoices.add(inv.invoice_id)
                self.truth("round_amount", [inv.invoice_id], [vid])
        for _ in range(2):
            vid = self.rng.choice(self.service_vendors)
            a1 = self.odd_money(float(THRESHOLD) * 0.86, float(THRESHOLD) * 0.99)
            a2 = self.odd_money(float(THRESHOLD) * 0.86, float(THRESHOLD) * 0.99)
            day = self.business(START + timedelta(days=self.rng.randint(10, 140)))
            invs = self.service_po(vid, day, a1 + a2, [a1 / (a1 + a2), Decimal(1)], gap=1)
            for inv in invs:
                self.used_invoices.add(inv.invoice_id)
            if len(invs) == 2:
                self.truth("threshold_split", [i.invoice_id for i in invs], [vid])
        inv = self.pick_invoice(lambda i: i.invoice_date < AS_OF - timedelta(days=10))
        if inv:
            day = inv.invoice_date + timedelta(days=(5 - inv.invoice_date.weekday()) % 7)
            inv.posting_date = day
            self.truth("off_day_posting", [inv.invoice_id], note="posted on a Saturday")
        holidays = sorted(d for d in self.holidays if START <= d <= AS_OF and d.weekday() < 5)
        inv = self.pick_invoice(lambda i: any(d >= i.invoice_date for d in holidays))
        if inv:
            inv.posting_date = next(d for d in holidays if d >= inv.invoice_date)
            self.truth("off_day_posting", [inv.invoice_id],
                       note=f"posted on {self.holidays[inv.posting_date]}")

    # ---- finish -----------------------------------------------------------------------------
    def finalize(self) -> None:
        for inv in self.w.invoices:
            base = sum((ln["amount"] for ln in inv.lines
                        if ln["line_type"] in ("goods", "service")),
                       Decimal(0))
            if inv.freight_pct is not None:
                inv.lines.append({"line_type": "freight", "description": "Freight",
                                  "amount": cents(base * inv.freight_pct / 100)})
            if inv.taxed:
                inv.lines.append({"line_type": "tax", "description": "Sales tax",
                                  "amount": cents(base * TAX_PCT / 100)})
        banks = {v["vendor_id"]: v for v in self.w.vendors}
        for inv in sorted(self.w.invoices, key=lambda i: (i.invoice_date, i.invoice_id)):
            pay = inv.paid_on or self.business(inv.invoice_date + timedelta(days=30))
            if pay > AS_OF:
                continue
            total = sum((ln["amount"] for ln in inv.lines), Decimal(0))
            self.w.payments.append({
                "payment_id": self.next_id("pay", "PAY-"), "vendor_id": inv.vendor_id,
                "invoice_id": inv.invoice_id, "invoice_number": inv.invoice_number,
                "amount": total, "payment_date": pay.isoformat(),
                "bank_account": banks[inv.vendor_id]["bank_account"]})

    def run(self) -> World:
        self.build_clean()
        if self.inject:
            shadow, of = self.inject_vendors()
            self.inject_match()
            self.inject_duplicates(shadow, of)
            self.inject_analytics()
        self.finalize()
        return self.w


CONFIG_TEXT = """# ap-match config for SYNTHETIC generated data.
as_of = "{as_of}"

[tolerance]
qty_pct = "0"
qty_abs = "0"
price_pct = "2"
price_abs = "0.01"

# Example per-vendor override: this vendor is allowed 5% price drift.
[tolerance.vendor.V003]
price_pct = "5"

[[uom]]
item = "PAPER-RM"
from = "BOX"
to = "EA"
factor = "10"

[[uom]]
item = "FAST-M8"
from = "BOX"
to = "EA"
factor = "50"

[[uom]]
item = "CLEAN-KIT"
from = "CS"
to = "EA"
factor = "4"

[match]
tax_rate_pct = "{tax}"
freight_max_pct = "10"
rni_days = 30

[analytics]
approval_threshold = "{threshold}"
"""

COLUMNS = {
    "vendors": ["vendor_id", "name", "address", "tax_id", "bank_account", "created_date",
                "bank_changed_date"],
    "purchase_orders": ["po_number", "line", "vendor_id", "item", "description", "qty", "uom",
                        "unit_price", "po_date", "match_type"],
    "receipts": ["receipt_id", "po_number", "line", "qty", "uom", "receipt_date"],
    "invoices": ["invoice_id", "invoice_number", "vendor_id", "invoice_date", "posting_date",
                 "po_number", "po_line", "line_type", "description", "qty", "uom", "unit_price",
                 "amount"],
    "payments": ["payment_id", "vendor_id", "invoice_id", "invoice_number", "amount",
                 "payment_date", "bank_account"],
}


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return plain(value) if value != value.to_integral_value() else str(int(value))
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _write(path: Path, columns: list[str], rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(columns)
        for row in rows:
            writer.writerow([_text(row.get(c)) for c in columns])


def write_world(world: World, out_dir: Path, seed: int, injected: bool) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    invoice_rows = []
    for inv in world.invoices:
        for ln in inv.lines:
            invoice_rows.append({**ln, "invoice_id": inv.invoice_id,
                                 "invoice_number": inv.invoice_number,
                                 "vendor_id": inv.vendor_id, "invoice_date": inv.invoice_date,
                                 "posting_date": inv.posting_date})
    _write(out_dir / "vendors.csv", COLUMNS["vendors"], world.vendors)
    _write(out_dir / "purchase_orders.csv", COLUMNS["purchase_orders"], world.pos)
    _write(out_dir / "receipts.csv", COLUMNS["receipts"], world.receipts)
    _write(out_dir / "invoices.csv", COLUMNS["invoices"], invoice_rows)
    _write(out_dir / "payments.csv", COLUMNS["payments"], world.payments)
    (out_dir / "ap-match.toml").write_text(
        CONFIG_TEXT.format(as_of=AS_OF.isoformat(), tax=plain(TAX_PCT),
                           threshold=plain(THRESHOLD)), encoding="utf-8")
    (out_dir / "truth.json").write_text(json.dumps({
        "synthetic": True, "seed": seed, "injected": injected,
        "note": "Synthetic data. Generator and detectors share an author; scores only show the "
                "checks fire on these planted faults.",
        "items": world.truth}, indent=2) + "\n", encoding="utf-8")


def generate(out_dir: Path, seed: int = 1, inject: bool = True, n_pos: int = 120) -> World:
    world = Generator(seed, inject, n_pos).run()
    write_world(world, out_dir, seed, inject)
    return world
