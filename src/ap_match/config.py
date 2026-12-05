"""TOML configuration: column mapping, file names, tolerances, thresholds."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields, replace
from datetime import date
from decimal import Decimal
from pathlib import Path

from .money import parse_date, parse_decimal
from .paths import escapes, is_absolute_any

DEFAULT_CONFIG_NAME = "ap-match.toml"


@dataclass(frozen=True)
class Tolerance:
    """A difference passes when it is within the LARGER of the percent and absolute limits."""

    qty_pct: Decimal = Decimal(0)
    qty_abs: Decimal = Decimal(0)
    price_pct: Decimal = Decimal(2)
    price_abs: Decimal = Decimal("0.01")

    def qty_allowed(self, base: Decimal) -> Decimal:
        return max(self.qty_abs, abs(base) * self.qty_pct / 100)

    def price_allowed(self, base: Decimal) -> Decimal:
        return max(self.price_abs, abs(base) * self.price_pct / 100)


@dataclass(frozen=True)
class UomRule:
    from_uom: str
    to_uom: str
    factor: Decimal
    item: str = ""


BUILTIN_UOM = (UomRule("DZ", "EA", Decimal(12)),)


@dataclass
class Config:
    columns: dict[str, dict[str, str]] = field(default_factory=dict)
    files: dict[str, str] = field(default_factory=dict)
    tolerance: Tolerance = field(default_factory=Tolerance)
    vendor_tolerance: dict[str, Tolerance] = field(default_factory=dict)
    uom: list[UomRule] = field(default_factory=lambda: list(BUILTIN_UOM))
    date_format: str | None = None
    as_of: date | None = None
    # match
    freight_max_pct: Decimal = Decimal(10)
    tax_rate_pct: Decimal | None = None
    tax_tolerance_abs: Decimal = Decimal("0.05")
    rni_days: int = 30
    # duplicates
    dup_window_days: int = 10
    dup_min_score: int = 60
    # vendors
    bank_change_days: int = 30
    large_payment: Decimal = Decimal(10000)
    # analytics
    approval_threshold: Decimal = Decimal(5000)
    split_window_days: int = 3
    split_floor_pct: Decimal = Decimal(40)
    just_under_pct: Decimal = Decimal(5)
    round_multiple: Decimal = Decimal(1000)
    round_min: Decimal = Decimal(1000)
    benford_min_amount: Decimal = Decimal(10)
    holiday_calendar: str = "us_federal"
    extra_holidays: list[date] = field(default_factory=list)

    def tolerance_for(self, vendor_id: str) -> Tolerance:
        return self.vendor_tolerance.get(vendor_id, self.tolerance)

    def uom_factor(self, item: str, from_uom: str, to_uom: str) -> Decimal | None:
        """Multiply a quantity in from_uom by this factor to get to_uom. None if unknown."""
        a, b = (from_uom or "").upper(), (to_uom or "").upper()
        if not a or not b or a == b:
            return Decimal(1)
        for want_item in (item, ""):
            for rule in self.uom:
                if rule.item != want_item:
                    continue
                if (rule.from_uom, rule.to_uom) == (a, b):
                    return rule.factor
                if (rule.from_uom, rule.to_uom) == (b, a):
                    return Decimal(1) / rule.factor
        return None


class ConfigError(ValueError):
    pass


_DEC = {
    "freight_max_pct", "tax_rate_pct", "tax_tolerance_abs", "large_payment",
    "approval_threshold", "split_floor_pct", "just_under_pct", "round_multiple",
    "round_min", "benford_min_amount",
}
_INT = {"rni_days", "dup_window_days", "dup_min_score", "bank_change_days", "split_window_days"}
_SECTIONS = {"match", "duplicates", "vendors", "analytics"}
TABLES = ("vendors", "purchase_orders", "receipts", "invoices", "payments")


def _dec(value: object, where: str) -> Decimal:
    if isinstance(value, float):
        value = repr(value)
    try:
        return parse_decimal(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{where}: {exc}") from None


def _tolerance(raw: dict, base: Tolerance, where: str) -> Tolerance:
    known = {f.name for f in fields(Tolerance)}
    unknown = set(raw) - known
    if unknown:
        raise ConfigError(f"{where}: unknown keys {sorted(unknown)}")
    return replace(base, **{k: _dec(v, f"{where}.{k}") for k, v in raw.items()})


def load_config(path: Path | None) -> Config:
    if path is None:
        return Config()
    with path.open("rb") as fh:
        try:
            raw = tomllib.load(fh)
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"{path.name}: {exc}") from None
    return config_from_dict(raw)


def config_from_dict(raw: dict) -> Config:
    cfg = Config()
    allowed_top = {"columns", "files", "tolerance", "uom", "date_format", "as_of"} | _SECTIONS
    unknown = set(raw) - allowed_top
    if unknown:
        raise ConfigError(f"unknown top-level keys {sorted(unknown)}")

    for table, mapping in raw.get("columns", {}).items():
        if table not in TABLES:
            raise ConfigError(f"columns.{table}: unknown table (use one of {list(TABLES)})")
        cfg.columns[table] = {str(k): str(v) for k, v in mapping.items()}

    for table, name in raw.get("files", {}).items():
        if table not in TABLES:
            raise ConfigError(f"files.{table}: unknown table")
        name = str(name)
        if is_absolute_any(name) or escapes(name):
            raise ConfigError(f"files.{table}: use a path relative to the data folder")
        cfg.files[table] = name

    tol = dict(raw.get("tolerance", {}))
    per_vendor = tol.pop("vendor", {})
    cfg.tolerance = _tolerance(tol, Tolerance(), "tolerance")
    for vendor_id, override in per_vendor.items():
        cfg.vendor_tolerance[str(vendor_id)] = _tolerance(
            override, cfg.tolerance, f"tolerance.vendor.{vendor_id}"
        )

    rules = list(BUILTIN_UOM)
    for i, rule in enumerate(raw.get("uom", [])):
        try:
            rules.append(
                UomRule(
                    str(rule["from"]).upper(),
                    str(rule["to"]).upper(),
                    _dec(rule["factor"], f"uom[{i}].factor"),
                    str(rule.get("item", "")),
                )
            )
        except KeyError as exc:
            raise ConfigError(f"uom[{i}]: missing {exc}") from None
        if rules[-1].factor <= 0:
            raise ConfigError(f"uom[{i}]: factor must be positive")
    cfg.uom = rules

    if "date_format" in raw:
        cfg.date_format = str(raw["date_format"])
    if "as_of" in raw:
        cfg.as_of = parse_date(raw["as_of"])

    for section in _SECTIONS:
        for key, value in raw.get(section, {}).items():
            where = f"{section}.{key}"
            if key in _DEC:
                setattr(cfg, key, _dec(value, where))
            elif key in _INT:
                if not isinstance(value, int) or isinstance(value, bool):
                    raise ConfigError(f"{where}: expected an integer")
                setattr(cfg, key, value)
            elif key == "holiday_calendar":
                if value not in ("us_federal", "none"):
                    raise ConfigError(f"{where}: use 'us_federal' or 'none'")
                cfg.holiday_calendar = value
            elif key == "extra_holidays":
                cfg.extra_holidays = [parse_date(v) for v in value]
            else:
                raise ConfigError(f"{where}: unknown key")
    return cfg
