"""Frozen data model shared by the collector, the rule engine and the report."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime

#: A window shorter than this is not evidence, it is a coincidence.
MIN_WINDOW_DAYS = 7

#: AWS bills on-demand instances by the hour; 730 is the month AWS itself uses.
HOURS_PER_MONTH = 730.0


@dataclass(frozen=True)
class Thresholds:
    """Everything a rule is allowed to argue about, in one place."""

    cpu_low: float = 10.0
    cpu_high: float = 80.0
    idle_cpu: float = 2.0
    net_floor_bytes: float = 1_000_000.0
    mem_high: float = 70.0
    min_coverage: float = 0.8
    credit_floor_ratio: float = 0.05
    window_days: int = 14


@dataclass(frozen=True)
class InstanceSample:
    """One running instance plus the metric window observed for it.

    Every field a rule reads lives here, so rules stay pure functions and the
    fixtures and the live collector are interchangeable.
    """

    instance_id: str
    region: str
    instance_type: str
    launch_time: datetime
    state: str = "running"
    tags: Mapping[str, str] = field(default_factory=dict)
    asg: str | None = None

    cpu_avg: float | None = None
    cpu_p95: float | None = None
    cpu_max: float | None = None

    net_in_avg: float | None = None
    net_out_avg: float | None = None
    ebs_read_ops_avg: float | None = None
    ebs_write_ops_avg: float | None = None

    mem_used_percent_p95: float | None = None
    credit_balance: tuple[float, ...] | None = None

    datapoints: int = 0
    window_days: int = 14
    period_seconds: int = 300

    @property
    def name(self) -> str:
        return self.tags.get("Name", "")

    @property
    def expected_datapoints(self) -> int:
        return max(1, int(self.window_days * 86400 // self.period_seconds))

    @property
    def coverage(self) -> float:
        """Fraction of the window that actually reported, clamped to 1.0."""
        return min(1.0, self.datapoints / self.expected_datapoints)

    def age_days(self, now: datetime) -> float:
        launch = self.launch_time
        if launch.tzinfo is None:
            launch = launch.replace(tzinfo=UTC)
        if now.tzinfo is None:
            now = now.replace(tzinfo=UTC)
        return max(0.0, (now - launch).total_seconds() / 86400.0)

    @property
    def network_avg(self) -> float | None:
        parts = [v for v in (self.net_in_avg, self.net_out_avg) if v is not None]
        return sum(parts) if parts else None


@dataclass(frozen=True)
class Recommendation:
    """A rule's verdict on one instance.

    ``actionable`` is the important flag: ``MEMORY_BLIND`` and
    ``INSUFFICIENT_DATA`` are reports about missing evidence, not advice, so
    they never enter the savings total and never set the gating exit code.
    """

    instance_id: str
    region: str
    kind: str
    action: str
    current_type: str
    proposed_type: str | None
    reason: str
    evidence: tuple[str, ...] = ()
    monthly_delta: float | None = None
    actionable: bool = True
    name: str = ""

    @property
    def savings(self) -> float:
        if not self.actionable or self.monthly_delta is None:
            return 0.0
        return max(0.0, self.monthly_delta)

    def as_dict(self) -> dict:
        return {
            "instance_id": self.instance_id,
            "name": self.name,
            "region": self.region,
            "kind": self.kind,
            "action": self.action,
            "current_type": self.current_type,
            "proposed_type": self.proposed_type,
            "reason": self.reason,
            "evidence": list(self.evidence),
            "monthly_delta": (
                None if self.monthly_delta is None else round(self.monthly_delta, 2)
            ),
            "actionable": self.actionable,
        }


def money(value: float | None) -> str:
    """Render a monthly delta. A negative delta is a real answer, not a bug:
    leaving the burstable family costs money and is still sometimes right."""
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return "no price"
    sign = "-" if value < 0 else ""
    return f"{sign}${abs(value):,.2f}"
