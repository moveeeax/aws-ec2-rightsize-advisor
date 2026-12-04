"""Where samples come from: a replayable JSON fixture, or live AWS.

Both implement the same tiny interface, so every other module in the package
is unaware of boto3. The fixture path is not a test double bolted on later --
it is how the tool is meant to be demonstrated and how its output is kept
byte-identical across runs.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from .models import InstanceSample
from .pricing import AwsPriceBook, MappingPriceBook, PriceBook

#: GetMetricData accepts 500 queries per call. One instance needs several
#: queries, so batch by query rather than by instance or an account with a few
#: hundred instances turns into a throttling incident.
MAX_QUERIES_PER_CALL = 500

CWAGENT_NAMESPACE = "CWAgent"


class CollectorError(RuntimeError):
    """Anything the operator has to fix: credentials, region, a bad fixture."""


class Collector(Protocol):
    def collect(self) -> list[InstanceSample]: ...
    def price_book(self) -> PriceBook: ...
    def clock(self) -> datetime: ...


def _parse_time(value: str) -> datetime:
    text = value.replace("Z", "+00:00")
    parsed = datetime.fromisoformat(text)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


@dataclass
class Filters:
    instance_ids: tuple[str, ...] = ()
    tags: tuple[tuple[str, str], ...] = ()
    asg: str | None = None

    def matches(self, sample: InstanceSample) -> bool:
        if self.instance_ids and sample.instance_id not in self.instance_ids:
            return False
        if self.asg is not None and sample.asg != self.asg:
            return False
        return all(sample.tags.get(key) == value for key, value in self.tags)


class FixtureCollector:
    """Replays an account captured as JSON. No credentials, no network."""

    def __init__(self, payload: dict, filters: Filters | None = None, window_days: int | None = None):
        self._payload = payload
        self._filters = filters or Filters()
        self._window_days = window_days

    @classmethod
    def from_file(cls, path: str | Path, **kwargs) -> FixtureCollector:
        try:
            payload = json.loads(Path(path).read_text())
        except OSError as exc:
            raise CollectorError(f"cannot read fixture {path}: {exc.strerror}") from exc
        except ValueError as exc:
            raise CollectorError(f"fixture {path} is not valid JSON: {exc}") from exc
        if not isinstance(payload, dict) or "instances" not in payload:
            raise CollectorError(f"fixture {path} has no 'instances' list")
        return cls(payload, **kwargs)

    def clock(self) -> datetime:
        """A pinned clock keeps replayed output identical forever."""
        pinned = self._payload.get("now")
        return _parse_time(pinned) if pinned else datetime.now(UTC)

    def price_book(self) -> PriceBook:
        return MappingPriceBook(self._payload.get("prices", {}))

    def collect(self) -> list[InstanceSample]:
        window = self._window_days or int(self._payload.get("window_days", 14))
        period = int(self._payload.get("period_seconds", 300))
        out: list[InstanceSample] = []
        for row in self._payload["instances"]:
            credits = row.get("credit_balance")
            sample = InstanceSample(
                instance_id=row["instance_id"],
                region=row.get("region", self._payload.get("region", "us-east-1")),
                instance_type=row["instance_type"],
                launch_time=_parse_time(row["launch_time"]),
                state=row.get("state", "running"),
                tags=dict(row.get("tags", {})),
                asg=row.get("asg"),
                cpu_avg=row.get("cpu_avg"),
                cpu_p95=row.get("cpu_p95"),
                cpu_max=row.get("cpu_max"),
                net_in_avg=row.get("net_in_avg"),
                net_out_avg=row.get("net_out_avg"),
                ebs_read_ops_avg=row.get("ebs_read_ops_avg"),
                ebs_write_ops_avg=row.get("ebs_write_ops_avg"),
                mem_used_percent_p95=row.get("mem_used_percent_p95"),
                credit_balance=tuple(credits) if credits else None,
                datapoints=int(row.get("datapoints", 0)),
                window_days=window,
                period_seconds=period,
            )
            if sample.state == "running" and self._filters.matches(sample):
                out.append(sample)
        return out


def metric_queries(instance_ids: Iterable[str]) -> list[dict]:
    """Build the GetMetricData queries for a set of instances.

    Kept separate from the client call so the batching arithmetic is testable
    without AWS. Ids are slugged into query ids because GetMetricData only
    accepts ``[a-z][a-zA-Z0-9_]*``.
    """
    specs = [
        ("cpu_avg", "AWS/EC2", "CPUUtilization", "Average"),
        ("cpu_p95", "AWS/EC2", "CPUUtilization", "p95"),
        ("cpu_max", "AWS/EC2", "CPUUtilization", "Maximum"),
        ("net_in_avg", "AWS/EC2", "NetworkIn", "Average"),
        ("net_out_avg", "AWS/EC2", "NetworkOut", "Average"),
        ("ebs_read_ops_avg", "AWS/EC2", "EBSReadOps", "Average"),
        ("ebs_write_ops_avg", "AWS/EC2", "EBSWriteOps", "Average"),
        ("credit_balance", "AWS/EC2", "CPUCreditBalance", "Average"),
        ("mem_used_percent_p95", CWAGENT_NAMESPACE, "mem_used_percent", "p95"),
    ]
    queries = []
    for index, instance_id in enumerate(instance_ids):
        for field, namespace, metric, stat in specs:
            queries.append({
                "Id": f"q{index}_{field}",
                "Label": f"{instance_id}|{field}",
                "MetricStat": {
                    "Metric": {
                        "Namespace": namespace,
                        "MetricName": metric,
                        "Dimensions": [{"Name": "InstanceId", "Value": instance_id}],
                    },
                    "Stat": stat,
                },
                "ReturnData": True,
            })
    return queries


def batched(queries: list[dict], size: int = MAX_QUERIES_PER_CALL) -> list[list[dict]]:
    return [queries[i:i + size] for i in range(0, len(queries), size)]


class AwsCollector:  # pragma: no cover - exercised against a real account
    """Read-only: Describe*, GetMetricData, Pricing. Nothing else."""

    def __init__(self, region: str, window_days: int, filters: Filters | None = None,
                 session=None, period_seconds: int = 300, price_overrides=None):
        self.region = region
        self.window_days = window_days
        self.period_seconds = period_seconds
        self._filters = filters or Filters()
        self._price_overrides = price_overrides
        if session is None:
            try:
                import boto3
            except ImportError as exc:
                raise CollectorError(
                    "boto3 is required for live collection; install it or use --dry-run-from"
                ) from exc
            session = boto3.Session(region_name=region)
        self._session = session

    def clock(self) -> datetime:
        return datetime.now(UTC)

    def price_book(self) -> PriceBook:
        return AwsPriceBook(session=self._session, overrides=self._price_overrides)

    def _describe(self) -> list[dict]:
        ec2 = self._session.client("ec2", region_name=self.region)
        filters = [{"Name": "instance-state-name", "Values": ["running"]}]
        for key, value in self._filters.tags:
            filters.append({"Name": f"tag:{key}", "Values": [value]})
        kwargs = {"Filters": filters}
        if self._filters.instance_ids:
            kwargs["InstanceIds"] = list(self._filters.instance_ids)
        rows = []
        for page in ec2.get_paginator("describe_instances").paginate(**kwargs):
            for reservation in page["Reservations"]:
                rows.extend(reservation["Instances"])
        return rows

    def collect(self) -> list[InstanceSample]:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            instances = self._describe()
            metrics = self._metrics([i["InstanceId"] for i in instances])
        except (BotoCoreError, ClientError) as exc:
            raise CollectorError(str(exc).splitlines()[0]) from exc

        samples = []
        for raw in instances:
            tags = {t["Key"]: t["Value"] for t in raw.get("Tags", [])}
            series = metrics.get(raw["InstanceId"], {})
            credits = series.get("credit_balance") or []
            cpu = series.get("cpu_avg") or []
            sample = InstanceSample(
                instance_id=raw["InstanceId"],
                region=self.region,
                instance_type=raw["InstanceType"],
                launch_time=raw["LaunchTime"],
                state=raw["State"]["Name"],
                tags=tags,
                asg=tags.get("aws:autoscaling:groupName"),
                cpu_avg=_mean(cpu),
                cpu_p95=quantile(series.get("cpu_p95"), 0.95),
                cpu_max=_peak(series.get("cpu_max")),
                net_in_avg=_mean(series.get("net_in_avg")),
                net_out_avg=_mean(series.get("net_out_avg")),
                ebs_read_ops_avg=_mean(series.get("ebs_read_ops_avg")),
                ebs_write_ops_avg=_mean(series.get("ebs_write_ops_avg")),
                mem_used_percent_p95=quantile(series.get("mem_used_percent_p95"), 0.95),
                credit_balance=tuple(credits) if credits else None,
                datapoints=len(cpu),
                window_days=self.window_days,
                period_seconds=self.period_seconds,
            )
            if self._filters.matches(sample):
                samples.append(sample)
        return samples

    def _metrics(self, instance_ids: list[str]) -> dict[str, dict[str, list[float]]]:
        if not instance_ids:
            return {}
        cw = self._session.client("cloudwatch", region_name=self.region)
        end = datetime.now(UTC)
        start = end.timestamp() - self.window_days * 86400
        out: dict[str, dict[str, list[float]]] = {i: {} for i in instance_ids}
        for chunk in batched(metric_queries(instance_ids)):
            for query in chunk:
                query["MetricStat"]["Period"] = self.period_seconds
            token = None
            while True:
                kwargs = {
                    "MetricDataQueries": chunk,
                    "StartTime": datetime.fromtimestamp(start, UTC),
                    "EndTime": end,
                    "ScanBy": "TimestampAscending",
                }
                if token:
                    kwargs["NextToken"] = token
                resp = cw.get_metric_data(**kwargs)
                for result in resp.get("MetricDataResults", []):
                    label = result.get("Label", "")
                    instance_id, _, field = label.partition("|")
                    if instance_id in out and field:
                        out[instance_id].setdefault(field, []).extend(result.get("Values", []))
                token = resp.get("NextToken")
                if not token:
                    break
        return out


def _mean(values) -> float | None:
    return sum(values) / len(values) if values else None


def _peak(values) -> float | None:
    return max(values) if values else None


def quantile(values, q: float) -> float | None:
    """Nearest-rank quantile of a per-period statistic series.

    CloudWatch already gives a p95 per period; summarising that series with its
    own high quantile answers "was it ever busy", where an average over the
    window would quietly bury a daily peak.
    """
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))
    return ordered[index]
