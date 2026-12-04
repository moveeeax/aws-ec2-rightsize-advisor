"""The rule engine: pure functions over one InstanceSample.

Every rule takes a frozen sample plus the type table, a price book and the
thresholds, and returns at most one Recommendation. No AWS client is reachable
from this module, which is why the whole engine is table-testable.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from .instancetypes import TypeTable
from .models import HOURS_PER_MONTH, InstanceSample, Recommendation, Thresholds
from .pricing import PriceBook

Rule = Callable[[InstanceSample, TypeTable, PriceBook, Thresholds, datetime],
                Recommendation | None]


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1f}%"


def _monthly_delta(
    sample: InstanceSample, proposed: str | None, prices: PriceBook
) -> float | None:
    """Current minus proposed, times 730. None when either side has no price."""
    current = prices.hourly(sample.region, sample.instance_type)
    if current is None:
        return None
    if proposed is None:  # stopping the instance returns the whole bill
        return current * HOURS_PER_MONTH
    new = prices.hourly(sample.region, proposed)
    if new is None:
        return None
    return (current - new) * HOURS_PER_MONTH


def _credit_exhaustion(
    sample: InstanceSample, thresholds: Thresholds
) -> tuple[float, float] | None:
    """Peak and tail of a credit balance that is draining, else None.

    A t-family instance out of credits is throttled to its baseline, which
    looks like healthy CPU in a graph and like a slow application to everyone
    else. The signal is the balance trending down to nothing, not its value at
    any single moment.
    """
    series = sample.credit_balance
    if not series or len(series) < 2:
        return None
    peak = max(series)
    tail = series[-1]
    if peak <= 0 or series[0] <= tail:
        return None
    if tail > thresholds.credit_floor_ratio * peak:
        return None
    return peak, tail


def _credit_evidence(sample: InstanceSample) -> str:
    series = sample.credit_balance or ()
    head = ", ".join(f"{v:.1f}" for v in series[:3])
    tail = ", ".join(f"{v:.1f}" for v in series[-3:])
    if len(series) <= 6:
        return "CPUCreditBalance [" + ", ".join(f"{v:.1f}" for v in series) + "]"
    return f"CPUCreditBalance [{head} ... {tail}] ({len(series)} points)"


def rule_insufficient_data(sample, table, prices, thresholds, now):
    age = sample.age_days(now)
    if age < sample.window_days:
        return Recommendation(
            instance_id=sample.instance_id, region=sample.region,
            kind="INSUFFICIENT_DATA", action="none",
            current_type=sample.instance_type, proposed_type=None,
            reason=f"instance is {age:.1f} days old, shorter than the {sample.window_days}-day window",
            evidence=(f"launched {sample.launch_time.date().isoformat()}",
                      f"coverage {sample.coverage:.0%} of {sample.expected_datapoints} expected datapoints"),
            actionable=False, name=sample.name,
        )
    if sample.coverage < thresholds.min_coverage:
        return Recommendation(
            instance_id=sample.instance_id, region=sample.region,
            kind="INSUFFICIENT_DATA", action="none",
            current_type=sample.instance_type, proposed_type=None,
            reason=f"metric coverage {sample.coverage:.0%} is below the "
                   f"{thresholds.min_coverage:.0%} minimum",
            evidence=(f"{sample.datapoints} of {sample.expected_datapoints} expected datapoints",),
            actionable=False, name=sample.name,
        )
    return None


def rule_undersized(sample, table, prices, thresholds, now):
    bigger = table.next_size_up(sample.instance_type)
    credits = _credit_exhaustion(sample, thresholds)
    baseline = table.baseline_cpu(sample.instance_type)

    over_cpu = sample.cpu_p95 is not None and sample.cpu_p95 > thresholds.cpu_high
    starved = credits is not None and (
        baseline is None or (sample.cpu_avg is not None and sample.cpu_avg >= baseline)
    )
    if not (over_cpu or starved):
        return None

    evidence = [f"p95 CPU {_pct(sample.cpu_p95)} over a {sample.window_days}-day window"]
    if starved:
        peak, tail = credits
        evidence.append(_credit_evidence(sample))
        evidence.append(f"credit balance fell from {peak:.1f} to {tail:.1f}")
        if baseline is not None:
            evidence.append(f"average CPU {_pct(sample.cpu_avg)} at or above the {baseline:.0f}% baseline")
    reason = (
        "sustained credit exhaustion while running at or above baseline"
        if starved and not over_cpu
        else f"p95 CPU above the {thresholds.cpu_high:.0f}% ceiling"
    )
    if bigger is None:
        return Recommendation(
            instance_id=sample.instance_id, region=sample.region,
            kind="UNDERSIZED", action="none",
            current_type=sample.instance_type, proposed_type=None,
            reason=reason + " (no larger size in this family)",
            evidence=tuple(evidence), actionable=False, name=sample.name,
        )
    return Recommendation(
        instance_id=sample.instance_id, region=sample.region,
        kind="UNDERSIZED", action="resize",
        current_type=sample.instance_type, proposed_type=bigger,
        reason=reason, evidence=tuple(evidence),
        monthly_delta=_monthly_delta(sample, bigger, prices),
        name=sample.name,
    )


def rule_burstable_mismatch(sample, table, prices, thresholds, now):
    baseline = table.baseline_cpu(sample.instance_type)
    if baseline is None or sample.cpu_avg is None:
        return None
    if sample.cpu_avg < baseline:
        return None
    target = table.fixed_equivalent(sample.instance_type)
    evidence = (
        f"average CPU {_pct(sample.cpu_avg)} against a {baseline:.0f}% baseline",
        f"p95 CPU {_pct(sample.cpu_p95)}",
        _credit_evidence(sample) if sample.credit_balance else "no CPUCreditBalance datapoints",
    )
    reason = ("burstable instance running steadily above its baseline, so it is paying for "
              "credits it never banks")
    if target is None:
        return Recommendation(
            instance_id=sample.instance_id, region=sample.region,
            kind="BURSTABLE_MISMATCH", action="none",
            current_type=sample.instance_type, proposed_type=None,
            reason=reason + " (no fixed-performance equivalent known)",
            evidence=evidence, actionable=False, name=sample.name,
        )
    return Recommendation(
        instance_id=sample.instance_id, region=sample.region,
        kind="BURSTABLE_MISMATCH", action="resize",
        current_type=sample.instance_type, proposed_type=target,
        reason=reason, evidence=evidence,
        monthly_delta=_monthly_delta(sample, target, prices),
        name=sample.name,
    )


def rule_idle(sample, table, prices, thresholds, now):
    if sample.cpu_p95 is None or sample.cpu_p95 >= thresholds.idle_cpu:
        return None
    network = sample.network_avg
    if network is None or network >= thresholds.net_floor_bytes:
        return None
    return Recommendation(
        instance_id=sample.instance_id, region=sample.region,
        kind="IDLE_CANDIDATE", action="stop",
        current_type=sample.instance_type, proposed_type=None,
        reason="no measurable work in the window: stop it rather than shrink it",
        evidence=(
            f"p95 CPU {_pct(sample.cpu_p95)} below the {thresholds.idle_cpu:.0f}% idle floor",
            f"network {network:,.0f} bytes/period below the {thresholds.net_floor_bytes:,.0f} floor",
            f"max CPU {_pct(sample.cpu_max)}",
        ),
        monthly_delta=_monthly_delta(sample, None, prices),
        name=sample.name,
    )


def rule_oversized_cpu(sample, table, prices, thresholds, now):
    if sample.cpu_p95 is None or sample.cpu_p95 >= thresholds.cpu_low:
        return None
    smaller = table.next_size_down(sample.instance_type)
    if smaller is None:
        return None

    current = table.get(sample.instance_type)
    proposed = table.get(smaller)
    evidence = [
        f"p95 CPU {_pct(sample.cpu_p95)} below the {thresholds.cpu_low:.0f}% floor for the whole window",
        f"average CPU {_pct(sample.cpu_avg)}, max {_pct(sample.cpu_max)}",
        f"coverage {sample.coverage:.0%} of {sample.window_days} days",
    ]

    # A shrink halves the memory. Without a memory metric that is a guess, and
    # a guess about memory is how you page out a database at 03:00.
    if sample.mem_used_percent_p95 is None:
        return Recommendation(
            instance_id=sample.instance_id, region=sample.region,
            kind="MEMORY_BLIND", action="none",
            current_type=sample.instance_type, proposed_type=smaller,
            reason="no memory metric",
            evidence=tuple(evidence + [
                f"{smaller} would be justified on CPU alone",
                "install the CloudWatch agent and publish mem_used_percent to unblock this",
            ]),
            actionable=False, name=sample.name,
        )

    if current and proposed and proposed.memory_gib > 0:
        projected = sample.mem_used_percent_p95 * current.memory_gib / proposed.memory_gib
        if projected > thresholds.mem_high:
            return Recommendation(
                instance_id=sample.instance_id, region=sample.region,
                kind="MEMORY_BLIND", action="none",
                current_type=sample.instance_type, proposed_type=smaller,
                reason="memory headroom insufficient",
                evidence=tuple(evidence + [
                    f"p95 memory {_pct(sample.mem_used_percent_p95)} of {current.memory_gib:g} GiB",
                    f"would become {projected:.1f}% of {proposed.memory_gib:g} GiB, over the "
                    f"{thresholds.mem_high:.0f}% ceiling",
                ]),
                actionable=False, name=sample.name,
            )
        evidence.append(f"p95 memory {_pct(sample.mem_used_percent_p95)} leaves room on {smaller}")

    return Recommendation(
        instance_id=sample.instance_id, region=sample.region,
        kind="OVERSIZED_CPU", action="resize",
        current_type=sample.instance_type, proposed_type=smaller,
        reason=f"p95 CPU stayed under {thresholds.cpu_low:.0f}% for {sample.window_days} days",
        evidence=tuple(evidence),
        monthly_delta=_monthly_delta(sample, smaller, prices),
        name=sample.name,
    )


def rule_generation_behind(sample, table, prices, thresholds, now):
    successor = table.successor(sample.instance_type)
    if successor is None:
        return None
    current_price = prices.hourly(sample.region, sample.instance_type)
    new_price = prices.hourly(sample.region, successor)
    # Without both prices there is no argument to make: a newer generation is
    # not automatically cheaper, and guessing is how you get a regression.
    if current_price is None or new_price is None or new_price >= current_price:
        return None
    return Recommendation(
        instance_id=sample.instance_id, region=sample.region,
        kind="GENERATION_BEHIND", action="resize",
        current_type=sample.instance_type, proposed_type=successor,
        reason=f"{successor} is the same size and prices lower per hour",
        evidence=(
            f"{sample.instance_type} ${current_price:.4f}/h vs {successor} ${new_price:.4f}/h",
            f"p95 CPU {_pct(sample.cpu_p95)} needs no capacity change",
        ),
        monthly_delta=(current_price - new_price) * HOURS_PER_MONTH,
        name=sample.name,
    )


#: Order matters. Data quality first, then anything that argues for more
#: capacity, then anything that argues for less, then the free swap.
RULES: tuple[tuple[str, Rule], ...] = (
    ("INSUFFICIENT_DATA", rule_insufficient_data),
    ("UNDERSIZED", rule_undersized),
    ("BURSTABLE_MISMATCH", rule_burstable_mismatch),
    ("IDLE_CANDIDATE", rule_idle),
    ("OVERSIZED_CPU", rule_oversized_cpu),
    ("GENERATION_BEHIND", rule_generation_behind),
)


def evaluate_one(
    sample: InstanceSample,
    table: TypeTable,
    prices: PriceBook,
    thresholds: Thresholds,
    now: datetime,
    skip: frozenset[str] = frozenset(),
) -> Recommendation | None:
    for name, rule in RULES:
        if name in skip:
            continue
        found = rule(sample, table, prices, thresholds, now)
        if found is not None:
            return found
    return None


def evaluate(
    samples: list[InstanceSample],
    table: TypeTable,
    prices: PriceBook,
    thresholds: Thresholds,
    now: datetime,
    skip: frozenset[str] = frozenset(),
) -> list[Recommendation]:
    out = []
    for sample in samples:
        found = evaluate_one(sample, table, prices, thresholds, now, skip)
        if found is not None:
            out.append(found)
    return out


def explain(
    sample: InstanceSample,
    table: TypeTable,
    prices: PriceBook,
    thresholds: Thresholds,
    now: datetime,
) -> list[str]:
    """Every number a rule looked at, so a recommendation can be argued with."""
    info = table.get(sample.instance_type)
    header = f"{sample.instance_id}  {sample.instance_type}  {sample.region}"
    if sample.name:
        header += f"  ({sample.name})"

    if info is None:
        shape = "unknown type, not in the bundled table"
    else:
        shape = f"{info.vcpu} vCPU / {info.memory_gib:g} GiB"
        if info.burstable and info.baseline_cpu is not None:
            shape += f", burstable, {info.baseline_cpu:.0f}% baseline"

    memory = f"{_pct(sample.mem_used_percent_p95)} p95"
    if sample.mem_used_percent_p95 is None:
        memory += "  (no CWAgent mem_used_percent)"

    credits = (
        _credit_evidence(sample) if sample.credit_balance
        else "not a burstable instance, or no CPUCreditBalance datapoints"
    )

    lines = [
        header,
        f"  launched      {sample.launch_time.isoformat()} "
        f"({sample.age_days(now):.1f} days ago)",
        f"  shape         {shape}",
        f"  window        {sample.window_days} days at {sample.period_seconds}s, "
        f"{sample.datapoints}/{sample.expected_datapoints} datapoints ({sample.coverage:.0%})",
        f"  cpu           avg {_pct(sample.cpu_avg)}  p95 {_pct(sample.cpu_p95)}  "
        f"max {_pct(sample.cpu_max)}",
        f"  network       in {sample.net_in_avg or 0:,.0f}  "
        f"out {sample.net_out_avg or 0:,.0f} bytes/period",
        f"  ebs ops       read {sample.ebs_read_ops_avg or 0:,.1f}  "
        f"write {sample.ebs_write_ops_avg or 0:,.1f}",
        f"  memory        {memory}",
        f"  credits       {credits}",
        f"  thresholds    cpu_low {thresholds.cpu_low:.0f}%  "
        f"cpu_high {thresholds.cpu_high:.0f}%  idle {thresholds.idle_cpu:.0f}%  "
        f"min_coverage {thresholds.min_coverage:.0%}",
    ]
    price = prices.hourly(sample.region, sample.instance_type)
    lines.append(
        f"  price         ${price:.4f}/h = ${price * HOURS_PER_MONTH:,.2f}/mo"
        if price is not None else "  price         unknown (no price for this type)"
    )
    lines.append("")
    for name, rule in RULES:
        found = rule(sample, table, prices, thresholds, now)
        if found is None:
            lines.append(f"  [ ] {name}")
            continue
        target = found.proposed_type or "stop"
        lines.append(f"  [x] {name} -> {target}: {found.reason}")
        for item in found.evidence:
            lines.append(f"        - {item}")
        lines.append("      (first match wins; rules below are shown for completeness)")
    return lines
