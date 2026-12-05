# ap-match

Offline accounts-payable controls for small businesses and bookkeepers. Point it at CSV
(or xlsx) exports of purchase orders, receipts, invoices, the vendor master and payments.
It returns an exception worklist with a plain-language reason on every line, as CSV, JSON
and a self-contained HTML report.

Nothing leaves your machine. The runtime uses the Python standard library only
(`openpyxl` is an optional extra for xlsx input). Money is `Decimal` throughout, never float.

![Overview](docs/overview.png)

| Worklist | Duplicates |
|---|---|
| ![Worklist](docs/worklist.png) | ![Duplicates](docs/duplicates.png) |
| **Three-way match** | **Benford first-two digits** |
| ![Matching](docs/matching.png) | ![Benford](docs/benford.png) |

Dark theme: [docs/overview-dark.png](docs/overview-dark.png). All screenshots show synthetic data from `ap-match generate --seed 1`.

## What it checks

| Area | Exception types | Rule, in short |
|---|---|---|
| Three-way match (PO, receipt, invoice) | `price_variance`, `qty_variance`, `invoiced_not_received`, `received_not_invoiced`, `no_po`, `vendor_mismatch` | Per PO line. Receipts and invoice lines are converted to the PO unit and summed, so partial receipts and invoices split across several bills are handled. Price is checked per invoice line, quantity per PO line. |
| Two-way match | `price_variance` | PO lines marked `2way` (services) compare billed money to the PO amount; no receipt needed. |
| Freight and tax | `price_variance` | Freight above a share of the goods and services subtotal; tax off a configured rate. |
| Duplicate invoices | `dup_exact`, `dup_fuzzy_number`, `dup_amount_window`, `dup_cross_vendor` | Scored pairs with the evidence listed: identical numbers, numbers equal after normalization (`INV-0012` = `#12` = `12`, OCR `O`/`0` and `I`/`1`), one-character typos with the same total, same vendor and total within N days, the same number and amount under two vendor records, payments to different bank accounts. |
| Vendor master | `vendor_duplicate`, `vendor_missing_tax_id`, `vendor_bank_change`, `vendor_po_box`, `vendor_same_day_paid` | Shared tax id, bank account or address, near-identical names after dropping Inc/LLC/Co; bank details changed within N days before a large payment; PO-box-only address; vendor created and paid the same day. |
| Analytics | `benford_nonconformity`, `round_amount`, `threshold_split`, `just_under_threshold`, `off_day_posting` | Benford first-two digits test with MAD; round totals; clusters of invoices each under the approval limit that add up to more than it; postings on weekends or US federal holidays (with observed-day rules). |

### Tolerance rule

A difference passes when it is within the **larger** of the percent limit and the absolute
limit, and a difference equal to the limit passes. Example: price 100.00 with 2% and 0.01
allows 102.00 and flags 102.01. Per-vendor overrides inherit anything they do not set.

### Benford first-two digits

Expected proportion for digits `d` = 10..99 is `log10(1 + 1/d)`. MAD is the mean absolute
difference between actual and expected proportions over the 90 bins. Conformity ranges
for this test, from Nigrini (2012), *Benford's Law: Applications for Forensic Accounting,
Auditing, and Fraud Detection*, Wiley, p. 160:

| MAD | Reading |
|---|---|
| 0.0000 to 0.0012 | close conformity |
| 0.0012 to 0.0018 | acceptable conformity |
| 0.0018 to 0.0022 | marginally acceptable conformity |
| above 0.0022 | nonconformity |

Upper bounds are treated as inclusive. The same values and the page number are quoted in
"Severe testing of Benford's law" (arXiv:2202.05237), which also argues the cutoffs can
mislead. Because MAD shrinks with sample size, the report also shows the MAD that a
perfectly Benford source would show at your sample size from sampling noise alone
(normal approximation of `E|p_hat - p|`). A `benford_nonconformity` exception is raised only
when the MAD is above 0.0022 **and** at least 1.5 times that noise level.

## Install and run

```sh
python -m pip install -e .            # or: pip install -e ".[xlsx]" for Excel input
ap-match generate demo-data --seed 1  # synthetic data with planted faults
ap-match run demo-data --out out      # writes out/exceptions.csv, results.json, report.html
```

`python -m ap_match ...` works the same as `ap-match ...`.

```text
ap-match run DATA_DIR [--config FILE] [--out DIR] [--fail-on high|medium|low] [--quiet]
ap-match generate OUT_DIR [--seed N] [--clean] [--pos N]
ap-match eval [--seeds 1 2 3] [--pos N] [--json FILE]
```

`--fail-on high` exits with code 2 when any high exception exists, for use in a scheduled job.

### Input files

Put these in one folder (`.csv` or `.xlsx`). Only invoices are required; checks that need a
missing file are skipped.

| File | Required columns | Optional columns |
|---|---|---|
| `invoices.csv` (one row per invoice line) | `invoice_number`, `vendor_id`, `invoice_date`, and `amount` or `qty` + `unit_price` | `invoice_id`, `posting_date`, `po_number`, `po_line`, `line_type` (goods, service, freight, tax), `description`, `uom` |
| `purchase_orders.csv` (one row per PO line) | `po_number`, `vendor_id`, `qty`, `unit_price` | `line`, `item`, `description`, `uom`, `po_date`, `match_type` (3way or 2way) |
| `receipts.csv` | `po_number`, `qty` | `receipt_id`, `line`, `uom`, `receipt_date` |
| `vendors.csv` | `vendor_id`, `name` | `address`, `tax_id`, `bank_account`, `created_date`, `bank_changed_date` |
| `payments.csv` | `payment_id`, `vendor_id`, `amount`, `payment_date` | `invoice_id`, `invoice_number`, `bank_account` |

Headers are matched after lowercasing and dropping punctuation, against common spellings
(`Invoice #`, `Inv No`, `Vendor No`, `Line Amount`, `Qty Received`, ...). Where that guesses
wrong, map columns in the config. Dates are ISO (`YYYY-MM-DD`) unless `date_format` is set.
Amounts accept `1,234.50`, `$12`, `(45.00)` and `45.00-`.

Without an `invoice_id` column, lines with the same vendor, number and date are one invoice.

### Config

Optional TOML, read from `DATA_DIR/ap-match.toml` or `--config`. Every key and its default
is in [examples/ap-match.toml](examples/ap-match.toml). File paths in the config must be
relative to the data folder; absolute Windows or POSIX paths and `..` escapes are rejected.

```toml
[tolerance]
price_pct = "2"
price_abs = "0.01"

[tolerance.vendor.V003]
price_pct = "5"

[[uom]]
item = "PAPER-RM"
from = "BOX"
to = "EA"
factor = "10"

[analytics]
approval_threshold = "5000"
```

### Outputs

- `exceptions.csv`: the worklist, sorted by score. Text cells that start with `=`, `+`, `-`
  or `@` are prefixed with `'` so spreadsheet apps do not run them as formulas.
- `results.json`: settings used, summary, every exception, per-PO-line match status, Benford bins.
- `report.html`: one file, no external requests (system fonts, inline CSS and JS, data
  embedded). Views: overview, worklist with filters and search, matching, duplicates,
  vendors, Benford, method. Light and dark (`report.html?theme=dark`, or the Theme button).

Outputs name input files by file name only; no absolute local paths are written.

## Evaluation on synthetic data

**The data is synthetic, and the same author wrote the generator and the detectors.** These
scores only show that the checks fire on the kinds of faults that were planted. They are not
an estimate of accuracy on real books, where faults look different and are not labelled.

`ap-match eval` (or `python scripts/eval.py`) generates three seeds (1, 2, 3) of about 150
invoices each with planted faults, plus a clean version of each seed with no planted faults,
and scores every exception type:

- **planted / found**: planted faults of that type, and how many at least one exception of
  that type points at (recall = found / planted).
- **precision**: exceptions of that type that point at a planted fault of that type, over
  those plus false positives. Shown only for planted types.
- **FP**: exceptions that touch no planted record at all.
- **collateral**: exceptions that touch a planted record but are a different type. A
  duplicate invoice also over-bills its PO line, so a `qty_variance` on that line is correct,
  not noise. Counted separately, not scored.
- **FP on clean**: exceptions raised on the clean datasets (all of them are false positives).

| type | planted | found | precision | recall | FP | collateral | FP on clean |
|---|---:|---:|---:|---:|---:|---:|---:|
| dup_amount_window | 6 | 6 | 1.0 | 1.0 | 0 | 0 | 0 |
| dup_cross_vendor | 3 | 3 | 1.0 | 1.0 | 0 | 0 | 0 |
| dup_exact | 6 | 6 | 1.0 | 1.0 | 0 | 0 | 0 |
| dup_fuzzy_number | 6 | 6 | 1.0 | 1.0 | 0 | 0 | 0 |
| invoiced_not_received | 6 | 6 | 1.0 | 1.0 | 0 | 0 | 0 |
| just_under_threshold | 0 | 0 | - | - | 3 | 2 | 3 |
| no_po | 6 | 6 | 1.0 | 1.0 | 0 | 0 | 0 |
| off_day_posting | 6 | 6 | 1.0 | 1.0 | 0 | 0 | 0 |
| price_variance | 9 | 9 | 1.0 | 1.0 | 0 | 3 | 0 |
| qty_variance | 6 | 6 | 1.0 | 1.0 | 0 | 34 | 0 |
| received_not_invoiced | 6 | 6 | 1.0 | 1.0 | 0 | 0 | 0 |
| round_amount | 6 | 6 | 1.0 | 1.0 | 0 | 0 | 0 |
| threshold_split | 6 | 6 | 0.667 | 1.0 | 3 | 5 | 5 |
| vendor_bank_change | 3 | 3 | 1.0 | 1.0 | 0 | 0 | 0 |
| vendor_duplicate | 6 | 6 | 1.0 | 1.0 | 0 | 0 | 0 |
| vendor_mismatch | 0 | 0 | - | - | 0 | 5 | 0 |
| vendor_missing_tax_id | 3 | 3 | 1.0 | 1.0 | 0 | 0 | 0 |
| vendor_po_box | 3 | 3 | 1.0 | 1.0 | 0 | 0 | 0 |
| vendor_same_day_paid | 3 | 3 | 1.0 | 1.0 | 0 | 0 | 0 |

| seed | invoices | exceptions | clean invoices | clean exceptions | Benford MAD (noise-only MAD) | clean MAD |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 157 | 50 | 140 | 4 | 0.00613 (0.00633) | 0.00631 |
| 2 | 160 | 46 | 143 | 1 | 0.00578 (0.00627) | 0.00627 |
| 3 | 154 | 49 | 137 | 3 | 0.00673 (0.00644) | 0.00703 |

How to read it:

- `threshold_split` is the noisiest check: ordinary invoices from a busy vendor can land in
  the same few days and add up past the limit. Expect to clear some of these by hand, or
  raise `split_floor_pct`. On a larger synthetic run (`--pos 3000`, about 3,500 invoices from
  12 vendors, so each vendor bills almost twice a day) it raised 192 split exceptions: tune
  `split_window_days` and `split_floor_pct` to your volume before trusting it.
- `just_under_threshold` was not planted; every hit is an ordinary invoice that happens to
  fall within 5% under the limit.
- Benford is not scored per record. With about 150 invoice totals the MAD (around 0.006) is
  above the 0.0022 nonconformity bound but equal to what sampling noise alone produces, so
  the test cannot tell anything at this size and no exception is raised. The same
  `--pos 3000` run (3,508 totals) reads MAD 0.00135, acceptable conformity, with a noise-only
  MAD of 0.00134. The unit tests
  show it reading close conformity on a 20,000-amount log-uniform population and
  nonconformity on a uniform one.

## Limits

- Exceptions are leads for a person to review. None of them proves an error or fraud.
- Everything is rule-based with fixed weights chosen by hand; nothing is learned from data,
  and the duplicate and vendor scores are not calibrated probabilities.
- Matching is per PO line with FIFO aging for received-not-invoiced. It does not allocate
  one invoice line across several PO lines, handle credit memos against specific
  invoices, blanket POs with releases, or currency conversion (one currency assumed).
- Unit conversion needs a rule in the config for anything other than same-unit and DZ to EA.
- Tax is checked only against one flat rate, on the goods and services subtotal, excluding freight.
- Holiday checks know the US federal holidays (Saturday holidays observed the Friday before,
  Sunday holidays the Monday after) plus any dates you add; no state, bank or other-country
  calendars.
- Benford's law suits large populations spanning several orders of magnitude. Small
  samples, narrow price lists, fixed fees and thresholds all break it.
- Vendor name similarity is character-based (`difflib`); it misses abbreviations like
  "Intl" for "International" and can pair unrelated short names.
- The flagged amount on the overview can count the same money more than once when one
  invoice trips several checks.
- Input must fit in memory. A synthetic run of about 7,800 invoice lines takes a few
  seconds; nothing larger has been tried.

## Development

```sh
python -m pip install -e ".[dev]"
python -m ruff check .
python -m pytest -q
```

Tests write only to pytest's `tmp_path`. CI runs ruff and pytest on Ubuntu and Windows
with Python 3.11 and 3.14 (`.github/workflows/ci.yml`).

Layout: `src/ap_match/` holds `loader.py` (CSV/xlsx and column mapping), `config.py`,
`match.py`, `duplicates.py`, `vendors.py`, `analytics.py` (Benford, holidays, splits),
`pipeline.py`, `report.py` with `templates/report.html`, `generate.py` (synthetic data)
and `evaluate.py`.

## Related projects

- [je-testing](https://github.com/chasebuilds/je-testing): journal entry testing for audit, Benford and rule-based risk scoring
- [sales-tax](https://github.com/chasebuilds/sales-tax): sales tax calculator and economic nexus tracker (fictional rate tables)
- [cash-forecast](https://github.com/chasebuilds/cash-forecast): 13-week direct cash flow forecast

## License

MIT. See [LICENSE](LICENSE).
