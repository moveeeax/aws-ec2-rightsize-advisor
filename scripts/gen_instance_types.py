#!/usr/bin/env python3
"""Regenerate src/ec2rightsize/data/instance-types.json.

The shipped table is a small, deterministic subset: the general purpose,
compute and memory optimised families plus every burstable size. vCPU and
memory follow the published family ratio (m = 4 GiB/vCPU, c = 2, r = 8), so
the generated numbers match what ``ec2 describe-instance-types`` returns for
these families. Run ``aws-ec2-rightsize-advisor --refresh-types`` to replace
the table with live API data for your own account.
"""

from __future__ import annotations

import json
import pathlib

SIZE_VCPU = {
    "large": 2,
    "xlarge": 4,
    "2xlarge": 8,
    "4xlarge": 16,
    "8xlarge": 32,
    "12xlarge": 48,
    "16xlarge": 64,
    "24xlarge": 96,
}

# GiB of memory per vCPU for each fixed-performance family prefix.
RATIO = {"m": 4, "c": 2, "r": 8}

FIXED_FAMILIES = [
    "m5", "m5a", "m6i", "m6a", "m7i",
    "c5", "c5a", "c6i", "c6a", "c7i",
    "r5", "r5a", "r6i", "r6a", "r7i",
]

# Burstable sizes are enumerated rather than derived: the small sizes do not
# follow the 4 GiB/vCPU ratio.
BURSTABLE = {
    "t3": [("nano", 2, 0.5, 5.0), ("micro", 2, 1.0, 10.0), ("small", 2, 2.0, 20.0),
           ("medium", 2, 4.0, 20.0), ("large", 2, 8.0, 30.0), ("xlarge", 4, 16.0, 40.0),
           ("2xlarge", 8, 32.0, 40.0)],
    "t3a": [("nano", 2, 0.5, 5.0), ("micro", 2, 1.0, 10.0), ("small", 2, 2.0, 20.0),
            ("medium", 2, 4.0, 20.0), ("large", 2, 8.0, 30.0), ("xlarge", 4, 16.0, 40.0),
            ("2xlarge", 8, 32.0, 40.0)],
    "t4g": [("nano", 2, 0.5, 5.0), ("micro", 2, 1.0, 10.0), ("small", 2, 2.0, 20.0),
            ("medium", 2, 4.0, 20.0), ("large", 2, 8.0, 30.0), ("xlarge", 4, 16.0, 40.0),
            ("2xlarge", 8, 32.0, 40.0)],
    "t2": [("nano", 1, 0.5, 5.0), ("micro", 1, 1.0, 10.0), ("small", 1, 2.0, 20.0),
           ("medium", 2, 4.0, 20.0), ("large", 2, 8.0, 30.0), ("xlarge", 4, 16.0, 40.0),
           ("2xlarge", 8, 32.0, 40.0)],
}

# Same socket, newer generation. A swap is only ever proposed when the
# successor also prices lower, so a wrong guess here costs nothing.
SUCCESSORS = {
    "t2": "t3",
    "m5": "m6i", "m5a": "m6a", "m6i": "m7i",
    "c5": "c6i", "c5a": "c6a", "c6i": "c7i",
    "r5": "r6i", "r5a": "r6a", "r6i": "r7i",
}

# Where a burstable instance goes when its load stopped being bursty.
FIXED_EQUIVALENT = {"t2": "m6i", "t3": "m6i", "t3a": "m6a", "t4g": "m7g"}


def build() -> dict:
    types: dict[str, dict] = {}
    for family in FIXED_FAMILIES:
        ratio = RATIO[family[0]]
        for size, vcpu in SIZE_VCPU.items():
            types[f"{family}.{size}"] = {
                "vcpu": vcpu,
                "memory_gib": float(vcpu * ratio),
                "burstable": False,
                "baseline_cpu": None,
            }
    for family, sizes in BURSTABLE.items():
        for size, vcpu, mem, baseline in sizes:
            types[f"{family}.{size}"] = {
                "vcpu": vcpu,
                "memory_gib": mem,
                "burstable": True,
                "baseline_cpu": baseline,
            }
    return {
        "note": "bundled subset; refresh with --refresh-types for live API data",
        "size_ladder": ["nano", "micro", "small", "medium", "large", "xlarge",
                        "2xlarge", "4xlarge", "8xlarge", "12xlarge", "16xlarge",
                        "24xlarge", "32xlarge", "48xlarge"],
        "successors": SUCCESSORS,
        "fixed_equivalent": FIXED_EQUIVALENT,
        "types": dict(sorted(types.items())),
    }


if __name__ == "__main__":
    out = pathlib.Path(__file__).resolve().parents[1] / "src/ec2rightsize/data/instance-types.json"
    out.write_text(json.dumps(build(), indent=2, sort_keys=False) + "\n")
    print(f"wrote {out} ({len(build()['types'])} types)")
