"""The bundled instance-type table and the size/generation arithmetic on it."""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from importlib import resources
from pathlib import Path

DATA_FILE = "instance-types.json"


@dataclass(frozen=True)
class TypeInfo:
    name: str
    family: str
    size: str
    vcpu: int
    memory_gib: float
    burstable: bool
    baseline_cpu: float | None


class TypeTable:
    def __init__(self, raw: dict):
        self._raw = raw
        self.size_ladder: list[str] = list(raw["size_ladder"])
        self._successors: dict[str, str] = dict(raw["successors"])
        self._fixed_equivalent: dict[str, str] = dict(raw["fixed_equivalent"])
        self._types: dict[str, dict] = dict(raw["types"])

    def __contains__(self, instance_type: str) -> bool:
        return instance_type in self._types

    def get(self, instance_type: str) -> TypeInfo | None:
        row = self._types.get(instance_type)
        if row is None:
            return None
        family, _, size = instance_type.partition(".")
        return TypeInfo(
            name=instance_type,
            family=family,
            size=size,
            vcpu=int(row["vcpu"]),
            memory_gib=float(row["memory_gib"]),
            burstable=bool(row["burstable"]),
            baseline_cpu=row.get("baseline_cpu"),
        )

    def _step(self, instance_type: str, delta: int) -> str | None:
        info = self.get(instance_type)
        if info is None or info.size not in self.size_ladder:
            return None
        idx = self.size_ladder.index(info.size) + delta
        if idx < 0 or idx >= len(self.size_ladder):
            return None
        candidate = f"{info.family}.{self.size_ladder[idx]}"
        return candidate if candidate in self._types else None

    def next_size_down(self, instance_type: str) -> str | None:
        return self._step(instance_type, -1)

    def next_size_up(self, instance_type: str) -> str | None:
        return self._step(instance_type, +1)

    def successor(self, instance_type: str) -> str | None:
        """Same size, next generation of the same family."""
        info = self.get(instance_type)
        if info is None:
            return None
        family = self._successors.get(info.family)
        if family is None:
            return None
        candidate = f"{family}.{info.size}"
        return candidate if candidate in self._types else None

    def fixed_equivalent(self, instance_type: str) -> str | None:
        """Where a burstable instance goes when its load is no longer bursty."""
        info = self.get(instance_type)
        if info is None or not info.burstable:
            return None
        family = self._fixed_equivalent.get(info.family)
        if family is None:
            return None
        for size in self._ladder_from(info.size):
            candidate = f"{family}.{size}"
            if candidate in self._types:
                return candidate
        return None

    def _ladder_from(self, size: str) -> list[str]:
        """The requested size first, then larger ones: never silently shrink."""
        if size not in self.size_ladder:
            return [size]
        return self.size_ladder[self.size_ladder.index(size):]

    def is_burstable(self, instance_type: str) -> bool:
        info = self.get(instance_type)
        return bool(info and info.burstable)

    def baseline_cpu(self, instance_type: str) -> float | None:
        info = self.get(instance_type)
        return info.baseline_cpu if info else None


@lru_cache(maxsize=1)
def bundled_table() -> TypeTable:
    text = resources.files(f"{__package__}.data").joinpath(DATA_FILE).read_text()
    return TypeTable(json.loads(text))


def load_table(path: str | Path | None = None) -> TypeTable:
    if path is None:
        return bundled_table()
    return TypeTable(json.loads(Path(path).read_text()))
