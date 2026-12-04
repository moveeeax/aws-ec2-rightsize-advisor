from __future__ import annotations

import io
import json
import pathlib

import pytest

from ec2rightsize.cli import EXIT_CLEAN, EXIT_ERROR, EXIT_FINDINGS, main

FIXTURES = pathlib.Path(__file__).resolve().parents[1] / "fixtures"
ACCOUNT = str(FIXTURES / "account.json")
CLEAN = str(FIXTURES / "clean-account.json")


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    code = main(list(argv), stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue()


def test_fixture_run_needs_no_credentials(monkeypatch):
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN",
                 "AWS_PROFILE", "AWS_DEFAULT_REGION"):
        monkeypatch.delenv(name, raising=False)
    code, out, err = run("--dry-run-from", ACCOUNT, "--days", "30")
    assert code == EXIT_FINDINGS
    assert err == ""
    assert "OVERSIZED_CPU" in out
    assert "recommendation(s), estimated $" in out


def test_replaying_the_same_fixture_twice_is_byte_identical():
    first = run("--dry-run-from", ACCOUNT, "--days", "30", "--format", "json")
    second = run("--dry-run-from", ACCOUNT, "--days", "30", "--format", "json")
    assert first == second


def test_json_output_carries_meta_and_a_total():
    code, out, _ = run("--dry-run-from", ACCOUNT, "--days", "30", "--format", "json")
    assert code == EXIT_FINDINGS
    payload = json.loads(out)
    assert payload["meta"]["window_days"] == 30
    assert payload["meta"]["instances_in_scope"] == 10
    assert payload["summary"]["monthly_savings"] > 0
    kinds = {r["instance_id"]: r["kind"] for r in payload["results"]}
    assert kinds["i-0a1f3c7d9e1b24680"] == "OVERSIZED_CPU"
    assert kinds["i-0b2e4d8a6f3c15792"] == "UNDERSIZED"
    assert kinds["i-0c3a5b9c7d2e48013"] == "BURSTABLE_MISMATCH"
    assert kinds["i-0d4b6c0d8e3f59124"] == "GENERATION_BEHIND"
    assert kinds["i-0e5c7d1e9f4a60235"] == "INSUFFICIENT_DATA"
    assert kinds["i-0f6d8e2f0a5b71346"] == "MEMORY_BLIND"
    assert kinds["i-0a7e9f3a1b6c82457"] == "IDLE_CANDIDATE"
    assert "i-0d0b2c6d4e9f15780" not in kinds


def test_memory_blind_is_excluded_from_the_total():
    _, out, _ = run("--dry-run-from", ACCOUNT, "--days", "30", "--format", "json")
    payload = json.loads(out)
    blind = [r for r in payload["results"] if r["kind"] == "MEMORY_BLIND"]
    assert blind and all(r["actionable"] is False for r in blind)
    counted = sum(
        r["monthly_delta"] for r in payload["results"]
        if r["actionable"] and r["monthly_delta"] and r["monthly_delta"] > 0
    )
    assert payload["summary"]["monthly_savings"] == pytest.approx(counted, abs=0.01)


def test_clean_account_exits_zero_with_one_line():
    code, out, err = run("--dry-run-from", CLEAN, "--days", "30")
    assert code == EXIT_CLEAN
    assert err == ""
    assert out.strip().count("\n") == 0
    assert out.startswith("No recommendations")


def test_window_shorter_than_the_minimum_is_rejected():
    code, out, err = run("--dry-run-from", ACCOUNT, "--days", "3")
    assert code == EXIT_ERROR
    assert out == ""
    assert err.strip().startswith("error: --days 3 is below the 7-day minimum")
    assert "\n" not in err.strip()


def test_missing_region_and_fixture_is_a_one_line_error():
    code, _, err = run()
    assert code == EXIT_ERROR
    assert err.strip() == "error: give --region, --all-regions, or --dry-run-from"


def test_unreadable_fixture_is_a_one_line_error_not_a_traceback():
    code, _, err = run("--dry-run-from", "/nonexistent/account.json", "--days", "30")
    assert code == EXIT_ERROR
    assert err.startswith("error: cannot read fixture")
    assert "Traceback" not in err


def test_bad_fixture_json_is_reported_with_the_path(tmp_path):
    broken = tmp_path / "broken.json"
    broken.write_text("{not json")
    code, _, err = run("--dry-run-from", str(broken), "--days", "30")
    assert code == EXIT_ERROR
    assert "is not valid JSON" in err


def test_min_savings_hides_the_noise():
    _, loud, _ = run("--dry-run-from", ACCOUNT, "--days", "30", "--format", "csv")
    _, quiet, _ = run("--dry-run-from", ACCOUNT, "--days", "30", "--format", "csv",
                      "--min-savings", "100")
    assert len(quiet.splitlines()) < len(loud.splitlines())
    for line in quiet.splitlines()[1:]:
        delta = line.split(",")[7]
        actionable = line.split(",")[8]
        if actionable == "true" and delta:
            assert float(delta) >= 100


def test_tag_filter_narrows_the_scope():
    _, out, _ = run("--dry-run-from", ACCOUNT, "--days", "30", "--tag", "team=data",
                    "--format", "json")
    payload = json.loads(out)
    assert payload["meta"]["instances_in_scope"] == 3


def test_malformed_tag_is_rejected():
    code, _, err = run("--dry-run-from", ACCOUNT, "--days", "30", "--tag", "team")
    assert code == EXIT_ERROR
    assert "--tag expects KEY=VALUE" in err


def test_instance_id_filter_and_explain_show_the_arithmetic():
    code, out, _ = run("--dry-run-from", ACCOUNT, "--days", "30",
                       "--explain", "i-0a1f3c7d9e1b24680")
    assert code == EXIT_CLEAN
    assert "p95 4.0%" in out
    assert "OVERSIZED_CPU -> m6i.xlarge" in out
    assert "thresholds" in out


def test_explain_on_an_out_of_scope_instance_is_an_error():
    code, _, err = run("--dry-run-from", ACCOUNT, "--days", "30", "--explain", "i-nope")
    assert code == EXIT_ERROR
    assert err.strip() == "error: i-nope is not in scope"


def test_price_override_supplies_a_missing_price():
    _, out, _ = run("--dry-run-from", CLEAN, "--days", "30", "--format", "json",
                    "--price", "c7i.2xlarge=0.20")
    payload = json.loads(out)
    kinds = [r["kind"] for r in payload["results"]]
    assert "GENERATION_BEHIND" in kinds


def test_ignore_rule_drops_a_kind_entirely():
    _, out, _ = run("--dry-run-from", ACCOUNT, "--days", "30", "--format", "json",
                    "--ignore-rule", "OVERSIZED_CPU")
    payload = json.loads(out)
    assert "OVERSIZED_CPU" not in [r["kind"] for r in payload["results"]]


def test_sort_by_savings_is_descending():
    # A move off the burstable family can cost money and still be the right
    # call, so negative deltas exist; they sort last, as zero savings.
    _, out, _ = run("--dry-run-from", ACCOUNT, "--days", "30", "--format", "json",
                    "--sort", "savings")
    savings = [
        max(0.0, r["monthly_delta"] or 0.0) if r["actionable"] else 0.0
        for r in json.loads(out)["results"]
    ]
    assert savings == sorted(savings, reverse=True)
    assert savings[0] > 0


def test_csv_header_is_stable():
    _, out, _ = run("--dry-run-from", ACCOUNT, "--days", "30", "--format", "csv")
    assert out.splitlines()[0] == (
        "instance_id,name,region,kind,action,current_type,proposed_type,"
        "monthly_delta,actionable,reason"
    )


def test_evidence_flag_adds_the_metric_lines():
    _, plain, _ = run("--dry-run-from", ACCOUNT, "--days", "30")
    _, verbose, _ = run("--dry-run-from", ACCOUNT, "--days", "30", "--evidence")
    assert len(verbose) > len(plain)
    assert "p95 CPU 4.0% below the 10% floor" in verbose
