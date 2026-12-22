"""The optional fast page tier: alerting.fastPage (docs/fast-page-tier.md)."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from slo_compiler.compiler import compile_files, manifest_entry
from slo_compiler.dashboard import dashboard
from slo_compiler.policy import budget_policy
from slo_compiler.rules import WORKBOOK_WINDOWS, alert_annotations, alert_expr, burn_windows, rule_groups, sli_windows
from slo_compiler.schema import SLO
from slo_compiler.testgen import fast_burn_page_minutes
from slo_compiler.testgen import test_file as generate_tests

EXAMPLES = Path(__file__).parent.parent / "examples"
BAD = {"ratioMetric": {"bad": 'req_total{code=~"5.."}', "total": "req_total"}}


def slo(fast: dict | None = None, target: float = 0.99, indicator: dict | None = None, **alerting) -> SLO:
    if fast is not None:
        alerting["fastPage"] = fast
    return SLO.model_validate(
        {
            "apiVersion": "openslo/v1",
            "kind": "SLO",
            "metadata": {"name": "svc-avail"},
            "spec": {
                "service": "svc",
                "objectives": [{"target": target}],
                "indicator": indicator or BAD,
                "alerting": alerting,
            },
        }
    )


def records(s: SLO) -> dict[str, str]:
    return {r["record"]: r["expr"] for g in rule_groups(s) for r in g["rules"] if "record" in r}


def test_off_by_default():
    s = slo()
    assert s.spec.alerting.fast_page is None
    assert burn_windows(s) == WORKBOOK_WINDOWS
    assert "15m" not in sli_windows(s)
    text = "".join(compile_files([EXAMPLES / "streamlab.yaml"]).values())
    assert "bad_events" not in text and "ratio_rate15m" not in text


def test_adds_a_guarded_third_pair_to_the_page_only():
    s = slo({})
    fast = burn_windows(s)[0]
    assert (fast.severity, fast.long, fast.short, fast.factor, fast.min_bad_events) == ("page", "15m", "5m", 20, 10)
    assert burn_windows(s)[1:] == WORKBOOK_WINDOWS
    page = alert_expr(s, "page")
    first = page.split("\nor\n")[0]
    assert 'slo:sli_error:ratio_rate15m{slo="svc-avail"} > 0.2' in first
    assert 'slo:sli_error:ratio_rate5m{slo="svc-avail"} > 0.2' in first
    assert 'slo:sli_bad_events:increase15m{slo="svc-avail"} >= 10' in first
    assert page.endswith(alert_expr(slo(), "page"))
    assert alert_expr(s, "ticket") == alert_expr(slo(), "ticket")
    assert "with at least 10 bad events in 15m" in alert_annotations(s, "page")["description"]
    assert "0.69% of the 30d budget" in alert_annotations(s, "page")["description"]


@pytest.mark.parametrize(
    ("indicator", "expr"),
    [
        (BAD, 'sum(increase(req_total{code=~"5.."}[15m]))'),
        (
            {"ratioMetric": {"good": 'req_total{code="200"}', "total": "req_total"}},
            'sum(increase(req_total[15m]))\n-\nsum(increase(req_total{code="200"}[15m]))',
        ),
        (
            {"latencyMetric": {"histogram": "h_seconds", "threshold": 1}},
            'sum(increase(h_seconds_count[15m]))\n-\nsum(increase(h_seconds_bucket{le="1.0"}[15m]))',
        ),
    ],
)
def test_bad_event_count(indicator, expr):
    assert records(slo({}, indicator=indicator))["slo:sli_bad_events:increase15m"] == expr


@pytest.mark.parametrize(
    ("fast", "extra", "message"),
    [
        ({"burnRate": 14.4}, {}, "above 14.4"),
        ({"burnRate": 40}, {}, "half the budget"),
        ({"longWindow": "10m", "shortWindow": "10m"}, {}, "shorter than"),
        ({"longWindow": "1h"}, {}, "half the budget"),
        ({"minBadEvents": 0}, {}, "greater than or equal to 1"),
        ({"longWindow": "15x"}, {}, "bad duration"),
        ({}, {"pageFor": "4m"}, "pageFor"),
        ({}, {"target": 0.95}, "never fire"),
    ],
)
def test_settings_that_cannot_work_are_rejected(fast, extra, message):
    with pytest.raises(ValueError, match=message):
        slo(fast, **extra)


def test_outage_pages_sooner_and_every_output_names_the_tier():
    s = slo({})
    assert fast_burn_page_minutes(slo()) == 13
    assert fast_burn_page_minutes(s) == 7
    page = manifest_entry(s)["alerts"][0]
    assert page["windows"][0] == {
        "long": "15m",
        "short": "5m",
        "burn_rate": 20.0,
        "threshold": 0.2,
        "min_bad_events": 10,
    }
    assert "min_bad_events" not in page["windows"][1]
    assert "slo:sli_bad_events:increase15m" in manifest_entry(s)["recording_rules"]
    assert "| 15m and 5m | 20x | 0.69% | 3 min |" in budget_policy(s)
    assert "at least 10 bad events" in budget_policy(s)
    assert "15m burn (alert > 20x)" in json.dumps(dashboard(s))


def test_generated_tests_cover_the_pair_and_its_guard():
    names = [t["name"] for t in generate_tests(slo({}), "r.yml")["tests"]]
    assert len(names) == len(generate_tests(slo(), "r.yml")["tests"]) + 3
    assert sum("15m/5m" in n for n in names) == 1
    assert sum("bad events" in n for n in names) == 2
    # A guard of 1 is always met once the ratio is over the threshold, so there is no "below the guard" case.
    assert sum("bad events" in t["name"] for t in generate_tests(slo({"minBadEvents": 1}), "r.yml")["tests"]) == 1


def test_design_tables_are_current():
    """docs/fast-page-tier.md holds the tables docs/fast_page_numbers.py computes, for the shipped defaults."""
    docs = EXAMPLES.parent / "docs"
    out = subprocess.run([sys.executable, docs / "fast_page_numbers.py"], capture_output=True, text=True, check=True)
    text = " ".join((docs / "fast-page-tier.md").read_text().split())
    rows = [" ".join(line.split()) for line in out.stdout.splitlines() if line.startswith("| ") and "---" not in line]
    assert len(rows) == 28
    assert [r for r in rows if r not in text] == []
    fast = burn_windows(slo({}))[0]
    tier = f"TIER = ({fast.long[:-1]}, {fast.short[:-1]}, {fast.factor:g}, {fast.min_bad_events})"
    assert tier in (docs / "fast_page_numbers.py").read_text()
