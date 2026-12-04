"""Table-driven rule tests. One case per acceptance criterion."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from ec2rightsize.models import HOURS_PER_MONTH, Thresholds
from ec2rightsize.rules import evaluate_one, explain

from .helpers import PRICES, sample

DRAINING = (288.0, 241.5, 198.0, 142.0, 96.5, 44.0, 12.5, 3.0)
STEADY = (498.0, 512.0, 505.0, 509.0, 501.0, 507.0, 503.0, 506.0)

CASES = [
    pytest.param(
        dict(instance_type="m6i.2xlarge", cpu_avg=3.1, cpu_p95=4.0, mem_used_percent_p95=31.0),
        "OVERSIZED_CPU", "m6i.xlarge",
        id="idle-ish m6i shrinks one size",
    ),
    pytest.param(
        dict(instance_type="t3.micro", cpu_avg=15.2, cpu_p95=24.1, credit_balance=DRAINING),
        "UNDERSIZED", "t3.small",
        id="t3.micro out of credits goes up, never down",
    ),
    pytest.param(
        dict(instance_type="t3.large", cpu_avg=42.6, cpu_p95=55.3, credit_balance=STEADY),
        "BURSTABLE_MISMATCH", "m6i.large",
        id="steady t3.large leaves the burstable family",
    ),
    pytest.param(
        dict(instance_type="m5.xlarge", cpu_avg=22.8, cpu_p95=35.4),
        "GENERATION_BEHIND", "m6i.xlarge",
        id="m5 swaps to the cheaper same-size m6i",
    ),
    pytest.param(
        dict(instance_type="m6i.4xlarge", launch_time=datetime(2026, 12, 1, tzinfo=UTC),
             cpu_p95=88.0, datapoints=864),
        "INSUFFICIENT_DATA", None,
        id="three-day-old instance is not evidence",
    ),
    pytest.param(
        dict(instance_type="r6i.2xlarge", cpu_avg=4.4, cpu_p95=6.2, mem_used_percent_p95=None),
        "MEMORY_BLIND", "r6i.xlarge",
        id="no memory metric blocks the shrink",
    ),
    pytest.param(
        dict(instance_type="c6i.large", cpu_avg=2.0, cpu_p95=3.5, datapoints=2016),
        "INSUFFICIENT_DATA", None,
        id="sparse metric series is not evidence",
    ),
    pytest.param(
        dict(instance_type="t3.small", cpu_avg=0.3, cpu_p95=0.6, cpu_max=3.1,
             net_in_avg=8200.0, net_out_avg=4100.0, mem_used_percent_p95=22.0),
        "IDLE_CANDIDATE", None,
        id="idle bastion gets stopped, not shrunk",
    ),
    pytest.param(
        dict(instance_type="c6i.2xlarge", cpu_avg=47.0, cpu_p95=62.5, mem_used_percent_p95=44.0),
        None, None,
        id="well-sized instance produces nothing",
    ),
]


@pytest.mark.parametrize("overrides,kind,proposed", CASES)
def test_rule_verdicts(overrides, kind, proposed, table, prices, thresholds, now):
    rec = evaluate_one(sample(**overrides), table, prices, thresholds, now)
    if kind is None:
        assert rec is None
        return
    assert rec is not None, "expected a verdict"
    assert rec.kind == kind
    assert rec.proposed_type == proposed


def test_oversized_has_positive_monthly_delta(table, prices, thresholds, now):
    rec = evaluate_one(sample(cpu_avg=3.1, cpu_p95=4.0), table, prices, thresholds, now)
    expected = (PRICES["m6i.2xlarge"] - PRICES["m6i.xlarge"]) * HOURS_PER_MONTH
    assert rec.monthly_delta == pytest.approx(expected)
    assert rec.monthly_delta > 0


def test_lowering_cpu_low_under_the_observed_p95_removes_the_recommendation(table, prices, now):
    quiet = sample(cpu_avg=3.1, cpu_p95=4.0)
    strict = Thresholds(window_days=30, cpu_low=3.0)
    rec = evaluate_one(quiet, table, prices, strict, now)
    assert rec is None or rec.kind != "OVERSIZED_CPU"


def test_credit_evidence_lists_the_series(table, prices, thresholds, now):
    rec = evaluate_one(
        sample(instance_type="t3.micro", cpu_avg=15.2, cpu_p95=24.1, credit_balance=DRAINING),
        table, prices, thresholds, now,
    )
    joined = " ".join(rec.evidence)
    assert "CPUCreditBalance" in joined
    assert "288.0" in joined and "3.0" in joined


def test_memory_blind_is_not_actionable_and_earns_nothing(table, prices, thresholds, now):
    rec = evaluate_one(
        sample(instance_type="r6i.2xlarge", cpu_avg=4.4, cpu_p95=6.2, mem_used_percent_p95=None),
        table, prices, thresholds, now,
    )
    assert rec.reason == "no memory metric"
    assert rec.actionable is False
    assert rec.savings == 0.0


def test_memory_headroom_blocks_a_shrink_that_cpu_alone_would_allow(table, prices, thresholds, now):
    rec = evaluate_one(
        sample(instance_type="r6i.xlarge", cpu_avg=5.1, cpu_p95=7.0, mem_used_percent_p95=65.0),
        table, prices, thresholds, now,
    )
    assert rec.kind == "MEMORY_BLIND"
    assert rec.reason == "memory headroom insufficient"
    assert any("over the 70% ceiling" in item for item in rec.evidence)


def test_lower_memory_usage_lets_the_same_shrink_through(table, prices, thresholds, now):
    rec = evaluate_one(
        sample(instance_type="r6i.xlarge", cpu_avg=5.1, cpu_p95=7.0, mem_used_percent_p95=25.0),
        table, prices, thresholds, now,
    )
    assert rec.kind == "OVERSIZED_CPU"
    assert rec.proposed_type == "r6i.large"


def test_insufficient_data_names_the_coverage_it_found(table, prices, thresholds, now):
    rec = evaluate_one(sample(cpu_avg=2.0, cpu_p95=3.0, datapoints=2016), table, prices, thresholds, now)
    assert rec.kind == "INSUFFICIENT_DATA"
    assert "23%" in rec.reason
    assert "2016 of 8640" in " ".join(rec.evidence)


def test_idle_savings_is_the_whole_bill(table, prices, thresholds, now):
    rec = evaluate_one(
        sample(instance_type="t3.small", cpu_avg=0.3, cpu_p95=0.6,
               net_in_avg=8200.0, net_out_avg=4100.0, mem_used_percent_p95=22.0),
        table, prices, thresholds, now,
    )
    assert rec.action == "stop"
    assert rec.monthly_delta == pytest.approx(PRICES["t3.small"] * HOURS_PER_MONTH)


def test_generation_swap_is_silent_without_both_prices(table, thresholds, now):
    from ec2rightsize.pricing import MappingPriceBook

    partial = MappingPriceBook({"m5.xlarge": 0.214})
    rec = evaluate_one(sample(instance_type="m5.xlarge", cpu_p95=35.4, cpu_avg=22.8),
                       table, partial, thresholds, now)
    assert rec is None


def test_generation_swap_is_silent_when_the_successor_costs_more(table, thresholds, now):
    from ec2rightsize.pricing import MappingPriceBook

    pricier = MappingPriceBook({"m5.xlarge": 0.19, "m6i.xlarge": 0.21})
    rec = evaluate_one(sample(instance_type="m5.xlarge", cpu_p95=35.4, cpu_avg=22.8),
                       table, pricier, thresholds, now)
    assert rec is None


def test_unpriced_recommendation_survives_without_the_money(table, thresholds, now):
    from ec2rightsize.pricing import EmptyPriceBook

    rec = evaluate_one(sample(cpu_avg=3.1, cpu_p95=4.0), table, EmptyPriceBook(), thresholds, now)
    assert rec.kind == "OVERSIZED_CPU"
    assert rec.monthly_delta is None
    assert rec.actionable is True


def test_ignoring_a_rule_falls_through_to_the_next_one(table, prices, thresholds, now):
    quiet = sample(instance_type="m5.xlarge", cpu_avg=3.0, cpu_p95=4.0, mem_used_percent_p95=20.0)
    first = evaluate_one(quiet, table, prices, thresholds, now)
    assert first.kind == "OVERSIZED_CPU"
    second = evaluate_one(quiet, table, prices, thresholds, now, skip=frozenset({"OVERSIZED_CPU"}))
    assert second.kind == "GENERATION_BEHIND"


def test_explain_prints_every_rule_and_the_arithmetic(table, prices, thresholds, now):
    lines = explain(sample(cpu_avg=3.1, cpu_p95=4.0), table, prices, thresholds, now)
    text = "\n".join(lines)
    for name in ("INSUFFICIENT_DATA", "UNDERSIZED", "IDLE_CANDIDATE", "OVERSIZED_CPU"):
        assert name in text
    assert "8640 datapoints" in text or "8640/8640" in text
    assert "$0.3808/h" in text
