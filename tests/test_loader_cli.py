import csv
import json
from decimal import Decimal

import pytest

from ap_match.cli import main
from ap_match.config import Config, config_from_dict
from ap_match.evaluate import evaluate, markdown_table, score_findings
from ap_match.loader import LoadError, load_dataset, map_columns
from ap_match.models import Finding
from ap_match.report import safe_cell

D = Decimal


def write_csv(path, rows):
    with path.open("w", encoding="utf-8", newline="") as fh:
        csv.writer(fh).writerows(rows)


def test_header_autodetect(tmp_path):
    write_csv(tmp_path / "invoices.csv", [
        ["Invoice #", "Vendor No", "Inv Date", "PO", "PO Line", "Quantity", "Unit Price",
         "Line Amount"],
        ["INV-1", "V1", "2026-03-02", "P1", "1", "10", "$1,000.00", "$10,000.00"],
    ])
    ds = load_dataset(tmp_path, Config())
    line = ds.invoice_lines[0]
    assert (line.invoice_number, line.vendor_id, line.po_number) == ("INV-1", "V1", "P1")
    assert line.unit_price == D("1000.00") and line.amount == D("10000.00")
    assert line.invoice_id == "V1|INV-1|2026-03-02"
    assert ds.sources == {"invoices": "invoices.csv"}


def test_amount_derived_from_qty_and_price(tmp_path):
    write_csv(tmp_path / "invoices.csv", [
        ["invoice_number", "vendor_id", "invoice_date", "qty", "unit_price"],
        ["9", "V1", "2026-03-02", "3", "0.335"],
    ])
    assert load_dataset(tmp_path, Config()).invoice_lines[0].amount == D("1.01")


def test_explicit_mapping_and_custom_file(tmp_path):
    (tmp_path / "ap").mkdir()
    write_csv(tmp_path / "ap" / "bills.csv", [
        ["Doc", "Supplier", "Dt", "Value"], ["X1", "V9", "02/03/2026", "12.50"]])
    cfg = config_from_dict({
        "files": {"invoices": "ap/bills.csv"}, "date_format": "%d/%m/%Y",
        "columns": {"invoices": {"invoice_number": "Doc", "vendor_id": "Supplier",
                                 "invoice_date": "Dt", "amount": "Value"}}})
    line = load_dataset(tmp_path, cfg).invoice_lines[0]
    assert (line.invoice_number, line.vendor_id, str(line.invoice_date), line.amount) == (
        "X1", "V9", "2026-03-02", D("12.50"))


def test_missing_columns_error_lists_them():
    with pytest.raises(LoadError, match="invoice_date"):
        map_columns("invoices", ["invoice_number", "vendor_id", "amount"], {})
    with pytest.raises(LoadError, match="not found"):
        map_columns("invoices", ["a"], {"invoice_number": "Missing"})


def test_bad_values_report_row_number(tmp_path):
    write_csv(tmp_path / "invoices.csv", [
        ["invoice_number", "vendor_id", "invoice_date", "amount"],
        ["1", "V1", "2026-03-02", "10"], ["2", "V1", "2026-13-40", "10"]])
    with pytest.raises(LoadError, match="row 3"):
        load_dataset(tmp_path, Config())


def test_no_invoices_file(tmp_path):
    with pytest.raises(LoadError, match="no invoices"):
        load_dataset(tmp_path, Config())


def test_xlsx_input(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    from datetime import datetime

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["invoice_number", "vendor_id", "invoice_date", "qty", "unit_price", "amount"])
    ws.append([1001, "V1", datetime(2026, 3, 2), 3, 12.1, 36.3])
    wb.save(tmp_path / "invoices.xlsx")
    line = load_dataset(tmp_path, Config()).invoice_lines[0]
    assert line.invoice_number == "1001"
    assert line.unit_price == D("12.1") and line.amount == D("36.3")
    assert str(line.invoice_date) == "2026-03-02"


def test_safe_cell():
    assert safe_cell("=HYPERLINK(1)") == "'=HYPERLINK(1)"
    assert safe_cell("@SUM") == "'@SUM" and safe_cell("ok") == "ok"


def test_cli_generate_run_outputs(tmp_path, capsys):
    data, out = tmp_path / "data", tmp_path / "out"
    assert main(["generate", str(data), "--seed", "7", "--pos", "50"]) == 0
    assert main(["run", str(data), "--out", str(out)]) == 0
    text = capsys.readouterr().out
    assert "exceptions:" in text
    for name in ("exceptions.csv", "results.json", "report.html"):
        body = (out / name).read_text(encoding="utf-8")
        # never leak local paths into outputs
        assert str(tmp_path) not in body and str(tmp_path.as_posix()) not in body
        assert "\u2014" not in body
    html = (out / "report.html").read_text(encoding="utf-8")
    assert "http://" not in html and "https://" not in html and "@import" not in html
    assert "__AP_MATCH_DATA__" not in html
    result = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert set(result["inputs"].values()) == {"vendors.csv", "purchase_orders.csv",
                                              "receipts.csv", "invoices.csv", "payments.csv"}
    assert result["findings"] and all(f["id"].startswith("EX-") for f in result["findings"])
    with (out / "exceptions.csv").open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == len(result["findings"])
    assert main(["run", str(data), "--out", str(out), "--quiet", "--fail-on", "high"]) == 2


def test_cli_errors(tmp_path, capsys):
    assert main(["run", str(tmp_path / "missing")]) == 1
    (tmp_path / "d").mkdir()
    assert main(["run", str(tmp_path / "d"), "--out", str(tmp_path / "o")]) == 1
    assert "no invoices" in capsys.readouterr().err
    (tmp_path / "d" / "ap-match.toml").write_text("[match]\nbogus = 1\n", encoding="utf-8")
    write_csv(tmp_path / "d" / "invoices.csv",
              [["invoice_number", "vendor_id", "invoice_date", "amount"],
               ["1", "V", "2026-01-02", "1"]])
    assert main(["run", str(tmp_path / "d"), "--out", str(tmp_path / "o")]) == 1
    assert "bogus" in capsys.readouterr().err


def test_clean_generated_data_has_no_match_or_duplicate_exceptions(tmp_path):
    data, out = tmp_path / "clean", tmp_path / "out"
    main(["generate", str(data), "--seed", "3", "--clean", "--pos", "60"])
    main(["run", str(data), "--out", str(out), "--quiet"])
    result = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert not {f["category"] for f in result["findings"]} & {"match", "duplicates", "vendors"}


def test_score_findings_rules():
    items = [{"type": "dup_exact", "keys": ["B", "A"], "touched": ["A", "B", "P1/1"]}]
    findings = [
        Finding("dup_exact", "high", 90, "", "", ("B", "A")),
        Finding("qty_variance", "high", 60, "", "", ("P1/1", "A", "B")),
        Finding("dup_exact", "high", 90, "", "", ("Z", "Y")),
    ]
    scored = score_findings(findings, items)
    assert scored["dup_exact"] == {"injected": 1, "detected": 1, "tp": 1, "fp": 1, "collateral": 0}
    assert scored["qty_variance"]["collateral"] == 1


def test_eval_one_seed_finds_every_planted_fault(tmp_path):
    report = evaluate([11], n_pos=60, workdir=tmp_path)
    planted = [r for r in report["rows"] if r["injected"]]
    assert planted
    assert all(r["recall"] == 1.0 for r in planted), markdown_table(report)
    assert "| type |" in markdown_table(report)
