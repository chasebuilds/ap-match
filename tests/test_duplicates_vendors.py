from datetime import timedelta

import pytest
from conftest import DAY, dataset, il, pay, vendor

from ap_match.config import Config
from ap_match.duplicates import find_duplicates, normalize_number, one_edit_apart
from ap_match.vendors import check_vendors, is_po_box, normalize_name, tax_id_missing


@pytest.mark.parametrize(("raw", "norm"), [
    ("INV-0012", "12"), ("12", "12"), ("#0012", "12"), ("inv 12", "12"), ("INV-OO12", "12"),
    ("I012", "12"), ("A-1O5", "105"), ("0000", "0"), ("26-0042", "260042"), ("SI000105", "105"),
    ("1l0", "110"), ("", ""),
])
def test_normalize_number(raw, norm):
    assert normalize_number(raw) == norm


def test_one_edit_apart():
    assert one_edit_apart("1234", "1243")  # transposition
    assert one_edit_apart("1234", "1235")  # substitution
    assert one_edit_apart("1234", "12345") and one_edit_apart("12345", "1234")
    assert not one_edit_apart("1234", "1234")
    assert not one_edit_apart("1234", "4321")
    assert not one_edit_apart("1234", "1256")


def dups(lines, vendors=(), payments=(), cfg=None):
    ds = dataset(invoice_lines=list(lines), vendors=list(vendors), payments=list(payments))
    return find_duplicates(ds, cfg or Config())


def one(lines, **kw):
    found = dups(lines, **kw)
    assert len(found) == 1, [f.explanation for f in found]
    return found[0]


def test_exact_duplicate():
    f = one([il("A", number="INV-77", qty="1", price="500"),
             il("B", number="INV-77", qty="1", price="500", day=DAY + timedelta(days=4))])
    assert f.type == "dup_exact" and f.keys == ("B", "A") and f.severity == "high"
    assert any("identical invoice number" in r for r in f.reasons)


def test_fuzzy_number_reformat_and_ocr():
    f = one([il("A", number="INV-0012", qty="1", price="500"),
             il("B", number="12", qty="1", price="500", day=DAY + timedelta(days=30))])
    assert f.type == "dup_fuzzy_number" and "normalize to '12'" in f.explanation
    f = one([il("A", number="INV-1010", qty="1", price="500"),
             il("B", number="INV-1O1O", qty="1", price="500", day=DAY + timedelta(days=30))])
    assert f.type == "dup_fuzzy_number"


def test_one_character_typo_needs_equal_amount():
    f = one([il("A", number="4821", qty="1", price="900"),
             il("B", number="4812", qty="1", price="900", day=DAY + timedelta(days=40))])
    assert f.type == "dup_fuzzy_number" and "differ by one character" in f.explanation
    assert dups([il("A", number="4821", qty="1", price="900"),
                 il("B", number="4812", qty="1", price="901", day=DAY + timedelta(days=40))]) == []


def test_amount_window_edge():
    cfg = Config(dup_window_days=10)
    a = il("A", number="100", qty="1", price="777.77")
    inside = il("B", number="555", qty="1", price="777.77", day=DAY + timedelta(days=10))
    outside = il("B", number="555", qty="1", price="777.77", day=DAY + timedelta(days=11))
    assert one([a, inside], cfg=cfg).type == "dup_amount_window"
    assert dups([a, outside], cfg=cfg) == []


def test_different_amounts_far_apart_are_not_duplicates():
    assert dups([il("A", number="INV-0012", qty="1", price="500"),
                 il("B", number="12", qty="1", price="900", day=DAY + timedelta(days=60))]) == []


def test_cross_vendor_with_different_bank():
    f = one([il("A", number="INV-3001", qty="1", price="2500", vendor="V1"),
             il("B", number="3001", qty="1", price="2500", vendor="V2",
                day=DAY + timedelta(days=15))],
            vendors=[vendor("V1", bank="B-1"), vendor("V2", bank="B-2")])
    assert f.type == "dup_cross_vendor"
    assert "vendor master bank accounts differ" in f.reasons


def test_paid_to_different_bank_accounts_adds_evidence():
    lines = [il("A", number="9", qty="1", price="50"),
             il("B", number="9", qty="1", price="50", day=DAY + timedelta(days=2))]
    f = one(lines, payments=[pay("P1", "V1", "50", DAY, "A", "B-1"),
                             pay("P2", "V1", "50", DAY, "B", "B-9")])
    assert "paid to different bank accounts" in f.reasons


def test_score_threshold_drops_weak_pairs():
    lines = [il("A", number="INV-0012", qty="1", price="500"),
             il("B", number="12", qty="1", price="900", day=DAY + timedelta(days=3))]
    assert dups(lines, cfg=Config(dup_min_score=60)) == []  # 40 + 10 (window) = 50
    assert len(dups(lines, cfg=Config(dup_min_score=50))) == 1


# ---- vendors ------------------------------------------------------------------------------

def vchecks(vendors, payments=(), cfg=None):
    return check_vendors(dataset(vendors=list(vendors), payments=list(payments)), cfg or Config())


def test_normalize_name():
    assert normalize_name("Pinecone Office Goods, L.L.C.") == normalize_name(
        "PINECONE OFFICE GOODS LLC") == "pinecone office goods"
    assert normalize_name("The Bolt & Nut Co.") == "bolt and nut"


def test_duplicate_vendor_by_name_and_address():
    found = vchecks([vendor("V1", "Pinecone Office Goods LLC", "12 Example Street, Mockford"),
                     vendor("V2", "Pinecone Office Goods, L.L.C.", "12 Example St., Mockford",
                            tax_id="22-2222222")])
    f = next(x for x in found if x.type == "vendor_duplicate")
    assert f.score == 70 and f.severity == "high"
    assert "same address" in f.reasons


def test_duplicate_vendor_by_bank_or_tax_id():
    found = vchecks([vendor("V1", "Alpha Widgets", bank="X-1"),
                     vendor("V2", "Totally Different Name", bank="X-1", tax_id="33-3")])
    assert [f.reasons for f in found if f.type == "vendor_duplicate"] == [["same bank account"]]
    found = vchecks([vendor("V1", "Alpha Widgets", tax_id="12-345"),
                     vendor("V2", "Beta Gizmos", tax_id="12345")])
    assert [f.reasons for f in found if f.type == "vendor_duplicate"] == [["same tax id"]]


def test_shared_address_alone_is_low():
    found = vchecks([vendor("V1", "Alpha Widgets", "9 Mock Drive", tax_id="1"),
                     vendor("V2", "Beta Gizmos", "9 Mock Dr", tax_id="2")])
    f = next(x for x in found if x.type == "vendor_duplicate")
    assert f.severity == "low"


@pytest.mark.parametrize(("tax", "missing"), [
    ("", True), ("N/A", True), ("none", True), ("000000000", True), ("00-0000000", True),
    ("12-3456789", False),
])
def test_tax_id_missing(tax, missing):
    assert tax_id_missing(tax) is missing


@pytest.mark.parametrize(("addr", "box"), [
    ("PO Box 12, Testburgh", True), ("P.O. Box 9", True), ("p o box 7", True),
    ("Post Office Box 44", True), ("12 Box Elder Street", False), ("1 Example Street", False),
])
def test_po_box(addr, box):
    assert is_po_box(addr) is box


def test_bank_change_window_edges():
    paid = DAY + timedelta(days=60)
    cfg = Config(bank_change_days=30)

    def flagged(changed, amount="15000", day=paid):
        found = vchecks([vendor("V1", bank_changed=changed)],
                        [pay("P1", "V1", amount, day)], cfg)
        return [f for f in found if f.type == "vendor_bank_change"]

    assert flagged(paid - timedelta(days=30))
    assert not flagged(paid - timedelta(days=31))
    assert flagged(paid)
    assert not flagged(paid + timedelta(days=1))
    assert not flagged(paid - timedelta(days=5), amount="9999.99")
    assert flagged(paid - timedelta(days=5), amount="10000")


def test_created_and_paid_same_day():
    found = vchecks([vendor("V1", created=DAY)], [pay("P1", "V1", "100", DAY),
                                                   pay("P2", "V1", "100", DAY)])
    same = [f for f in found if f.type == "vendor_same_day_paid"]
    assert len(same) == 1 and same[0].keys == ("V1", "P1")
    found = vchecks([vendor("V1", created=DAY)], [pay("P1", "V1", "100", DAY + timedelta(1))])
    assert not [f for f in found if f.type == "vendor_same_day_paid"]


def test_number_keys_recover_ocr_letter_after_prefix():
    from ap_match.duplicates import number_keys

    assert "1799" in number_keys("AI799")
    assert number_keys("A1799") == {"1799"}
    assert "105" in number_keys("SI000105")
    assert number_keys("") == set()
    f = one([il("A", number="A1799", qty="1", price="150.17"),
             il("B", number="AI799", qty="1", price="150.17", day=DAY + timedelta(days=30))])
    assert f.type == "dup_fuzzy_number" and "normalize to '1799'" in f.explanation
