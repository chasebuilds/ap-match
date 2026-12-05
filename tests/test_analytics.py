import math
from datetime import date, timedelta
from decimal import Decimal

import pytest
from conftest import DAY, dataset, il, pay

from ap_match.analytics import (
    EXPECTED,
    benford_finding,
    benford_first_two,
    conformity,
    expected_noise_mad,
    first_two_digits,
    off_day_postings,
    round_amounts,
    threshold_tests,
    us_federal_holidays,
    z_stat,
)
from ap_match.config import Config

D = Decimal


def test_expected_probabilities():
    assert len(EXPECTED) == 90
    assert math.isclose(sum(EXPECTED.values()), 1.0, abs_tol=1e-12)
    # hand values: log10(1 + 1/d)
    assert math.isclose(EXPECTED[10], 0.0413926852, abs_tol=1e-10)
    assert math.isclose(EXPECTED[20], 0.0211892991, abs_tol=1e-10)
    assert math.isclose(EXPECTED[99], 0.0043648054, abs_tol=1e-10)


@pytest.mark.parametrize(("value", "digits"), [
    ("10", 10), ("10.00", 10), ("99.99", 99), ("5", 50), ("0.0123", 12), ("-345.10", 34),
    ("1000000", 10), ("120", 12),
])
def test_first_two_digits(value, digits):
    assert first_two_digits(D(value)) == digits


def test_first_two_digits_zero():
    assert first_two_digits(D(0)) is None


def test_mad_matches_hand_calculation():
    # amounts -> pairs 10, 10, 20, 99; n = 4. Actual shares 0.5, 0.25, 0.25, all above expected,
    # so sum|a - e| = (1 - e10 - e20 - e99) + (0.5 - e10) + (0.25 - e20) + (0.25 - e99)
    #             = 2 - 2 * (0.0413926852 + 0.0211892991 + 0.0043648054) = 1.8661064206
    # MAD = 1.8661064206 / 90 = 0.0207345158
    result = benford_first_two([D("10.00"), D("10.50"), D("20"), D("99.10"), D("3.00")])
    assert result.n == 4 and result.excluded == 1
    assert math.isclose(result.mad, 0.0207345158, abs_tol=1e-9)
    assert result.band == "nonconformity"


def test_z_stat_hand_value():
    # d = 10, n = 4, actual 0.5: |0.5 - 0.0413927| = 0.4586073; minus 1/8 -> 0.3336073
    # sd = sqrt(0.0413927 * 0.9586073 / 4) = 0.0995980 ; z = 3.34953
    assert math.isclose(z_stat(0.5, EXPECTED[10], 4), 3.34953, abs_tol=1e-4)
    # continuity correction skipped when it is larger than the gap
    assert math.isclose(z_stat(0.0414, EXPECTED[10], 4), (0.0414 - EXPECTED[10]) / math.sqrt(
        EXPECTED[10] * (1 - EXPECTED[10]) / 4), rel_tol=1e-9)


@pytest.mark.parametrize(("mad", "band"), [
    (0.0, "close conformity"), (0.0012, "close conformity"),
    (0.00120001, "acceptable conformity"), (0.0018, "acceptable conformity"),
    (0.0018001, "marginally acceptable conformity"), (0.0022, "marginally acceptable conformity"),
    (0.0022001, "nonconformity"),
])
def test_nigrini_first_two_bands(mad, band):
    assert conformity(mad) == band


def test_log_uniform_population_conforms():
    n = 20000
    amounts = [D(f"{10 ** (1 + 4 * (k + 0.5) / n):.2f}") for k in range(n)]
    result = benford_first_two(amounts)
    assert result.band == "close conformity"
    assert benford_finding(result) is None


def test_uniform_population_is_flagged():
    amounts = [D(100 + (k * 37) % 900) for k in range(5000)]
    result = benford_first_two(amounts)
    assert result.band == "nonconformity"
    f = benford_finding(result)
    assert f and f.type == "benford_nonconformity" and f.keys == ("population",)


def test_noise_mad_shrinks_with_n():
    assert expected_noise_mad(100) > expected_noise_mad(1000) > expected_noise_mad(10000)
    # at n = 10000 sampling noise is about 0.0008, inside close conformity
    assert expected_noise_mad(10000) < 0.0012


def test_small_sample_nonconformity_is_not_reported():
    result = benford_first_two([D(x) for x in ("12.10", "48.00", "77.70", "31.00", "95.20")])
    assert result.band == "nonconformity"
    assert benford_finding(result) is None


def test_holidays_2026_with_observance():
    h = us_federal_holidays(2026)
    expected = {date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 5, 25),
                date(2026, 6, 19), date(2026, 7, 3), date(2026, 9, 7), date(2026, 10, 12),
                date(2026, 11, 11), date(2026, 11, 26), date(2026, 12, 25)}
    assert set(h) == expected
    assert "observed" in h[date(2026, 7, 3)]


def test_new_years_observed_in_previous_year():
    assert date(2021, 12, 31) in us_federal_holidays(2021)  # 2022-01-01 was a Saturday
    assert date(2022, 1, 1) not in us_federal_holidays(2022)
    assert date(2020, 6, 19) not in us_federal_holidays(2020)  # before Juneteenth existed


def invoices(lines):
    return dataset(invoice_lines=lines).invoices()


def test_round_amounts():
    found = round_amounts(invoices([
        il("A", qty="1", price="5000.00"), il("B", qty="1", price="5000.01"),
        il("C", qty="1", price="500"), il("D", qty="2", price="1500")]), Config())
    assert sorted(f.keys[0] for f in found) == ["A", "D"]


def test_threshold_split_and_just_under():
    cfg = Config(approval_threshold=D(5000), split_window_days=3)
    lines = [il("A", qty="1", price="2600"), il("B", qty="1", price="2600", day=DAY + timedelta(3)),
             il("C", qty="1", price="4900", vendor="V2")]
    found = threshold_tests(invoices(lines), cfg)
    split = [f for f in found if f.type == "threshold_split"]
    assert len(split) == 1 and set(split[0].keys) == {"A", "B"}
    assert [f.keys for f in found if f.type == "just_under_threshold"] == [("C",)]

    apart = [il("A", qty="1", price="2600"), il("B", qty="1", price="2600", day=DAY + timedelta(4))]
    assert not [f for f in threshold_tests(invoices(apart), cfg) if f.type == "threshold_split"]
    small = [il("A", qty="1", price="2400"), il("B", qty="1", price="2500", day=DAY)]
    assert not [f for f in threshold_tests(invoices(small), cfg) if f.type == "threshold_split"]
    tiny = [il(f"T{k}", qty="1", price="1900") for k in range(4)]  # under the 40% floor
    assert not [f for f in threshold_tests(invoices(tiny), cfg) if f.type == "threshold_split"]


def test_off_day_postings():
    saturday, holiday, monday = date(2026, 3, 7), date(2026, 5, 25), date(2026, 3, 9)
    lines = [il("A", posting=saturday), il("B", posting=holiday), il("C", posting=monday)]
    ds = dataset(invoice_lines=lines, payments=[pay("P1", "V1", "1", date(2026, 3, 8))])
    found = off_day_postings(ds, ds.invoices(), Config())
    assert sorted(f.keys[0] for f in found) == ["A", "B", "P1"]
    assert "Memorial Day" in next(f for f in found if f.keys == ("B",)).explanation

    none = off_day_postings(ds, ds.invoices(), Config(holiday_calendar="none"))
    assert sorted(f.keys[0] for f in none) == ["A", "P1"]
    extra = off_day_postings(ds, ds.invoices(), Config(holiday_calendar="none",
                                                       extra_holidays=[monday]))
    assert "C" in {f.keys[0] for f in extra}
