"""Command line: ap-match run | generate | eval."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .config import DEFAULT_CONFIG_NAME, ConfigError, load_config
from .loader import LoadError, load_dataset
from .money import fmt_money
from .pipeline import analyze
from .report import write_all

RANK = {"high": 0, "medium": 1, "low": 2}


def _cmd_run(args: argparse.Namespace) -> int:
    data_dir = Path(args.data)
    if not data_dir.is_dir():
        print(f"error: {args.data} is not a folder", file=sys.stderr)
        return 1
    config_path = Path(args.config) if args.config else data_dir / DEFAULT_CONFIG_NAME
    if args.config and not config_path.is_file():
        print(f"error: config {args.config} not found", file=sys.stderr)
        return 1
    cfg = load_config(config_path if config_path.is_file() else None)
    result = analyze(load_dataset(data_dir, cfg), cfg)
    paths = write_all(result, Path(args.out))
    s = result.summary
    if not args.quiet:
        sev = s["by_severity"]
        print(f"ap-match {__version__}: {s['invoices']} invoices, {s['po_lines']} PO lines, "
              f"{s['vendors']} vendors, as of {result.as_of.isoformat()}")
        print(f"exceptions: {s['findings']} (high {sev.get('high', 0)}, medium "
              f"{sev.get('medium', 0)}, low {sev.get('low', 0)}); flagged amount "
              f"{fmt_money(s['flagged_amount'])}")
        for kind, n in s["by_type"].items():
            print(f"  {kind:<24}{n:>5}")
        print(f"Benford first-two digits: MAD {result.benford.mad:.4f} over {result.benford.n} "
              f"totals ({result.benford.band})")
        for name, path in paths.items():
            print(f"wrote {name}: {Path(args.out) / path.name}")
    if args.fail_on:
        limit = RANK[args.fail_on]
        if any(RANK.get(f.severity, 9) <= limit for f in result.findings):
            return 2
    return 0


def _cmd_generate(args: argparse.Namespace) -> int:
    from .generate import generate

    world = generate(Path(args.out), seed=args.seed, inject=not args.clean, n_pos=args.pos)
    lines = sum(len(i.lines) for i in world.invoices)
    print(f"wrote synthetic data (seed {args.seed}, {'clean' if args.clean else 'with faults'}): "
          f"{len(world.vendors)} vendors, {len(world.pos)} PO lines, {len(world.receipts)} "
          f"receipts, {len(world.invoices)} invoices ({lines} lines), {len(world.payments)} "
          f"payments, {len(world.truth)} planted faults")
    return 0


def _cmd_eval(args: argparse.Namespace) -> int:
    from .evaluate import evaluate, markdown_table

    report = evaluate(args.seeds, n_pos=args.pos)
    print(markdown_table(report))
    if args.json:
        Path(args.json).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ap-match",
        description="Offline accounts-payable controls: three-way match, duplicate invoices, "
                    "vendor master checks, Benford and other analytics.")
    parser.add_argument("--version", action="version", version=f"ap-match {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="check a folder of CSV/xlsx files")
    run.add_argument("data", help="folder with invoices.csv and optional vendors, "
                                  "purchase_orders, receipts, payments files")
    run.add_argument("--config", help=f"TOML config (default: <data>/{DEFAULT_CONFIG_NAME} "
                                      "if present)")
    run.add_argument("--out", default="out", help="output folder (default: out)")
    run.add_argument("--fail-on", choices=list(RANK), help="exit 2 if any exception at or "
                                                           "above this severity")
    run.add_argument("--quiet", action="store_true")
    run.set_defaults(func=_cmd_run)

    gen = sub.add_parser("generate", help="write synthetic data with planted exceptions")
    gen.add_argument("out", help="folder to write")
    gen.add_argument("--seed", type=int, default=1)
    gen.add_argument("--clean", action="store_true", help="no planted exceptions")
    gen.add_argument("--pos", type=int, default=120, help="number of purchase orders")
    gen.set_defaults(func=_cmd_generate)

    ev = sub.add_parser("eval", help="precision/recall on generated data")
    ev.add_argument("--seeds", type=int, nargs="+", default=[1, 2, 3])
    ev.add_argument("--pos", type=int, default=120)
    ev.add_argument("--json", help="also write the full report as JSON")
    ev.set_defaults(func=_cmd_eval)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (LoadError, ConfigError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
