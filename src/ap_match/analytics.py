"""Population analytics: Benford first-two digits, round amounts, threshold splitting,
off-day posting.

Benford statistics are floats on purpose: they are proportions, not money.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from .config import Config
from .match import amount_points
from .models import Dataset, Finding, Invoice
from .money import fmt_money, plain

# Nigrini (2012), Benford's Law, Wiley, p. 160: MAD conformity ranges for the first-two digits
# test. Upper bounds are inclusive here; anything above the last bound is nonconformity.
FIRST_TWO_BANDS: tuple[tuple[float, str], ...] = (
    (0.0012, "close conformity"),
    (0.0018, "acceptable conformity"),
    (0.0022, "marginally acceptable conformity"),
)
NONCONFORMITY = "nonconformity"
BINS = tuple(range(10, 100))
EXPECTED = {d: math.log10(1 + 1 / d) for d in BINS}


def first_two_digits(value: Decimal) -> int | None:
    """First two significant digits as 10..99 (5 -> 50, 0.0123 -> 12). None for zero."""
    value = abs(value)
    if value == 0:
        return None
    digits = value.normalize().as_tuple().digits
    second = digits[1] if len(digits) > 1 else 0
    return digits[0] * 10 + second


def conformity(mad: float) -> str:
    for bound, label in FIRST_TWO_BANDS:
        if mad <= bound:
            return label
    return NONCONFORMITY


def expected_noise_mad(n: int) -> float:
    """Approximate MAD a perfectly Benford source shows at sample size n, from sampling alone.

    Uses E|p_hat - p| ~= sqrt(2 p (1 - p) / (pi n)) per bin (normal approximation), averaged
    over the 90 bins. If the observed MAD is near this value, the sample is too small to judge.
    """
    if n <= 0:
        return float("nan")
    return sum(math.sqrt(2 * p * (1 - p) / (math.pi * n)) for p in EXPECTED.values()) / len(BINS)


def z_stat(actual: float, expected: float, n: int) -> float:
    """z for a proportion, with a 1/(2n) continuity correction used only when it is smaller
    than the absolute difference."""
    diff = abs(actual - expected)
    correction = 1 / (2 * n)
    if correction < diff:
        diff -= correction
    return diff / math.sqrt(expected * (1 - expected) / n)


@dataclass
class BenfordResult:
    n: int
    excluded: int
    mad: float
    band: str
    noise_mad: float
    bins: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "n": self.n, "excluded_below_min": self.excluded, "mad": round(self.mad, 6),
            "band": self.band, "expected_noise_mad": round(self.noise_mad, 6),
            "bands": [{"upper": b, "label": lab} for b, lab in FIRST_TWO_BANDS],
            "bins": self.bins,
        }


def benford_first_two(amounts: list[Decimal], min_amount: Decimal = Decimal(10)) -> BenfordResult:
    kept = [a for a in amounts if abs(a) >= min_amount]
    counts = Counter(first_two_digits(a) for a in kept)
    n = len(kept)
    bins = []
    total_dev = 0.0
    for d in BINS:
        exp = EXPECTED[d]
        act = counts.get(d, 0) / n if n else 0.0
        total_dev += abs(act - exp)
        bins.append({"d": d, "count": counts.get(d, 0), "actual": round(act, 6),
                     "expected": round(exp, 6), "z": round(z_stat(act, exp, n), 3) if n else 0.0})
    mad = total_dev / len(BINS) if n else 0.0
    return BenfordResult(n, len(amounts) - n, mad, conformity(mad) if n else "no data",
                         expected_noise_mad(n), bins)


# ---- holidays -------------------------------------------------------------------------------

def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> date:
    nxt = date(year + (month == 12), month % 12 + 1, 1)
    last = nxt - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def _observed(day: date) -> date:
    if day.weekday() == 5:
        return day - timedelta(days=1)
    if day.weekday() == 6:
        return day + timedelta(days=1)
    return day


def us_federal_holidays(year: int) -> dict[date, str]:
    """US federal holidays for one calendar year, with Saturday holidays observed on the
    Friday before and Sunday holidays on the Monday after."""
    days: dict[date, str] = {}
    fixed = [(1, 1, "New Year's Day"), (7, 4, "Independence Day"), (11, 11, "Veterans Day"),
             (12, 25, "Christmas Day")]
    if year >= 2021:
        fixed.append((6, 19, "Juneteenth"))
    for month, day, name in fixed:
        actual = date(year, month, day)
        observed = _observed(actual)
        if observed.year == year:
            days[observed] = name if observed == actual else f"{name} (observed)"
    if date(year + 1, 1, 1).weekday() == 5:
        days[date(year, 12, 31)] = "New Year's Day (observed)"
    days[_nth_weekday(year, 1, 0, 3)] = "Martin Luther King Jr. Day"
    days[_nth_weekday(year, 2, 0, 3)] = "Washington's Birthday"
    days[_last_weekday(year, 5, 0)] = "Memorial Day"
    days[_nth_weekday(year, 9, 0, 1)] = "Labor Day"
    days[_nth_weekday(year, 10, 0, 2)] = "Columbus Day"
    days[_nth_weekday(year, 11, 3, 4)] = "Thanksgiving Day"
    return days


def holiday_map(cfg: Config, years: set[int]) -> dict[date, str]:
    out: dict[date, str] = {}
    if cfg.holiday_calendar == "us_federal":
        for y in years:
            out.update(us_federal_holidays(y))
    for d in cfg.extra_holidays:
        out[d] = "company holiday"
    return out


# ---- per-record tests -----------------------------------------------------------------------

def round_amounts(invoices: list[Invoice], cfg: Config) -> list[Finding]:
    out = []
    for inv in invoices:
        multiple = cfg.round_multiple
        if inv.total >= cfg.round_min and multiple and inv.total % multiple == 0:
            out.append(Finding(
                "round_amount", "low", 25 + amount_points(inv.total, 15), "Round-number invoice",
                f"Invoice {inv.invoice_number} ({inv.invoice_id}) totals exactly "
                f"{fmt_money(inv.total)}, a multiple of {plain(cfg.round_multiple)}. Real "
                "invoices for goods rarely land on round totals; check it is not an estimate "
                "or a made-up bill.", (inv.invoice_id,), inv.vendor_id, inv.total))
    return out


def threshold_tests(invoices: list[Invoice], cfg: Config) -> list[Finding]:
    limit = cfg.approval_threshold
    floor = limit * cfg.split_floor_pct / 100
    near = limit * (1 - cfg.just_under_pct / 100)
    out: list[Finding] = []
    by_vendor: dict[str, list[Invoice]] = defaultdict(list)
    for inv in invoices:
        by_vendor[inv.vendor_id].append(inv)
        if near <= inv.total < limit:
            out.append(Finding(
                "just_under_threshold", "low", 20, "Just under the approval limit",
                f"Invoice {inv.invoice_number} ({inv.invoice_id}) totals {fmt_money(inv.total)}, "
                f"within {plain(cfg.just_under_pct)}% below the {fmt_money(limit)} approval limit.",
                (inv.invoice_id,), inv.vendor_id, inv.total))
    window = timedelta(days=cfg.split_window_days)
    for vendor_id, items in by_vendor.items():
        parts = sorted((i for i in items if floor <= i.total < limit),
                       key=lambda i: (i.invoice_date, i.invoice_id))
        used: set[str] = set()
        for k, start in enumerate(parts):
            if start.invoice_id in used:
                continue
            group = [p for p in parts[k:] if p.invoice_id not in used
                     and p.invoice_date - start.invoice_date <= window]
            total = sum((g.total for g in group), Decimal(0))
            if len(group) >= 2 and total >= limit:
                used.update(g.invoice_id for g in group)
                ids = tuple(g.invoice_id for g in group)
                out.append(Finding(
                    "threshold_split", "high", min(100, 55 + amount_points(total, 20)),
                    "Possible split to stay under the approval limit",
                    f"{vendor_id} billed {len(group)} invoices between "
                    f"{fmt_money(floor)} and {fmt_money(limit)} within "
                    f"{cfg.split_window_days} day(s) ({', '.join(ids)}), together "
                    f"{fmt_money(total)}, which is over the {fmt_money(limit)} approval limit.",
                    ids, vendor_id, total))
    return out


def off_day_postings(ds: Dataset, invoices: list[Invoice], cfg: Config) -> list[Finding]:
    years = {d.year for d in ds.all_dates()}
    holidays = holiday_map(cfg, years)
    out = []

    def why(day: date) -> str | None:
        if day in holidays:
            return holidays[day]
        if day.weekday() >= 5:
            return day.strftime("%A")
        return None

    for inv in invoices:
        reason = why(inv.posting_date)
        if reason:
            out.append(Finding(
                "off_day_posting", "low", 25, "Posted on a weekend or holiday",
                f"Invoice {inv.invoice_number} ({inv.invoice_id}) was posted on "
                f"{inv.posting_date.isoformat()} ({reason}).", (inv.invoice_id,), inv.vendor_id,
                inv.total))
    for p in ds.payments:
        reason = why(p.payment_date)
        if reason:
            out.append(Finding(
                "off_day_posting", "low", 25, "Payment dated on a weekend or holiday",
                f"Payment {p.payment_id} of {fmt_money(p.amount)} is dated "
                f"{p.payment_date.isoformat()} ({reason}).", (p.payment_id,), p.vendor_id,
                p.amount))
    return out


def benford_finding(result: BenfordResult) -> Finding | None:
    """One population-level finding, only when the MAD is both above the nonconformity bound
    and clearly above what sampling noise alone would give at this sample size."""
    if result.band != NONCONFORMITY or result.mad < 1.5 * result.noise_mad:
        return None
    top = sorted((b for b in result.bins if b["actual"] > b["expected"]), key=lambda b: -b["z"])[:3]
    spikes = ", ".join(f"{b['d']} (z={b['z']})" for b in top)
    return Finding(
        "benford_nonconformity", "medium", 45,
        "Invoice totals do not follow Benford's first-two digits",
        f"MAD {result.mad:.4f} over {result.n} invoice totals is above the 0.0022 "
        f"nonconformity bound and above the {result.noise_mad:.4f} that sampling noise alone "
        f"would give. Most over-represented leading pairs: {spikes}.",
        ("population",), "", None)
