"""Rendering: table, json, csv. Deterministic for a given input."""

from __future__ import annotations

import csv
import io
import json

from .models import Recommendation, money

SORT_KEYS = ("savings", "instance", "type")


def sort_recommendations(recs: list[Recommendation], key: str) -> list[Recommendation]:
    if key == "instance":
        return sorted(recs, key=lambda r: (r.region, r.instance_id))
    if key == "type":
        return sorted(recs, key=lambda r: (r.current_type, r.instance_id))
    return sorted(recs, key=lambda r: (-r.savings, r.instance_id))


def total_savings(recs: list[Recommendation]) -> float:
    return sum(r.savings for r in recs)


def _column(rows: list[list[str]], index: int) -> int:
    return max(len(row[index]) for row in rows)


def render_table(recs: list[Recommendation], show_evidence: bool = False) -> str:
    if not recs:
        return "No recommendations: every instance in scope is sized within thresholds.\n"

    header = ["INSTANCE", "TYPE", "->", "PROPOSED", "KIND", "MONTHLY", "WHY"]
    rows = [header]
    for rec in recs:
        rows.append([
            rec.instance_id,
            rec.current_type,
            "->" if rec.action == "resize" else ("stop" if rec.action == "stop" else "--"),
            rec.proposed_type or "-",
            rec.kind,
            money(rec.monthly_delta) if rec.actionable else "-",
            rec.reason,
        ])
    widths = [_column(rows, i) for i in range(len(header))]

    out = io.StringIO()
    for position, row in enumerate(rows):
        cells = [cell.ljust(widths[i]) for i, cell in enumerate(row[:-1])] + [row[-1]]
        out.write("  ".join(cells).rstrip() + "\n")
        if position == 0:
            out.write("  ".join("-" * width for width in widths) + "\n")
        elif show_evidence:
            for item in recs[position - 1].evidence:
                out.write(f"      - {item}\n")

    actionable = [r for r in recs if r.actionable]
    blocked = [r for r in recs if not r.actionable]
    out.write("\n")
    out.write(f"{len(actionable)} recommendation(s), estimated {money(total_savings(recs))}/month\n")
    if blocked:
        kinds = sorted({r.kind for r in blocked})
        out.write(f"{len(blocked)} instance(s) reported but not recommended ({', '.join(kinds)})\n")
    unpriced = [r for r in actionable if r.monthly_delta is None]
    if unpriced:
        out.write(f"{len(unpriced)} recommendation(s) have no price and are excluded from the total\n")
    return out.getvalue()


def render_json(recs: list[Recommendation], meta: dict) -> str:
    payload = {
        "meta": meta,
        "summary": {
            "recommendations": sum(1 for r in recs if r.actionable),
            "reported_only": sum(1 for r in recs if not r.actionable),
            "monthly_savings": round(total_savings(recs), 2),
        },
        "results": [r.as_dict() for r in recs],
    }
    return json.dumps(payload, indent=2, sort_keys=True) + "\n"


def render_csv(recs: list[Recommendation]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow([
        "instance_id", "name", "region", "kind", "action", "current_type",
        "proposed_type", "monthly_delta", "actionable", "reason",
    ])
    for rec in recs:
        writer.writerow([
            rec.instance_id, rec.name, rec.region, rec.kind, rec.action,
            rec.current_type, rec.proposed_type or "",
            "" if rec.monthly_delta is None else f"{rec.monthly_delta:.2f}",
            "true" if rec.actionable else "false", rec.reason,
        ])
    return out.getvalue()
