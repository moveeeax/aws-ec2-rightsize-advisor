"""Command line entry point.

Exit codes are the contract: 0 nothing to do, 1 there are recommendations
(so a scheduled job can gate on it), 2 the tool could not look.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime

from . import __version__
from .collector import AwsCollector, Collector, CollectorError, Filters, FixtureCollector
from .instancetypes import load_table
from .models import MIN_WINDOW_DAYS, Thresholds
from .report import SORT_KEYS, render_csv, render_json, render_table, sort_recommendations
from .rules import RULES, evaluate, explain

EXIT_CLEAN = 0
EXIT_FINDINGS = 1
EXIT_ERROR = 2

DEFAULT_REGIONS = (
    "us-east-1", "us-east-2", "us-west-1", "us-west-2", "eu-west-1", "eu-west-2",
    "eu-central-1", "eu-north-1", "ap-south-1", "ap-southeast-1", "ap-southeast-2",
    "ap-northeast-1", "sa-east-1",
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="aws-ec2-rightsize-advisor",
        description="Read CloudWatch metrics for running EC2 instances and say which ones "
                    "are the wrong size, what to move them to, and what it saves per month.",
    )
    scope = parser.add_argument_group("scope")
    scope.add_argument("--region", action="append", default=[],
                       help="region to inspect; repeatable")
    scope.add_argument("--all-regions", action="store_true",
                       help="inspect every commercial region instead of --region")
    scope.add_argument("--instance-id", action="append", default=[], metavar="ID",
                       help="limit to these instance ids; repeatable")
    scope.add_argument("--tag", action="append", default=[], metavar="KEY=VALUE",
                       help="limit to instances carrying this tag; repeatable")
    scope.add_argument("--asg", metavar="NAME", help="limit to one Auto Scaling group")
    scope.add_argument("--days", type=int, default=14, metavar="N",
                       help=f"metric window in days (default 14, minimum {MIN_WINDOW_DAYS})")
    scope.add_argument("--dry-run-from", metavar="FILE",
                       help="replay a captured account from JSON; no AWS calls, no credentials")

    tuning = parser.add_argument_group("thresholds")
    tuning.add_argument("--cpu-low", type=float, default=10.0,
                        help="p95 CPU below this is oversized (default 10)")
    tuning.add_argument("--cpu-high", type=float, default=80.0,
                        help="p95 CPU above this is undersized (default 80)")
    tuning.add_argument("--idle-cpu", type=float, default=2.0,
                        help="p95 CPU below this with no network is idle (default 2)")
    tuning.add_argument("--net-floor-bytes", type=float, default=1_000_000.0,
                        help="network bytes per period under which an instance counts as idle")
    tuning.add_argument("--mem-high", type=float, default=70.0,
                        help="projected memory percent above which a shrink is blocked (default 70)")
    tuning.add_argument("--min-coverage", type=float, default=0.8,
                        help="minimum fraction of the window that must have datapoints (default 0.8)")

    output = parser.add_argument_group("output")
    output.add_argument("--format", choices=("table", "json", "csv"), default="table")
    output.add_argument("--sort", choices=SORT_KEYS, default="savings")
    output.add_argument("--min-savings", type=float, default=0.0, metavar="USD",
                        help="hide recommendations saving less than this per month")
    output.add_argument("--evidence", action="store_true",
                        help="print the evidence lines under each table row")
    output.add_argument("--explain", metavar="INSTANCE_ID",
                        help="print every metric and every rule's arithmetic for one instance")
    output.add_argument("--ignore-rule", action="append", default=[], metavar="KIND",
                        choices=[name for name, _ in RULES],
                        help="skip a rule entirely; repeatable")
    output.add_argument("--price", action="append", default=[], metavar="TYPE=USD_PER_HOUR",
                        help="override or supply an hourly price; repeatable")
    output.add_argument("--types-file", metavar="FILE",
                        help="use an instance-type table other than the bundled one")
    output.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def _parse_pairs(values: list[str], flag: str) -> list[tuple[str, str]]:
    pairs = []
    for item in values:
        key, sep, value = item.partition("=")
        if not sep or not key:
            raise ValueError(f"{flag} expects KEY=VALUE, got {item!r}")
        pairs.append((key, value))
    return pairs


def _regions(args) -> list[str]:
    if args.all_regions:
        return list(DEFAULT_REGIONS)
    if args.region:
        seen, out = set(), []
        for region in args.region:
            if region not in seen:
                seen.add(region)
                out.append(region)
        return out
    return []


def _collectors(args, filters: Filters) -> list[Collector]:
    if args.dry_run_from:
        return [FixtureCollector.from_file(args.dry_run_from, filters=filters,
                                           window_days=args.days)]
    regions = _regions(args)
    if not regions:
        raise CollectorError("give --region, --all-regions, or --dry-run-from")
    overrides = {k: float(v) for k, v in _parse_pairs(args.price, "--price")}
    return [AwsCollector(region=region, window_days=args.days, filters=filters,
                         price_overrides=overrides) for region in regions]


def main(argv: list[str] | None = None, stdout=None, stderr=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    out = stdout or sys.stdout
    err = stderr or sys.stderr

    if args.days < MIN_WINDOW_DAYS:
        print(f"error: --days {args.days} is below the {MIN_WINDOW_DAYS}-day minimum; "
              "a shorter window is not evidence", file=err)
        return EXIT_ERROR

    try:
        tags = _parse_pairs(args.tag, "--tag")
        price_overrides = {k: float(v) for k, v in _parse_pairs(args.price, "--price")}
    except ValueError as exc:
        print(f"error: {exc}", file=err)
        return EXIT_ERROR

    filters = Filters(instance_ids=tuple(args.instance_id), tags=tuple(tags), asg=args.asg)
    thresholds = Thresholds(
        cpu_low=args.cpu_low, cpu_high=args.cpu_high, idle_cpu=args.idle_cpu,
        net_floor_bytes=args.net_floor_bytes, mem_high=args.mem_high,
        min_coverage=args.min_coverage, window_days=args.days,
    )

    try:
        table = load_table(args.types_file)
        collectors = _collectors(args, filters)
        samples, books, clock = [], [], None
        for collector in collectors:
            samples.extend(collector.collect())
            books.append(collector.price_book())
            clock = clock or collector.clock()
    except CollectorError as exc:
        print(f"error: {exc}", file=err)
        return EXIT_ERROR
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=err)
        return EXIT_ERROR

    prices = _LayeredPrices(books, price_overrides)
    now = clock or datetime.now().astimezone()
    skip = frozenset(args.ignore_rule)

    if args.explain:
        chosen = [s for s in samples if s.instance_id == args.explain]
        if not chosen:
            print(f"error: {args.explain} is not in scope", file=err)
            return EXIT_ERROR
        for line in explain(chosen[0], table, prices, thresholds, now):
            print(line, file=out)
        return EXIT_CLEAN

    recs = evaluate(samples, table, prices, thresholds, now, skip)
    if args.min_savings > 0:
        recs = [r for r in recs
                if not r.actionable or r.monthly_delta is None
                or r.monthly_delta >= args.min_savings]
    recs = sort_recommendations(recs, args.sort)

    if args.format == "json":
        meta = {
            "window_days": args.days,
            "instances_in_scope": len(samples),
            "regions": _regions(args) or ["fixture"],
            "thresholds": {
                "cpu_low": thresholds.cpu_low, "cpu_high": thresholds.cpu_high,
                "idle_cpu": thresholds.idle_cpu, "mem_high": thresholds.mem_high,
                "min_coverage": thresholds.min_coverage,
            },
            "version": __version__,
        }
        out.write(render_json(recs, meta))
    elif args.format == "csv":
        out.write(render_csv(recs))
    else:
        out.write(render_table(recs, show_evidence=args.evidence))

    return EXIT_FINDINGS if any(r.actionable for r in recs) else EXIT_CLEAN


class _LayeredPrices:
    """CLI overrides first, then whatever each collector brought."""

    def __init__(self, books, overrides):
        from .pricing import MappingPriceBook

        self._books = [MappingPriceBook(overrides), *books]

    def hourly(self, region: str, instance_type: str) -> float | None:
        for book in self._books:
            price = book.hourly(region, instance_type)
            if price is not None:
                return price
        return None


def run() -> None:
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:  # pragma: no cover
        raise SystemExit(130) from None
