from datetime import timedelta
from decimal import Decimal

from conftest import DAY, dataset, il, po, rc

from ap_match.config import Config, Tolerance, UomRule, config_from_dict
from ap_match.match import run_match

D = Decimal
AS_OF = DAY + timedelta(days=10)


def run(ds, cfg=None, as_of=AS_OF):
    lines, findings = run_match(ds, cfg or Config(), as_of)
    return {r.key: r for r in lines}, findings


def types(findings):
    return sorted(f.type for f in findings)


def test_exact_three_way_match():
    lines, findings = run(dataset(po_lines=[po("P1")], receipts=[rc("P1")],
                                  invoice_lines=[il("I1", "P1")]))
    assert lines["P1/1"].status == "matched"
    assert findings == []


def test_price_tolerance_edge_is_inclusive():
    cfg = config_from_dict({"tolerance": {"price_pct": "2", "price_abs": "0.01"}})
    ok = dataset(po_lines=[po("P1", price="100")], receipts=[rc("P1")],
                 invoice_lines=[il("I1", "P1", price="102.00")])
    lines, findings = run(ok, cfg)
    assert lines["P1/1"].status == "matched" and findings == []

    over = dataset(po_lines=[po("P1", price="100")], receipts=[rc("P1")],
                   invoice_lines=[il("I1", "P1", price="102.01")])
    lines, findings = run(over, cfg)
    assert lines["P1/1"].status == "price_variance"
    assert types(findings) == ["price_variance"]
    assert findings[0].amount == D("20.10")  # 2.01 x 10
    assert findings[0].keys == ("I1", "P1/1")

    under = dataset(po_lines=[po("P1", price="100")], receipts=[rc("P1")],
                    invoice_lines=[il("I1", "P1", price="97.99")])
    assert run(under, cfg)[0]["P1/1"].status == "price_variance"


def test_absolute_price_tolerance_wins_on_cheap_items():
    cfg = config_from_dict({"tolerance": {"price_pct": "2", "price_abs": "0.05"}})
    passes = dataset(po_lines=[po("P1", price="1.00")], receipts=[rc("P1")],
                     invoice_lines=[il("I1", "P1", price="1.05")])
    fails = dataset(po_lines=[po("P1", price="1.00")], receipts=[rc("P1")],
                    invoice_lines=[il("I1", "P1", price="1.06")])
    assert run(passes, cfg)[1] == []
    assert types(run(fails, cfg)[1]) == ["price_variance"]


def test_vendor_override():
    cfg = config_from_dict({"tolerance": {"price_pct": "2", "vendor": {"V2": {"price_pct": "10"}}}})
    for vendor, expected in (("V1", ["price_variance"]), ("V2", [])):
        ds = dataset(po_lines=[po("P1", price="100", vendor=vendor)], receipts=[rc("P1")],
                     invoice_lines=[il("I1", "P1", price="109", vendor=vendor)])
        assert types(run(ds, cfg)[1]) == expected


def test_partial_receipts_and_invoices_across_two_invoices():
    ds = dataset(
        po_lines=[po("P1", qty="100", price="5")],
        receipts=[rc("P1", qty="40"), rc("P1", qty="60", day=DAY + timedelta(days=5))],
        invoice_lines=[il("IA", "P1", qty="40", price="5"),
                       il("IB", "P1", qty="60", price="5", day=DAY + timedelta(days=6))],
    )
    lines, findings = run(ds)
    line = lines["P1/1"]
    assert (line.received, line.invoiced, line.status) == (D(100), D(100), "matched")
    assert line.invoice_ids == ["IA", "IB"]
    assert findings == []


def test_partial_flow_with_open_balance_is_matched():
    ds = dataset(po_lines=[po("P1", qty="100")], receipts=[rc("P1", qty="40")],
                 invoice_lines=[il("I1", "P1", qty="40")])
    lines, findings = run(ds)
    assert lines["P1/1"].status == "matched"
    assert "60 EA not yet received" in lines["P1/1"].note
    assert findings == []


def test_qty_variance_and_its_tolerance_edge():
    base = dict(po_lines=[po("P1", qty="50")], receipts=[rc("P1", qty="40")],
                invoice_lines=[il("I1", "P1", qty="45")])
    lines, findings = run(dataset(**base))
    assert lines["P1/1"].status == "qty_variance"
    assert "invoiced 45 EA but received 40" in findings[0].explanation
    assert findings[0].amount == D("500.00")

    edge = config_from_dict({"tolerance": {"qty_abs": "5"}})
    assert run(dataset(**base), edge)[1] == []
    pct = config_from_dict({"tolerance": {"qty_pct": "12.5"}})  # 12.5% of 40 = 5
    assert run(dataset(**base), pct)[1] == []
    tight = config_from_dict({"tolerance": {"qty_pct": "12.4"}})
    assert types(run(dataset(**base), tight)[1]) == ["qty_variance"]


def test_over_receipt_and_over_invoice_against_order():
    ds = dataset(po_lines=[po("P1", qty="10")], receipts=[rc("P1", qty="12")],
                 invoice_lines=[il("I1", "P1", qty="12")])
    lines, findings = run(ds)
    assert lines["P1/1"].status == "qty_variance"
    assert "against 10 ordered" in findings[0].explanation


def test_invoiced_not_received():
    ds = dataset(po_lines=[po("P1")], invoice_lines=[il("I1", "P1")])
    lines, findings = run(ds)
    assert lines["P1/1"].status == "invoiced_not_received"
    assert types(findings) == ["invoiced_not_received"]
    assert findings[0].severity == "high"


def test_received_not_invoiced_ages_from_oldest_uninvoiced_receipt():
    old = DAY
    ds = dataset(po_lines=[po("P1", qty="10")], receipts=[rc("P1", qty="10", day=old)])
    lines, findings = run(ds, as_of=old + timedelta(days=31))
    assert lines["P1/1"].status == "received_not_invoiced"
    assert types(findings) == ["received_not_invoiced"]
    lines, findings = run(ds, as_of=old + timedelta(days=30))
    assert lines["P1/1"].status == "open" and findings == []
    assert "awaiting invoice" in lines["P1/1"].note

    # FIFO: the first receipt is billed, the second (young) one is not -> not overdue yet
    ds = dataset(po_lines=[po("P1", qty="10")],
                 receipts=[rc("P1", qty="5", day=old), rc("P1", qty="5", day=old + timedelta(20))],
                 invoice_lines=[il("I1", "P1", qty="5")])
    lines, findings = run(ds, as_of=old + timedelta(days=45))
    assert findings == [] and lines["P1/1"].status == "matched"
    lines, findings = run(ds, as_of=old + timedelta(days=51))
    assert types(findings) == ["received_not_invoiced"]


def test_unit_of_measure_conversion():
    cfg = Config(uom=[UomRule("BOX", "EA", D(10), "PAPER")])
    ds = dataset(po_lines=[po("P1", qty="20", price="5.00", item="PAPER")],
                 receipts=[rc("P1", qty="2", uom="BOX")],
                 invoice_lines=[il("I1", "P1", qty="2", price="50.00", uom="BOX")])
    lines, findings = run(ds, cfg)
    assert (lines["P1/1"].received, lines["P1/1"].invoiced) == (D(20), D(20))
    assert findings == []

    ds = dataset(po_lines=[po("P1", qty="20", price="5.00", item="PAPER")],
                 receipts=[rc("P1", qty="20")],
                 invoice_lines=[il("I1", "P1", qty="2", price="55.00", uom="BOX")])
    lines, findings = run(ds, cfg)
    assert types(findings) == ["price_variance"]
    assert "5.5 per EA" in findings[0].explanation


def test_unknown_unit_is_reported():
    ds = dataset(po_lines=[po("P1", item="PAPER")], receipts=[rc("P1", uom="PALLET")],
                 invoice_lines=[il("I1", "P1", uom="CRATE")])
    _, findings = run(ds)
    assert types(findings).count("unknown_uom") == 2


def test_freight_cap_and_tax_rate():
    cfg = Config(tax_rate_pct=D(6))
    goods = [il("I1", "P1", qty="10", price="100")]
    ok = [*goods, il("I1", amount="100.00", qty=None, price=None, line_type="freight"),
          il("I1", amount="60.00", qty=None, price=None, line_type="tax")]
    _, findings = run(dataset(po_lines=[po("P1")], receipts=[rc("P1")], invoice_lines=ok), cfg)
    assert findings == []
    bad = [*goods, il("I1", amount="100.01", qty=None, price=None, line_type="freight"),
           il("I1", amount="61.00", qty=None, price=None, line_type="tax")]
    _, findings = run(dataset(po_lines=[po("P1")], receipts=[rc("P1")], invoice_lines=bad), cfg)
    titles = sorted(f.title for f in findings)
    assert titles == ["Freight above allowance", "Tax does not match the configured rate"]
    assert all(f.type == "price_variance" for f in findings)


def test_two_way_service_match_with_partial_invoices():
    svc = po("S1", qty="1", price="1000", match_type="2way")
    ok = dataset(po_lines=[svc], invoice_lines=[
        il("IA", "S1", qty=None, price=None, amount="400", line_type="service"),
        il("IB", "S1", qty=None, price=None, amount="600", line_type="service")])
    lines, findings = run(ok)
    assert lines["S1/1"].status == "matched" and findings == []

    over = dataset(po_lines=[svc], invoice_lines=[
        il("IA", "S1", qty=None, price=None, amount="400", line_type="service"),
        il("IB", "S1", qty=None, price=None, amount="700", line_type="service")])
    lines, findings = run(over)
    assert lines["S1/1"].status == "price_variance"
    assert findings[0].amount == D("100.00")
    assert set(findings[0].keys) == {"S1/1", "IA", "IB"}


def test_no_po_blank_and_bogus():
    ds = dataset(po_lines=[po("P1")], invoice_lines=[
        il("I1"), il("I2", "P-NOPE"), il("I3", "P1", po_line="9")])
    _, findings = run(ds)
    by_inv = {f.keys[0]: f for f in findings}
    assert by_inv["I1"].severity == "medium"
    assert "PO that does not exist" in by_inv["I2"].title
    assert "PO line that does not exist" in by_inv["I3"].title


def test_vendor_mismatch():
    ds = dataset(po_lines=[po("P1", vendor="V1")], receipts=[rc("P1")],
                 invoice_lines=[il("I1", "P1", vendor="V7")])
    assert types(run(ds)[1]) == ["vendor_mismatch"]


def test_orphan_receipt():
    _, findings = run(dataset(receipts=[rc("P-GONE")], invoice_lines=[]))
    assert types(findings) == ["orphan_receipt"]


def test_tolerance_defaults():
    assert Tolerance().price_pct == D(2) and Tolerance().qty_pct == D(0)
