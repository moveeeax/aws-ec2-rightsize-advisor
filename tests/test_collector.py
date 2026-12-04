"""The parts of the live collector that are pure: query building and batching."""

from __future__ import annotations

import json
import re

from ec2rightsize.collector import (
    MAX_QUERIES_PER_CALL,
    Filters,
    FixtureCollector,
    batched,
    metric_queries,
    quantile,
)
from ec2rightsize.pricing import extract_on_demand_price

ID_PATTERN = re.compile(r"^[a-z][a-zA-Z0-9_]*$")


def test_every_query_id_is_acceptable_to_getmetricdata():
    queries = metric_queries(["i-0abc", "i-0def"])
    assert all(ID_PATTERN.match(q["Id"]) for q in queries)
    assert len({q["Id"] for q in queries}) == len(queries)


def test_each_instance_asks_for_cpu_credits_and_memory():
    queries = metric_queries(["i-0abc"])
    metrics = {q["MetricStat"]["Metric"]["MetricName"] for q in queries}
    assert {"CPUUtilization", "CPUCreditBalance", "mem_used_percent"} <= metrics
    memory = [q for q in queries if q["MetricStat"]["Metric"]["MetricName"] == "mem_used_percent"]
    assert memory[0]["MetricStat"]["Metric"]["Namespace"] == "CWAgent"


def test_labels_carry_the_instance_and_field_for_demultiplexing():
    queries = metric_queries(["i-0abc"])
    assert all(q["Label"].startswith("i-0abc|") for q in queries)


def test_batching_respects_the_api_limit():
    # 300 instances is where per-instance GetMetricStatistics starts throttling.
    queries = metric_queries([f"i-{n:08d}" for n in range(300)])
    chunks = batched(queries)
    assert sum(len(c) for c in chunks) == len(queries)
    assert all(len(c) <= MAX_QUERIES_PER_CALL for c in chunks)
    assert len(chunks) == 6


def test_quantile_picks_the_tail_not_the_mean():
    # Ten percent of the window was busy. The mean hides that; a nearest-rank
    # p95 over the per-period series does not.
    series = [1.0] * 90 + [90.0] * 10
    assert quantile(series, 0.95) == 90.0
    assert sum(series) / len(series) < 10.0
    assert quantile([], 0.95) is None


def test_fixture_filters_out_stopped_instances():
    payload = {
        "now": "2026-12-04T12:00:00Z",
        "window_days": 30,
        "instances": [
            {"instance_id": "i-1", "instance_type": "m6i.large",
             "launch_time": "2026-01-01T00:00:00Z", "state": "running"},
            {"instance_id": "i-2", "instance_type": "m6i.large",
             "launch_time": "2026-01-01T00:00:00Z", "state": "stopped"},
        ],
    }
    samples = FixtureCollector(payload).collect()
    assert [s.instance_id for s in samples] == ["i-1"]


def test_fixture_asg_filter():
    payload = {
        "window_days": 30,
        "instances": [
            {"instance_id": "i-1", "instance_type": "m6i.large",
             "launch_time": "2026-01-01T00:00:00Z", "asg": "web"},
            {"instance_id": "i-2", "instance_type": "m6i.large",
             "launch_time": "2026-01-01T00:00:00Z", "asg": "batch"},
        ],
    }
    samples = FixtureCollector(payload, filters=Filters(asg="web")).collect()
    assert [s.instance_id for s in samples] == ["i-1"]


def test_pinned_clock_is_used_when_present():
    payload = {"now": "2026-12-04T12:00:00Z", "instances": []}
    assert FixtureCollector(payload).clock().isoformat() == "2026-12-04T12:00:00+00:00"


def test_pricing_document_parsing():
    blob = json.dumps({
        "terms": {"OnDemand": {"term1": {"priceDimensions": {"dim1": {
            "unit": "Hrs", "pricePerUnit": {"USD": "0.3808000000"}}}}}}
    })
    assert extract_on_demand_price(blob) == 0.3808


def test_pricing_document_without_an_hourly_dimension_is_none():
    blob = json.dumps({"terms": {"OnDemand": {"t": {"priceDimensions": {"d": {
        "unit": "Quantity", "pricePerUnit": {"USD": "1.0"}}}}}}})
    assert extract_on_demand_price(blob) is None
    assert extract_on_demand_price("not json") is None
