"""Holding the page through short dips: alerting.pageKeepFiringFor (docs/fast-page-tier.md)."""

import subprocess
from pathlib import Path

import pytest
import yaml
from test_fast_page import slo

from slo_compiler.cli import find_promtool
from slo_compiler.compiler import compile_files, dump_yaml, manifest_entry
from slo_compiler.policy import budget_policy
from slo_compiler.rules import rule_groups
from slo_compiler.testgen import test_file as generate_tests

EXAMPLES = Path(__file__).parent.parent / "examples"


def alerts(s) -> dict[str, dict]:
    return {r["labels"]["severity"]: r for g in rule_groups(s) for r in g["rules"] if "alert" in r}


def test_off_by_default():
    assert all("keep_firing_for" not in a for a in alerts(slo({})).values())
    assert "keep_firing_for" not in manifest_entry(slo({}))["alerts"][0]
    text = "".join(compile_files([EXAMPLES / "streamlab.yaml", EXAMPLES / "fast-page.yaml"]).values())
    assert "keep_firing_for" not in text and "stays on" not in text


@pytest.mark.parametrize("fast", [None, {}])
def test_holds_the_page_and_not_the_ticket(fast):
    s = slo(fast, pageKeepFiringFor="5m")
    assert alerts(s)["page"]["keep_firing_for"] == "5m"
    assert "keep_firing_for" not in alerts(s)["ticket"]
    page, ticket = manifest_entry(s)["alerts"]
    assert page["keep_firing_for"] == "5m" and "keep_firing_for" not in ticket
    assert "stays on for 5m" in budget_policy(s)


@pytest.mark.parametrize("value", ["0m", "15s", "5", "2h"])
def test_settings_that_cannot_work_are_rejected(value):
    with pytest.raises(ValueError, match="pageKeepFiringFor|bad duration"):
        slo({}, pageKeepFiringFor=value)


@pytest.mark.parametrize("fast", [None, {}])
@pytest.mark.parametrize("hold", ["1m", "5m", "60m"])
def test_generated_tests_pass_and_catch_a_wrong_hold(tmp_path, fast, hold):
    promtool = find_promtool()
    if promtool is None:
        pytest.skip("promtool not found")
    s = slo(fast, pageKeepFiringFor=hold)
    tests = generate_tests(s, "r.yml")
    # the other scenarios never check the hold, and some replay days of samples
    tests["tests"] = [t for t in tests["tests"] if "page" in t["name"] and "clears" in t["name"]]
    assert len(tests["tests"]) == (1 if fast is None else 2)

    def passes(keep: str | None) -> bool:
        groups = rule_groups(s)
        page = next(r for g in groups for r in g["rules"] if r.get("alert") == "SLOErrorBudgetBurnPage")
        page.pop("keep_firing_for")
        if keep:
            page["keep_firing_for"] = keep
        (tmp_path / "r.yml").write_text(dump_yaml({"groups": groups}))
        (tmp_path / "t.yml").write_text(dump_yaml(tests))
        cmd = [promtool, "test", "rules", "t.yml"]
        return subprocess.run(cmd, cwd=tmp_path, capture_output=True).returncode == 0

    assert passes(hold)
    minutes = int(hold[:-1])
    if minutes < 5:  # at one sample a minute the tests cannot tell holds this short apart
        return
    for wrong in (None, f"{minutes * 2}m", f"{minutes * 30}s"):
        assert not passes(wrong), wrong


def test_a_dip_does_not_clear_the_page(tmp_path):
    """What the option is for: the cut share dips under the threshold for a few minutes, mid-fault."""
    promtool = find_promtool()
    if promtool is None:
        pytest.skip("promtool not found")

    def cleared_during_the_dip(**alerting) -> bool:
        s = slo({}, **alerting)
        # 30% bad for 20m, 12% for 4m, 30% again; 100 requests a minute
        bad = "0x360 30+30x19 612+12x3 678+30x20"
        ok = "0+100x360 36070+70x19 37488+88x3 37822+70x20"
        series = [
            {"series": 'req_total{code="500"}', "values": bad},
            {"series": 'req_total{code="200"}', "values": ok},
        ]
        # `count(ALERTS)` at each minute from the first page to the end of the fault
        probes = [
            {
                "expr": 'count(ALERTS{severity="page",alertstate="firing"})',
                "eval_time": f"{360 + m}m",
                "exp_samples": [{"labels": "{}", "value": 1}],
            }
            for m in range(14, 44)
        ]
        test = {"interval": "1m", "input_series": series, "promql_expr_test": probes}
        doc = {"rule_files": ["r.yml"], "evaluation_interval": "1m", "tests": [test]}
        (tmp_path / "r.yml").write_text(dump_yaml({"groups": rule_groups(s)}))
        (tmp_path / "t.yml").write_text(yaml.safe_dump(doc))
        r = subprocess.run([promtool, "test", "rules", "t.yml"], cwd=tmp_path, capture_output=True, text=True)
        assert r.returncode == 0 or "got:" in r.stdout + r.stderr, r.stdout + r.stderr
        return r.returncode != 0

    assert cleared_during_the_dip()
    assert not cleared_during_the_dip(pageKeepFiringFor="5m")
