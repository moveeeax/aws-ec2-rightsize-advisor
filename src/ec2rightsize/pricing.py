"""On-demand hourly prices.

No price table is bundled on purpose. A hardcoded price list is wrong the
week after it ships, and a wrong price turns a recommendation into a bad
argument. Prices come from the AWS Pricing API (cached on disk) or from the
fixture being replayed; anything else reports "no price" and keeps the
recommendation without the money column.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Protocol

CACHE_TTL_SECONDS = 7 * 86400

# The Pricing API only answers in two regions; us-east-1 is the usual one.
PRICING_ENDPOINT_REGION = "us-east-1"

# Pricing API wants the long location name, not the region code.
REGION_LOCATIONS = {
    "us-east-1": "US East (N. Virginia)",
    "us-east-2": "US East (Ohio)",
    "us-west-1": "US West (N. California)",
    "us-west-2": "US West (Oregon)",
    "ca-central-1": "Canada (Central)",
    "eu-west-1": "EU (Ireland)",
    "eu-west-2": "EU (London)",
    "eu-west-3": "EU (Paris)",
    "eu-central-1": "EU (Frankfurt)",
    "eu-north-1": "EU (Stockholm)",
    "eu-south-1": "EU (Milan)",
    "ap-south-1": "Asia Pacific (Mumbai)",
    "ap-southeast-1": "Asia Pacific (Singapore)",
    "ap-southeast-2": "Asia Pacific (Sydney)",
    "ap-northeast-1": "Asia Pacific (Tokyo)",
    "ap-northeast-2": "Asia Pacific (Seoul)",
    "sa-east-1": "South America (Sao Paulo)",
}


class PriceBook(Protocol):
    def hourly(self, region: str, instance_type: str) -> float | None:
        """On-demand USD/hour, or None when the price is unknown."""


class MappingPriceBook:
    """Prices supplied up front: fixtures, ``--price`` overrides, tests."""

    def __init__(self, prices: dict[str, float] | None = None):
        self._prices = {k: float(v) for k, v in (prices or {}).items()}

    def hourly(self, region: str, instance_type: str) -> float | None:
        if (keyed := f"{region}/{instance_type}") in self._prices:
            return self._prices[keyed]
        return self._prices.get(instance_type)


class EmptyPriceBook:
    def hourly(self, region: str, instance_type: str) -> float | None:
        return None


def cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "aws-ec2-rightsize-advisor"


class AwsPriceBook:
    """Pricing API lookups, memoised in process and cached on disk per region."""

    def __init__(self, session=None, cache_root: Path | None = None, overrides=None):
        self._session = session
        self._cache_root = cache_root or cache_dir()
        self._loaded: dict[str, dict[str, float]] = {}
        self._overrides = MappingPriceBook(overrides)
        self._client = None

    def _cache_path(self, region: str) -> Path:
        return self._cache_root / f"prices-{region}.json"

    def _load_cache(self, region: str) -> dict[str, float]:
        if region in self._loaded:
            return self._loaded[region]
        table: dict[str, float] = {}
        path = self._cache_path(region)
        try:
            raw = json.loads(path.read_text())
            if time.time() - float(raw.get("fetched_at", 0)) < CACHE_TTL_SECONDS:
                table = {k: float(v) for k, v in raw.get("prices", {}).items()}
        except (OSError, ValueError, KeyError):
            table = {}
        self._loaded[region] = table
        return table

    def _save_cache(self, region: str) -> None:
        path = self._cache_path(region)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = {"fetched_at": time.time(), "prices": self._loaded.get(region, {})}
            path.write_text(json.dumps(payload, indent=2, sort_keys=True))
        except OSError:
            pass  # a cold cache is slow, not broken

    def _pricing_client(self):
        if self._client is None:
            if self._session is None:  # pragma: no cover - needs boto3 + creds
                import boto3

                self._session = boto3.Session()
            self._client = self._session.client("pricing", region_name=PRICING_ENDPOINT_REGION)
        return self._client

    def hourly(self, region: str, instance_type: str) -> float | None:
        if (override := self._overrides.hourly(region, instance_type)) is not None:
            return override
        cache = self._load_cache(region)
        if instance_type in cache:
            return cache[instance_type]
        price = self._fetch(region, instance_type)
        if price is not None:
            cache[instance_type] = price
            self._save_cache(region)
        return price

    def _fetch(self, region: str, instance_type: str) -> float | None:
        location = REGION_LOCATIONS.get(region)
        if location is None:
            return None
        filters = [
            ("instanceType", instance_type),
            ("location", location),
            ("operatingSystem", "Linux"),
            ("tenancy", "Shared"),
            ("preInstalledSw", "NA"),
            ("capacitystatus", "Used"),
            ("licenseModel", "No License required"),
        ]
        try:
            resp = self._pricing_client().get_products(
                ServiceCode="AmazonEC2",
                Filters=[
                    {"Type": "TERM_MATCH", "Field": f, "Value": v} for f, v in filters
                ],
                MaxResults=1,
            )
        except Exception:
            return None
        for blob in resp.get("PriceList", []):
            price = extract_on_demand_price(blob)
            if price is not None:
                return price
        return None


def extract_on_demand_price(blob) -> float | None:
    """Dig the USD/hour out of one Pricing API product document."""
    try:
        doc = json.loads(blob) if isinstance(blob, str) else blob
        terms = doc["terms"]["OnDemand"]
        for term in terms.values():
            for dimension in term["priceDimensions"].values():
                if dimension.get("unit") != "Hrs":
                    continue
                usd = dimension["pricePerUnit"].get("USD")
                if usd is None:
                    continue
                value = float(usd)
                if value > 0:
                    return value
    except (KeyError, TypeError, ValueError):
        return None
    return None
