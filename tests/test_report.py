from __future__ import annotations

import json

from ec2rightsize.models import Recommendation
from ec2rightsize.report import (
    render_csv,
    render_json,
    render_table,
    sort_recommendations,
    total_savings,
)


def rec(**kwargs):
    base = dict(
        instance_id="i-1", region="eu-central-1", kind="OVERSIZED_CPU", action="resize",
        current_type="m6i.2xlarge", proposed_type="m6i.xlarge", reason="quiet",
        evidence=("p95 4.0%",), monthly_delta=139.0, actionable=True,
    )
    base.update(kwargs)
    return Recommendation(**base)


def test_empty_report_is_one_line():
    out = render_table([])
    assert out.strip().count("\n") == 0
    assert "No recommendations" in out


def test_table_columns_line_up():
    out = render_table([rec(), rec(instance_id="i-22222", current_type="t3.small",
                                  proposed_type=None, action="stop", kind="IDLE_CANDIDATE")])
    lines = out.splitlines()
    assert lines[0].startswith("INSTANCE")
    assert set(lines[1]) <= {"-", " "}
    assert "IDLE_CANDIDATE" in out


def test_unpriced_row_says_no_price_instead_of_zero():
    out = render_table([rec(monthly_delta=None)])
    assert "no price" in out
    assert "excluded from the total" in out


def test_blocked_rows_are_counted_separately():
    out = render_table([rec(kind="MEMORY_BLIND", action="none", actionable=False, monthly_delta=None)])
    assert "0 recommendation(s)" in out
    assert "not recommended (MEMORY_BLIND)" in out


def test_total_ignores_blocked_and_negative_rows():
    rows = [rec(), rec(instance_id="i-2", monthly_delta=-20.0),
            rec(instance_id="i-3", actionable=False, monthly_delta=500.0)]
    assert total_savings(rows) == 139.0


def test_sorting_is_stable_and_deterministic():
    rows = [rec(instance_id="i-b", monthly_delta=10.0), rec(instance_id="i-a", monthly_delta=10.0)]
    assert [r.instance_id for r in sort_recommendations(rows, "savings")] == ["i-a", "i-b"]
    assert [r.instance_id for r in sort_recommendations(rows, "instance")] == ["i-a", "i-b"]


def test_json_is_sorted_so_diffs_are_readable():
    out = render_json([rec()], {"window_days": 30})
    assert json.loads(out)["summary"]["recommendations"] == 1
    assert out == render_json([rec()], {"window_days": 30})


def test_csv_escapes_a_reason_with_a_comma():
    out = render_csv([rec(reason="quiet, very quiet")])
    assert '"quiet, very quiet"' in out
