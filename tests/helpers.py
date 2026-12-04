"""Shared sample builder and the synthetic price book used by the rule tests."""

from __future__ import annotations

from datetime import UTC, datetime

from ec2rightsize.models import InstanceSample

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)

#: Representative, not live. Live runs read the Pricing API.
PRICES = {
    "m6i.large": 0.0952, "m6i.xlarge": 0.1904, "m6i.2xlarge": 0.3808, "m6i.4xlarge": 0.7616,
    "m7i.xlarge": 0.1999, "m7i.2xlarge": 0.3998,
    "m5.xlarge": 0.214,
    "t3.micro": 0.0108, "t3.small": 0.0216, "t3.large": 0.0864,
    "r6i.large": 0.1264, "r6i.xlarge": 0.2528, "r6i.2xlarge": 0.5056,
    "c6i.large": 0.085, "c6i.2xlarge": 0.34, "c7i.2xlarge": 0.357,
}


def sample(**overrides) -> InstanceSample:
    """A healthy 30-day sample; every test changes only what it is about."""
    base = {
        "instance_id": "i-0test",
        "region": "eu-central-1",
        "instance_type": "m6i.2xlarge",
        "launch_time": datetime(2026, 4, 1, tzinfo=UTC),
        "cpu_avg": 40.0,
        "cpu_p95": 55.0,
        "cpu_max": 80.0,
        "net_in_avg": 4_000_000.0,
        "net_out_avg": 3_000_000.0,
        "mem_used_percent_p95": 31.0,
        "datapoints": 8640,
        "window_days": 30,
        "period_seconds": 300,
    }
    base.update(overrides)
    return InstanceSample(**base)
