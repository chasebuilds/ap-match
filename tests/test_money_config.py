from datetime import date
from decimal import Decimal

import pytest

from ap_match.config import ConfigError, Tolerance, config_from_dict
from ap_match.money import cents, parse_date, parse_decimal, plain
from ap_match.paths import escapes, is_absolute_any

D = Decimal


@pytest.mark.parametrize(("text", "want"), [
    ("1,234.50", "1234.50"), ("$12", "12"), ("(45.00)", "-45.00"), ("45.00-", "-45.00"),
    (" 7 ", "7"), ("0.1", "0.1"), ("-3.333", "-3.333"),
])
def test_parse_decimal(text, want):
    assert parse_decimal(text) == D(want)


@pytest.mark.parametrize("bad", ["", "abc", "1.2.3", "NaN", "Infinity"])
def test_parse_decimal_rejects(bad):
    with pytest.raises(ValueError):
        parse_decimal(bad)


def test_floats_refused():
    with pytest.raises(TypeError):
        parse_decimal(0.1)


def test_cents_rounds_half_up_and_plain():
    assert cents(D("2.345")) == D("2.35")
    assert plain(D("12.500")) == "12.5"
    assert plain(D("1E+3")) == "1000"
    assert plain(D("0.000")) == "0"


def test_parse_date():
    assert parse_date("2026-03-02") == date(2026, 3, 2)
    assert parse_date("2026-03-02T10:00:00") == date(2026, 3, 2)
    assert parse_date("03/02/2026", "%m/%d/%Y") == date(2026, 3, 2)
    with pytest.raises(ValueError, match="ISO"):
        parse_date("03/02/2026")


def test_tolerance_uses_larger_limit():
    tol = Tolerance(qty_pct=D(5), qty_abs=D(2), price_pct=D(2), price_abs=D("0.05"))
    assert tol.qty_allowed(D(100)) == D(5)
    assert tol.qty_allowed(D(10)) == D(2)
    assert tol.price_allowed(D(1)) == D("0.05")
    assert tol.price_allowed(D(100)) == D(2)


def test_config_full():
    cfg = config_from_dict({
        "as_of": "2026-06-30",
        "columns": {"invoices": {"invoice_number": "Doc No"}},
        "files": {"invoices": "ap/invoices.csv"},
        "tolerance": {"price_pct": "3", "vendor": {"V9": {"price_abs": "1"}}},
        "uom": [{"from": "box", "to": "ea", "factor": "12", "item": "PEN"}],
        "match": {"rni_days": 45, "tax_rate_pct": "6.25"},
        "analytics": {"approval_threshold": 2500, "extra_holidays": ["2026-12-24"]},
    })
    assert cfg.as_of == date(2026, 6, 30)
    assert cfg.tolerance.price_pct == D(3)
    # vendor override inherits the base and replaces one field
    assert cfg.tolerance_for("V9").price_pct == D(3)
    assert cfg.tolerance_for("V9").price_abs == D(1)
    assert cfg.tolerance_for("V1") is cfg.tolerance
    assert cfg.uom_factor("PEN", "BOX", "EA") == D(12)
    assert cfg.uom_factor("PEN", "EA", "BOX") == D(1) / D(12)
    assert cfg.uom_factor("OTHER", "BOX", "EA") is None
    assert cfg.uom_factor("OTHER", "DZ", "EA") == D(12)  # built in
    assert cfg.uom_factor("X", "EA", "ea") == D(1)
    assert cfg.rni_days == 45 and cfg.tax_rate_pct == D("6.25")
    assert cfg.approval_threshold == D(2500)
    assert cfg.extra_holidays == [date(2026, 12, 24)]


@pytest.mark.parametrize("raw", [
    {"nonsense": 1},
    {"match": {"rni_days": "thirty"}},
    {"match": {"made_up": 1}},
    {"tolerance": {"price_pct": "x"}},
    {"tolerance": {"wrong": "1"}},
    {"columns": {"bogus_table": {}}},
    {"uom": [{"from": "BOX", "to": "EA", "factor": "0"}]},
    {"uom": [{"from": "BOX", "factor": "2"}]},
    {"files": {"invoices": "C:\\data\\invoices.csv"}},
    {"files": {"invoices": "/srv/invoices.csv"}},
    {"files": {"invoices": "..\\..\\invoices.csv"}},
    {"analytics": {"holiday_calendar": "mars"}},
])
def test_config_errors(raw):
    with pytest.raises(ConfigError):
        config_from_dict(raw)


@pytest.mark.parametrize(("text", "absolute"), [
    ("C:\\Users\\x\\file.csv", True), ("C:/x/file.csv", True), ("\\\\server\\share\\f", True),
    ("/home/x/file.csv", True), ("D:relative.csv", True), ("data/file.csv", False),
    ("file.csv", False), ("..\\file.csv", False),
])
def test_is_absolute_any(text, absolute):
    assert is_absolute_any(text) is absolute


def test_escapes():
    assert escapes("../x.csv") and escapes("a/../../x") and escapes("..\\x.csv")
    assert not escapes("a/../x.csv") and not escapes("./x.csv")
